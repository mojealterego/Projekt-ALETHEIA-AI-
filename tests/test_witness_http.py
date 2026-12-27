from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import socket
import ssl
import unittest
from urllib.request import ProxyHandler
from urllib.error import HTTPError
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from aletheia.domain.transparency import (
    AnchorKey,
    AnchorKeyStatus,
    AnchorKeyring,
    GENESIS_ANCHOR_HASH,
    RootCheckpoint,
)
from aletheia.domain.witness import MERKLE_EMPTY_ROOT, WitnessReceipt
from aletheia.application.witness import WitnessTransportError
from aletheia.infrastructure.witness_http import HttpTransparencyWitness


NOW = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
WITNESS_ID = "witness-http"
PRIVATE_KEY = bytes(range(33, 65))


def make_checkpoint() -> RootCheckpoint:
    private = bytes(range(1, 33))
    return RootCheckpoint.issue(
        anchor_sequence=1,
        ledger_sequence=1,
        ledger_root_hash="a" * 64,
        ledger_head_hash="b" * 64,
        previous_anchor_hash=GENESIS_ANCHOR_HASH,
        key_id="ledger-key",
        issued_at=NOW - timedelta(seconds=1),
        signing_private_key=private,
    )


def make_receipt(checkpoint: RootCheckpoint) -> WitnessReceipt:
    leaf = bytes.fromhex(checkpoint.checkpoint_hash)
    root = hashlib.sha256(b"\x00" + leaf).hexdigest()
    return WitnessReceipt.issue(
        witness_id=WITNESS_ID,
        checkpoint_hash=checkpoint.checkpoint_hash,
        tree_size=1,
        leaf_index=0,
        tree_root_hash=root,
        issued_at=NOW,
        key_id="witness-key",
        inclusion_path=(),
        previous_tree_size=0,
        previous_tree_root_hash=MERKLE_EMPTY_ROOT,
        consistency_path=(),
        signing_private_key=PRIVATE_KEY,
    )


class FakeResponse:
    def __init__(
        self,
        body: bytes,
        *,
        status: int = 201,
        headers: dict[str, str] | None = None,
        read_error: BaseException | None = None,
    ) -> None:
        self.body = body
        self.status = status
        self.headers = headers or {
            "Content-Type": "application/json; charset=utf-8",
            "Content-Length": str(len(body)),
        }
        self.read_error = read_error
        self.closed = False
        self.read_count = 0

    def read(self, size: int = -1) -> bytes:
        self.read_count += 1
        if self.read_error is not None:
            raise self.read_error
        if not self.body:
            return b""
        chunk = self.body[:size]
        self.body = self.body[size:]
        return chunk

    def close(self) -> None:
        self.closed = True


class FakeOpener:
    def __init__(self, response: FakeResponse | None = None, error: BaseException | None = None):
        self.response = response
        self.error = error
        self.request = None
        self.timeout = None

    def open(self, request, timeout):
        self.request = request
        self.timeout = timeout
        if self.error is not None:
            raise self.error
        return self.response


class HttpTransparencyWitnessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.checkpoint = make_checkpoint()
        self.receipt = make_receipt(self.checkpoint)

    def construct(self, opener: FakeOpener, **kwargs) -> HttpTransparencyWitness:
        with patch("aletheia.infrastructure.witness_http.build_opener", return_value=opener):
            return HttpTransparencyWitness(
                "https://witness.example/api/v1/checkpoints",
                witness_id=WITNESS_ID,
                allowed_hosts=("witness.example",),
                **kwargs,
            )

    def test_valid_response_submits_exact_idempotency_and_previous_head(self) -> None:
        body = json.dumps(self.receipt.to_dict(), sort_keys=True, separators=(",", ":")).encode()
        response = FakeResponse(body)
        opener = FakeOpener(response)
        transport = self.construct(opener, bearer_token="opaque-secret")
        result = transport.submit(
            self.checkpoint,
            idempotency_key="d" * 64,
            previous_tree_size=0,
            previous_tree_root_hash=MERKLE_EMPTY_ROOT,
            timeout_seconds=4.5,
        )
        self.assertEqual(result, self.receipt)
        self.assertEqual(opener.request.get_method(), "POST")
        self.assertEqual(opener.request.full_url, "https://witness.example/api/v1/checkpoints")
        self.assertEqual(opener.request.get_header("Idempotency-key"), "d" * 64)
        self.assertEqual(opener.request.get_header("Authorization"), "Bearer opaque-secret")
        payload = json.loads(opener.request.data.decode("utf-8"))
        self.assertEqual(payload["checkpoint"]["signature"], self.checkpoint.signature)
        self.assertEqual(payload["previous_tree_size"], 0)
        self.assertEqual(opener.timeout, 4.5)
        self.assertTrue(response.closed)

    def test_endpoint_requires_https_exact_host_and_no_userinfo(self) -> None:
        invalid_urls = (
            "http://witness.example/api",
            "https://evil.example/api",
            "https://user@witness.example/api",
            "https://witness.example:8443/api",
            "https://witness.example/api?redirect=https://evil.example",
            "https://witness.example/api#fragment",
            "https://witness.example/api\r\nHost: evil.example",
        )
        for url in invalid_urls:
            with self.subTest(url=url), self.assertRaises(ValueError):
                with patch("aletheia.infrastructure.witness_http.build_opener", return_value=FakeOpener()):
                    HttpTransparencyWitness(
                        url,
                        witness_id=WITNESS_ID,
                        allowed_hosts=("witness.example",),
                    )

    def test_constructor_rejects_bad_allowlist_credentials_and_response_limit(self) -> None:
        for hosts in ((), ["witness.example"], ("*.example",), ("witness.example/path",)):
            with self.subTest(hosts=hosts), self.assertRaises(ValueError):
                HttpTransparencyWitness(
                    "https://witness.example/api",
                    witness_id=WITNESS_ID,
                    allowed_hosts=hosts,  # type: ignore[arg-type]
                )
        for token in ("bad\r\nX-Injected: yes", "", None):
            if token is None:
                continue
            with self.subTest(token=token), self.assertRaises(ValueError):
                HttpTransparencyWitness(
                    "https://witness.example/api",
                    witness_id=WITNESS_ID,
                    allowed_hosts=("witness.example",),
                    bearer_token=token,
                )
        for limit in (0, 1023, 16_777_217, True):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                HttpTransparencyWitness(
                    "https://witness.example/api",
                    witness_id=WITNESS_ID,
                    allowed_hosts=("witness.example",),
                    max_response_bytes=limit,
                )

    def test_adapter_bypasses_environment_proxies_for_pinned_witness_endpoint(self) -> None:
        handlers = []

        def capture_handlers(*configured):
            handlers.extend(configured)
            return FakeOpener()

        with patch(
            "aletheia.infrastructure.witness_http.build_opener",
            side_effect=capture_handlers,
        ):
            HttpTransparencyWitness(
                "https://witness.example/api/v1/checkpoints",
                witness_id=WITNESS_ID,
                allowed_hosts=("witness.example",),
            )
        proxies = [handler for handler in handlers if isinstance(handler, ProxyHandler)]
        self.assertEqual(len(proxies), 1)
        self.assertEqual(proxies[0].proxies, {})

    def test_custom_tls_context_must_require_tls_1_2_or_newer(self) -> None:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = True
        context.verify_mode = ssl.CERT_REQUIRED
        context.minimum_version = ssl.TLSVersion.TLSv1
        with self.assertRaisesRegex(ValueError, "TLS 1.2"):
            with patch("aletheia.infrastructure.witness_http.build_opener", return_value=FakeOpener()):
                HttpTransparencyWitness(
                    "https://witness.example/api/v1/checkpoints",
                    witness_id=WITNESS_ID,
                    allowed_hosts=("witness.example",),
                    ssl_context=context,
                )

    def test_redirect_is_rejected_without_following_location(self) -> None:
        response_headers = {"Location": "https://attacker.example/steal"}
        error = HTTPError(
            "https://witness.example/api",
            302,
            "Found",
            response_headers,
            None,
        )
        transport = self.construct(FakeOpener(error=error))
        with self.assertRaises(WitnessTransportError) as raised:
            transport.submit(
                self.checkpoint,
                idempotency_key="d" * 64,
                previous_tree_size=0,
                previous_tree_root_hash=MERKLE_EMPTY_ROOT,
                timeout_seconds=3,
            )
        self.assertEqual(raised.exception.code, "REDIRECT_REJECTED")
        self.assertFalse(raised.exception.retryable)

    def test_transient_http_statuses_are_retryable_and_client_errors_are_terminal(self) -> None:
        for status, expected_code, retryable in (
            (408, "WITNESS_TEMPORARY_FAILURE", True),
            (429, "RATE_LIMITED", True),
            (503, "WITNESS_TEMPORARY_FAILURE", True),
            (401, "WITNESS_REJECTED_REQUEST", False),
            (404, "WITNESS_REJECTED_REQUEST", False),
        ):
            error = HTTPError("https://witness.example/api", status, "status", {}, None)
            transport = self.construct(FakeOpener(error=error))
            with self.subTest(status=status), self.assertRaises(WitnessTransportError) as raised:
                transport.submit(
                    self.checkpoint,
                    idempotency_key="d" * 64,
                    previous_tree_size=0,
                    previous_tree_root_hash=MERKLE_EMPTY_ROOT,
                    timeout_seconds=3,
                )
            self.assertEqual(raised.exception.code, expected_code)
            self.assertEqual(raised.exception.retryable, retryable)

    def test_connect_and_stream_timeouts_are_sanitized_and_retryable(self) -> None:
        for opener in (
            FakeOpener(error=TimeoutError("secret connection details")),
            FakeOpener(response=FakeResponse(b"", read_error=socket.timeout("secret socket details"))),
        ):
            transport = self.construct(opener)
            with self.assertRaises(WitnessTransportError) as raised:
                transport.submit(
                    self.checkpoint,
                    idempotency_key="d" * 64,
                    previous_tree_size=0,
                    previous_tree_root_hash=MERKLE_EMPTY_ROOT,
                    timeout_seconds=2,
                )
            self.assertEqual(raised.exception.code, "WITNESS_TIMEOUT")
            self.assertTrue(raised.exception.retryable)
            self.assertNotIn("secret", str(raised.exception))

    def test_network_failure_does_not_expose_raw_reason(self) -> None:
        from urllib.error import URLError

        transport = self.construct(FakeOpener(error=URLError("private network address")))
        with self.assertRaises(WitnessTransportError) as raised:
            transport.submit(
                self.checkpoint,
                idempotency_key="d" * 64,
                previous_tree_size=0,
                previous_tree_root_hash=MERKLE_EMPTY_ROOT,
                timeout_seconds=2,
            )
        self.assertEqual(raised.exception.code, "WITNESS_NETWORK_ERROR")
        self.assertNotIn("private", str(raised.exception))

    def test_invalid_content_type_and_content_length_are_rejected(self) -> None:
        for headers, expected in (
            ({"Content-Type": "text/html", "Content-Length": "10"}, "INVALID_CONTENT_TYPE"),
            ({"Content-Type": "application/json", "Content-Length": "not-a-number"}, "INVALID_CONTENT_LENGTH"),
            ({"Content-Type": "application/json", "Content-Length": "100000"}, "RESPONSE_TOO_LARGE"),
        ):
            response = FakeResponse(b"{}", headers=headers)
            transport = self.construct(FakeOpener(response), max_response_bytes=1024)
            with self.subTest(headers=headers), self.assertRaises(WitnessTransportError) as raised:
                transport.submit(
                    self.checkpoint,
                    idempotency_key="d" * 64,
                    previous_tree_size=0,
                    previous_tree_root_hash=MERKLE_EMPTY_ROOT,
                    timeout_seconds=2,
                )
            self.assertEqual(raised.exception.code, expected)
            self.assertTrue(response.closed)

    def test_stream_response_size_is_bounded_even_without_content_length(self) -> None:
        response = FakeResponse(b"x" * 1025, headers={"Content-Type": "application/json"})
        transport = self.construct(FakeOpener(response), max_response_bytes=1024)
        with self.assertRaises(WitnessTransportError) as raised:
            transport.submit(
                self.checkpoint,
                idempotency_key="d" * 64,
                previous_tree_size=0,
                previous_tree_root_hash=MERKLE_EMPTY_ROOT,
                timeout_seconds=2,
            )
        self.assertEqual(raised.exception.code, "RESPONSE_TOO_LARGE")
        self.assertTrue(response.closed)

    def test_duplicate_keys_non_finite_json_and_invalid_utf8_fail_closed(self) -> None:
        malformed_bodies = (
            b'{"format":"x","format":"y"}',
            b'{"value":NaN}',
            b"\xff\xfe",
            b"[]",
        )
        for body in malformed_bodies:
            response = FakeResponse(body)
            transport = self.construct(FakeOpener(response))
            with self.subTest(body=body), self.assertRaises(WitnessTransportError) as raised:
                transport.submit(
                    self.checkpoint,
                    idempotency_key="d" * 64,
                    previous_tree_size=0,
                    previous_tree_root_hash=MERKLE_EMPTY_ROOT,
                    timeout_seconds=2,
                )
            self.assertEqual(raised.exception.code, "INVALID_WITNESS_RECEIPT")

    def test_witness_and_checkpoint_binding_mismatch_are_terminal(self) -> None:
        wrong = WitnessReceipt.issue(
            witness_id="other-witness",
            checkpoint_hash=self.checkpoint.checkpoint_hash,
            tree_size=1,
            leaf_index=0,
            tree_root_hash=hashlib.sha256(
                b"\x00" + bytes.fromhex(self.checkpoint.checkpoint_hash)
            ).hexdigest(),
            issued_at=NOW,
            key_id="witness-key",
            inclusion_path=(),
            previous_tree_size=0,
            previous_tree_root_hash=MERKLE_EMPTY_ROOT,
            consistency_path=(),
            signing_private_key=PRIVATE_KEY,
        )
        body = json.dumps(wrong.to_dict()).encode()
        transport = self.construct(FakeOpener(FakeResponse(body)))
        with self.assertRaises(WitnessTransportError) as raised:
            transport.submit(
                self.checkpoint,
                idempotency_key="d" * 64,
                previous_tree_size=0,
                previous_tree_root_hash=MERKLE_EMPTY_ROOT,
                timeout_seconds=2,
            )
        self.assertEqual(raised.exception.code, "WITNESS_ID_MISMATCH")

    def test_invalid_submit_arguments_are_rejected_before_network(self) -> None:
        transport = self.construct(FakeOpener())
        for key in ("bad", "D" * 64):
            with self.subTest(key=key), self.assertRaises(ValueError):
                transport.submit(
                    self.checkpoint,
                    idempotency_key=key,
                    previous_tree_size=0,
                    previous_tree_root_hash=MERKLE_EMPTY_ROOT,
                    timeout_seconds=2,
                )
        with self.assertRaises(ValueError):
            transport.submit(
                self.checkpoint,
                idempotency_key="d" * 64,
                previous_tree_size=True,
                previous_tree_root_hash=MERKLE_EMPTY_ROOT,
                timeout_seconds=2,
            )


if __name__ == "__main__":
    unittest.main()
