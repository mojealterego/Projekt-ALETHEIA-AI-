from __future__ import annotations

import ipaddress
import json
import re
import socket
import ssl
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import (
    HTTPRedirectHandler,
    HTTPSHandler,
    ProxyHandler,
    Request,
    build_opener,
)

from aletheia.application.witness import WitnessTransportError
from aletheia.domain.transparency import RootCheckpoint
from aletheia.domain.witness import WitnessReceipt


_CONTENT_TYPE_PATTERN = re.compile(r"^application/json(?:\s*;\s*charset=utf-8)?$", re.IGNORECASE)


class _RejectRedirects(HTTPRedirectHandler):
    def redirect_request(
        self,
        request: Request,
        response: Any,
        code: int,
        message: str,
        headers: Any,
        new_url: str,
    ) -> None:
        return None


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_non_finite(value: str) -> None:
    raise ValueError("non-finite JSON value is not permitted")


def _safe_content_length(value: str | None, maximum: int) -> None:
    if value is None:
        return
    try:
        length = int(value)
    except (TypeError, ValueError) as exc:
        raise WitnessTransportError("INVALID_CONTENT_LENGTH", retryable=False) from exc
    if length < 0:
        raise WitnessTransportError("INVALID_CONTENT_LENGTH", retryable=False)
    if length > maximum:
        raise WitnessTransportError("RESPONSE_TOO_LARGE", retryable=False)


class HttpTransparencyWitness:
    """HTTPS-only witness adapter with bounded responses and no redirects or internal retries."""

    def __init__(
        self,
        submit_url: str,
        *,
        witness_id: str,
        allowed_hosts: tuple[str, ...],
        bearer_token: str | None = None,
        max_response_bytes: int = 1_048_576,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        if not isinstance(submit_url, str) or not submit_url.strip():
            raise ValueError("submit_url must be non-empty text")
        if any(character in submit_url for character in ("\r", "\n", "\x00", " ")):
            raise ValueError("submit_url contains invalid whitespace or control characters")
        parsed = urlsplit(submit_url)
        if parsed.scheme.lower() != "https":
            raise ValueError("witness endpoint must use HTTPS")
        if not parsed.hostname or parsed.username is not None or parsed.password is not None:
            raise ValueError("witness endpoint must contain a hostname and no user information")
        if parsed.fragment or parsed.query:
            raise ValueError("witness endpoint cannot contain a query or fragment")
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("witness endpoint has an invalid port") from exc
        hostname = parsed.hostname.lower()
        loopback_host = hostname == "localhost"
        try:
            loopback_host = loopback_host or ipaddress.ip_address(hostname).is_loopback
        except ValueError:
            pass
        if port not in (None, 443) and not loopback_host:
            raise ValueError("non-default HTTPS ports are permitted only for loopback endpoints")

        if not isinstance(allowed_hosts, tuple) or not allowed_hosts:
            raise ValueError("allowed_hosts must be a non-empty tuple of exact hostnames")
        normalized_hosts: set[str] = set()
        for host in allowed_hosts:
            if (
                not isinstance(host, str)
                or not host.strip()
                or host.strip() != host
                or any(char in host for char in ("/", "\\", "@", ":", "\r", "\n", "\x00"))
            ):
                raise ValueError("allowed_hosts contains an invalid exact hostname")
            normalized_hosts.add(host.lower())
        if hostname not in normalized_hosts:
            raise ValueError("witness endpoint hostname is not allowlisted")

        if not isinstance(witness_id, str) or not witness_id.strip() or "\x00" in witness_id:
            raise ValueError("witness_id must be non-empty text without NUL")
        if bearer_token is not None:
            if (
                not isinstance(bearer_token, str)
                or not bearer_token
                or any(character in bearer_token for character in ("\r", "\n", "\x00"))
            ):
                raise ValueError("bearer_token is invalid")
        if (
            not isinstance(max_response_bytes, int)
            or isinstance(max_response_bytes, bool)
            or not 1024 <= max_response_bytes <= 16_777_216
        ):
            raise ValueError("max_response_bytes must be between 1024 and 16777216")

        self._submit_url = urlunsplit(("https", parsed.netloc, parsed.path or "/", "", ""))
        self._witness_id = witness_id.strip()
        if ssl_context is not None:
            if not isinstance(ssl_context, ssl.SSLContext):
                raise TypeError("ssl_context must be an ssl.SSLContext")
            if ssl_context.verify_mode != ssl.CERT_REQUIRED or not ssl_context.check_hostname:
                raise ValueError("ssl_context must verify certificates and hostnames")
            if ssl_context.minimum_version < ssl.TLSVersion.TLSv1_2:
                raise ValueError("ssl_context must require TLS 1.2 or newer")
            context = ssl_context
        else:
            context = ssl.create_default_context()

        self._bearer_token = bearer_token
        self._max_response_bytes = max_response_bytes
        self._opener = build_opener(
            ProxyHandler({}),
            _RejectRedirects(),
            HTTPSHandler(context=context),
        )

    @staticmethod
    def _retryable_http_status(status: int) -> bool:
        return status in {408, 425, 429} or 500 <= status <= 599

    def submit(
        self,
        checkpoint: RootCheckpoint,
        *,
        idempotency_key: str,
        previous_tree_size: int,
        previous_tree_root_hash: str,
        timeout_seconds: float,
    ) -> WitnessReceipt:
        if not isinstance(checkpoint, RootCheckpoint):
            raise TypeError("checkpoint must be a RootCheckpoint")
        if (
            not isinstance(idempotency_key, str)
            or not re.fullmatch(r"[0-9a-f]{64}", idempotency_key)
        ):
            raise ValueError("idempotency_key must be a lowercase SHA-256 digest")
        if (
            not isinstance(previous_tree_size, int)
            or isinstance(previous_tree_size, bool)
            or previous_tree_size < 0
        ):
            raise ValueError("previous_tree_size must be a non-negative integer")
        if (
            not isinstance(previous_tree_root_hash, str)
            or not re.fullmatch(r"[0-9a-f]{64}", previous_tree_root_hash)
        ):
            raise ValueError("previous_tree_root_hash must be a lowercase SHA-256 digest")
        if (
            not isinstance(timeout_seconds, (int, float))
            or isinstance(timeout_seconds, bool)
            or timeout_seconds <= 0
            or timeout_seconds > 120
        ):
            raise ValueError("timeout_seconds must be in the range (0, 120]")

        payload = {
            "format": "aletheia-witness-submit",
            "version": 1,
            "checkpoint": checkpoint.to_dict(),
            "previous_tree_size": previous_tree_size,
            "previous_tree_root_hash": previous_tree_root_hash,
        }
        body = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json; charset=utf-8",
            "Idempotency-Key": idempotency_key,
            "User-Agent": "ALETHEIA-Witness-Adapter/1",
        }
        if self._bearer_token is not None:
            headers["Authorization"] = f"Bearer {self._bearer_token}"
        request = Request(self._submit_url, data=body, headers=headers, method="POST")

        try:
            response = self._opener.open(request, timeout=float(timeout_seconds))
        except HTTPError as exc:
            status = int(exc.code)
            if status in {301, 302, 303, 307, 308}:
                raise WitnessTransportError("REDIRECT_REJECTED", retryable=False) from None
            if self._retryable_http_status(status):
                code = "RATE_LIMITED" if status == 429 else "WITNESS_TEMPORARY_FAILURE"
                raise WitnessTransportError(code, retryable=True) from None
            raise WitnessTransportError("WITNESS_REJECTED_REQUEST", retryable=False) from None
        except (TimeoutError, socket.timeout):
            raise WitnessTransportError("WITNESS_TIMEOUT", retryable=True) from None
        except URLError as exc:
            reason = exc.reason
            if isinstance(reason, (TimeoutError, socket.timeout)):
                raise WitnessTransportError("WITNESS_TIMEOUT", retryable=True) from None
            raise WitnessTransportError("WITNESS_NETWORK_ERROR", retryable=True) from None
        except OSError:
            raise WitnessTransportError("WITNESS_NETWORK_ERROR", retryable=True) from None

        try:
            status = int(getattr(response, "status", 200))
            if status not in {200, 201}:
                if self._retryable_http_status(status):
                    code = "RATE_LIMITED" if status == 429 else "WITNESS_TEMPORARY_FAILURE"
                    raise WitnessTransportError(code, retryable=True)
                if 300 <= status <= 399:
                    raise WitnessTransportError("REDIRECT_REJECTED", retryable=False)
                raise WitnessTransportError("WITNESS_REJECTED_REQUEST", retryable=False)

            response_headers = getattr(response, "headers", {})
            content_type = response_headers.get("Content-Type") if hasattr(response_headers, "get") else None
            if not isinstance(content_type, str) or _CONTENT_TYPE_PATTERN.fullmatch(content_type.strip()) is None:
                raise WitnessTransportError("INVALID_CONTENT_TYPE", retryable=False)
            content_length = response_headers.get("Content-Length") if hasattr(response_headers, "get") else None
            _safe_content_length(content_length, self._max_response_bytes)

            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = response.read(min(65_536, self._max_response_bytes - total + 1))
                if not chunk:
                    break
                if not isinstance(chunk, bytes):
                    raise WitnessTransportError("INVALID_RESPONSE_BODY", retryable=False)
                total += len(chunk)
                if total > self._max_response_bytes:
                    raise WitnessTransportError("RESPONSE_TOO_LARGE", retryable=False)
                chunks.append(chunk)
            raw = b"".join(chunks)
        except WitnessTransportError:
            raise
        except (TimeoutError, socket.timeout):
            raise WitnessTransportError("WITNESS_TIMEOUT", retryable=True) from None
        except OSError:
            raise WitnessTransportError("WITNESS_NETWORK_ERROR", retryable=True) from None
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                close()

        try:
            text = raw.decode("utf-8", errors="strict")
            payload_value = json.loads(
                text,
                object_pairs_hook=_reject_duplicate_keys,
                parse_constant=_reject_non_finite,
            )
            receipt = WitnessReceipt.from_dict(payload_value)
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError) as exc:
            raise WitnessTransportError("INVALID_WITNESS_RECEIPT", retryable=False) from None

        if receipt.witness_id != self._witness_id:
            raise WitnessTransportError("WITNESS_ID_MISMATCH", retryable=False)
        if receipt.checkpoint_hash != checkpoint.checkpoint_hash:
            raise WitnessTransportError("CHECKPOINT_HASH_MISMATCH", retryable=False)
        return receipt
