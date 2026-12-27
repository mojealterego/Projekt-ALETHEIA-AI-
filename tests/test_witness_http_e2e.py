from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re
import socket
import ssl
import tempfile
from pathlib import Path
import threading
import unittest

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from aletheia.application.witness import (
    WitnessPublicationService,
    WitnessPublicationState,
)
from aletheia.domain.transparency import (
    AnchorKey,
    AnchorKeyStatus,
    AnchorKeyring,
    GENESIS_ANCHOR_HASH,
    RootCheckpoint,
)
from aletheia.domain.witness import (
    MERKLE_EMPTY_ROOT,
    WitnessReceipt,
    WitnessTrustRegistry,
)
from aletheia.infrastructure.sqlite_witness_outbox import SQLiteWitnessOutbox
from aletheia.infrastructure.witness_http import HttpTransparencyWitness


NOW = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
WITNESS_ID = "local-e2e-witness"
LEDGER_PRIVATE = bytes(range(1, 33))
WITNESS_PRIVATE = bytes(range(33, 65))


def _leaf_hash(value: bytes) -> bytes:
    return hashlib.sha256(b"\x00" + value).digest()


def _node_hash(left: bytes, right: bytes) -> bytes:
    return hashlib.sha256(b"\x01" + left + right).digest()


def _largest_power_of_two_less_than(value: int) -> int:
    return 1 << ((value - 1).bit_length() - 1)


def _merkle_hash(entries: list[bytes]) -> bytes:
    if not entries:
        return hashlib.sha256(b"").digest()
    if len(entries) == 1:
        return _leaf_hash(entries[0])
    split = _largest_power_of_two_less_than(len(entries))
    return _node_hash(_merkle_hash(entries[:split]), _merkle_hash(entries[split:]))


def _inclusion_path(entries: list[bytes], index: int) -> tuple[str, ...]:
    if len(entries) == 1:
        return ()
    split = _largest_power_of_two_less_than(len(entries))
    if index < split:
        return _inclusion_path(entries[:split], index) + (_merkle_hash(entries[split:]).hex(),)
    return _inclusion_path(entries[split:], index - split) + (_merkle_hash(entries[:split]).hex(),)


def _consistency_path(old_size: int, entries: list[bytes]) -> tuple[str, ...]:
    new_size = len(entries)
    if old_size == 0 or old_size == new_size:
        return ()
    if old_size < 0 or old_size > new_size:
        raise ValueError("invalid consistency proof sizes")
    split = _largest_power_of_two_less_than(new_size)
    if old_size <= split:
        return _consistency_path(old_size, entries[:split]) + (_merkle_hash(entries[split:]).hex(),)
    return _consistency_path(old_size - split, entries[split:]) + (_merkle_hash(entries[:split]).hex(),)


def _make_checkpoint(sequence: int, previous_anchor_hash: str | None = None) -> RootCheckpoint:
    previous = (
        GENESIS_ANCHOR_HASH
        if sequence == 1
        else previous_anchor_hash or ("f" * 64)
    )
    return RootCheckpoint.issue(
        anchor_sequence=sequence,
        ledger_sequence=sequence,
        ledger_root_hash=hashlib.sha256(f"local-ledger-root-{sequence}".encode()).hexdigest(),
        ledger_head_hash=hashlib.sha256(f"local-ledger-head-{sequence}".encode()).hexdigest(),
        previous_anchor_hash=previous,
        key_id="ledger-test-key",
        issued_at=NOW + timedelta(seconds=sequence),
        signing_private_key=LEDGER_PRIVATE,
    )


def _create_local_tls_certificate(directory: Path) -> tuple[Path, Path, ssl.SSLContext]:
    private_key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    current = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(current - timedelta(days=1))
        .not_valid_after(current + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.SubjectAlternativeName([
                x509.DNSName("localhost"),
                x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
            ]),
            critical=False,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .sign(private_key, hashes.SHA256())
    )
    certificate_path = directory / "localhost-cert.pem"
    key_path = directory / "localhost-key.pem"
    certificate_pem = certificate.public_bytes(serialization.Encoding.PEM)
    certificate_path.write_bytes(certificate_pem)
    key_path.write_bytes(
        private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    client_context = ssl.create_default_context(cadata=certificate_pem.decode("ascii"))
    if client_context.verify_mode != ssl.CERT_REQUIRED or not client_context.check_hostname:
        raise RuntimeError("local TLS test context must validate certificate and hostname")
    return certificate_path, key_path, client_context


class LocalWitnessServer:
    """Real loopback HTTPS server implementing the ALETHEIA v1 witness submit contract."""

    def __init__(
        self,
        certificate_path: Path,
        key_path: Path,
        *,
        witness_id: str,
        signing_private_key: bytes,
        key_id: str,
        fail_after_append_once: bool = False,
    ) -> None:
        server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server_context.load_cert_chain(str(certificate_path), str(key_path))
        self.witness_id = witness_id
        self.signing_private_key = signing_private_key
        self.key_id = key_id
        self.entries: list[bytes] = []
        self.receipts_by_idempotency: dict[str, tuple[str, dict[str, object]]] = {}
        self.fail_after_append_once = fail_after_append_once
        self.request_count = 0
        self.append_count = 0
        self._lock = threading.RLock()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, format: str, *args: object) -> None:
                return

            def _respond(self, status: int, value: dict[str, object]) -> None:
                body = json.dumps(
                    value,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                    allow_nan=False,
                ).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                owner.request_count += 1
                if self.path != "/api/v1/checkpoints":
                    self._respond(404, {"error": "not_found"})
                    return
                raw_length = self.headers.get("Content-Length")
                if raw_length is None or not raw_length.isdigit():
                    self._respond(411, {"error": "length_required"})
                    return
                length = int(raw_length)
                if length < 1 or length > 1_048_576:
                    self._respond(413, {"error": "request_too_large"})
                    return
                try:
                    request_payload = json.loads(self.rfile.read(length).decode("utf-8"))
                    if (
                        not isinstance(request_payload, dict)
                        or set(request_payload) != {
                            "format",
                            "version",
                            "checkpoint",
                            "previous_tree_size",
                            "previous_tree_root_hash",
                        }
                        or request_payload["format"] != "aletheia-witness-submit"
                        or type(request_payload["version"]) is not int
                        or request_payload["version"] != 1
                    ):
                        raise ValueError("invalid witness request envelope")
                    checkpoint = RootCheckpoint.from_dict(request_payload["checkpoint"])
                    previous_size = request_payload["previous_tree_size"]
                    previous_root = request_payload["previous_tree_root_hash"]
                    idempotency_key = self.headers.get("Idempotency-Key", "")
                    if not re.fullmatch(r"[0-9a-f]{64}", idempotency_key):
                        raise ValueError("invalid idempotency key")
                    if (
                        not isinstance(previous_size, int)
                        or isinstance(previous_size, bool)
                        or previous_size < 0
                        or not isinstance(previous_root, str)
                        or not re.fullmatch(r"[0-9a-f]{64}", previous_root)
                    ):
                        raise ValueError("invalid previous tree head")
                except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError):
                    self._respond(400, {"error": "invalid_request"})
                    return

                with owner._lock:
                    existing = owner.receipts_by_idempotency.get(idempotency_key)
                    if existing is not None:
                        if existing[0] != checkpoint.checkpoint_hash:
                            self._respond(409, {"error": "idempotency_conflict"})
                            return
                        response_value = existing[1]
                    else:
                        current_size = len(owner.entries)
                        current_root = (
                            _merkle_hash(owner.entries).hex()
                            if owner.entries
                            else MERKLE_EMPTY_ROOT
                        )
                        if previous_size != current_size or previous_root != current_root:
                            self._respond(409, {"error": "tree_head_conflict"})
                            return
                        old_entries = list(owner.entries)
                        leaf_index = len(owner.entries)
                        owner.entries.append(bytes.fromhex(checkpoint.checkpoint_hash))
                        owner.append_count += 1
                        new_entries = list(owner.entries)
                        receipt = WitnessReceipt.issue(
                            witness_id=owner.witness_id,
                            checkpoint_hash=checkpoint.checkpoint_hash,
                            tree_size=len(new_entries),
                            leaf_index=leaf_index,
                            tree_root_hash=_merkle_hash(new_entries).hex(),
                            issued_at=datetime.now(timezone.utc),
                            key_id=owner.key_id,
                            inclusion_path=_inclusion_path(new_entries, leaf_index),
                            previous_tree_size=len(old_entries),
                            previous_tree_root_hash=(
                                _merkle_hash(old_entries).hex()
                                if old_entries
                                else MERKLE_EMPTY_ROOT
                            ),
                            consistency_path=_consistency_path(len(old_entries), new_entries),
                            signing_private_key=owner.signing_private_key,
                        )
                        response_value = receipt.to_dict()
                        owner.receipts_by_idempotency[idempotency_key] = (
                            checkpoint.checkpoint_hash,
                            response_value,
                        )
                        if owner.fail_after_append_once:
                            owner.fail_after_append_once = False
                            self._drop_connection()
                            return

                self._respond(201, response_value)

            def _drop_connection(self) -> None:
                self.close_connection = True
                try:
                    self.connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                self.connection.close()

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.httpd.socket = server_context.wrap_socket(self.httpd.socket, server_side=True)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"https://127.0.0.1:{self.httpd.server_address[1]}/api/v1/checkpoints"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    def __enter__(self) -> LocalWitnessServer:
        return self

    def __exit__(self, exc_type: object, exc_value: object, traceback: object) -> None:
        self.close()


class LocalWitnessHttpsE2ETests(unittest.TestCase):
    def setUp(self) -> None:
        self.witness_keyring = AnchorKeyring([
            AnchorKey(
                "local-witness-key",
                ed25519.Ed25519PrivateKey.from_private_bytes(WITNESS_PRIVATE).public_key().public_bytes(
                    serialization.Encoding.Raw,
                    serialization.PublicFormat.Raw,
                ),
                AnchorKeyStatus.ACTIVE,
                NOW - timedelta(days=1),
            )
        ])
        self.trust = WitnessTrustRegistry({WITNESS_ID: self.witness_keyring})
        self.checkpoint_keyring = AnchorKeyring([
            AnchorKey(
                "ledger-test-key",
                ed25519.Ed25519PrivateKey.from_private_bytes(LEDGER_PRIVATE).public_key().public_bytes(
                    serialization.Encoding.Raw,
                    serialization.PublicFormat.Raw,
                ),
                AnchorKeyStatus.ACTIVE,
                NOW - timedelta(days=1),
            )
        ])

    def test_https_publication_survives_lost_response_restart_and_second_checkpoint(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            certificate_path, key_path, client_context = _create_local_tls_certificate(directory)
            checkpoint_one = _make_checkpoint(1)
            checkpoint_two = _make_checkpoint(2, checkpoint_one.checkpoint_hash)

            with LocalWitnessServer(
                certificate_path,
                key_path,
                witness_id=WITNESS_ID,
                signing_private_key=WITNESS_PRIVATE,
                key_id="local-witness-key",
                fail_after_append_once=True,
            ) as witness:
                transport = HttpTransparencyWitness(
                    witness.url,
                    witness_id=WITNESS_ID,
                    allowed_hosts=("127.0.0.1",),
                    ssl_context=client_context,
                )
                database_path = directory / "witness-outbox.sqlite3"

                with SQLiteWitnessOutbox(database_path) as outbox:
                    service = WitnessPublicationService(outbox, transport, self.trust, self.checkpoint_keyring)
                    first_key = service.enqueue(WITNESS_ID, checkpoint_one, created_at=NOW)
                    first_attempt = service.process_one(
                        WITNESS_ID,
                        now=NOW + timedelta(seconds=1),
                        timeout_seconds=5,
                        base_delay_seconds=2,
                    )
                    self.assertEqual(first_attempt.state, WitnessPublicationState.RETRY_SCHEDULED)
                    self.assertEqual(outbox.get_state(WITNESS_ID, first_key), "PENDING")
                    self.assertEqual(witness.append_count, 1)
                    self.assertIsNone(outbox.get_tree_head(WITNESS_ID))

                with SQLiteWitnessOutbox(database_path) as reopened:
                    service = WitnessPublicationService(reopened, transport, self.trust, self.checkpoint_keyring)
                    second_attempt = service.process_one(
                        WITNESS_ID,
                        now=NOW + timedelta(seconds=3),
                        timeout_seconds=5,
                    )
                    self.assertEqual(second_attempt.state, WitnessPublicationState.DELIVERED)
                    self.assertEqual(second_attempt.idempotency_key, first_key)
                    self.assertEqual(second_attempt.attempts, 2)
                    self.assertEqual(witness.append_count, 1)
                    self.assertEqual(len(reopened.list_tree_heads(WITNESS_ID)), 1)
                    first_head = reopened.get_tree_head(WITNESS_ID)
                    self.assertIsNotNone(first_head)
                    self.assertEqual(first_head.checkpoint, checkpoint_one)

                    second_key = service.enqueue(
                        WITNESS_ID,
                        checkpoint_two,
                        created_at=NOW + timedelta(seconds=4),
                    )
                    third_attempt = service.process_one(
                        WITNESS_ID,
                        now=NOW + timedelta(seconds=5),
                        timeout_seconds=5,
                    )
                    self.assertEqual(third_attempt.state, WitnessPublicationState.DELIVERED)
                    self.assertNotEqual(second_key, first_key)
                    self.assertEqual(witness.append_count, 2)
                    history = reopened.list_tree_heads(WITNESS_ID)
                    self.assertEqual(len(history), 2)
                    self.assertEqual(history[0].checkpoint, checkpoint_one)
                    self.assertEqual(history[1].checkpoint, checkpoint_two)
                    self.assertEqual(history[0].tree_size, 1)
                    self.assertEqual(history[1].tree_size, 2)
                    self.assertEqual(
                        history[1].receipt.previous_tree_root_hash,
                        history[0].root_hash,
                    )
                    self.assertEqual(witness.request_count, 3)

    def test_non_loopback_endpoint_rejects_nonstandard_port(self) -> None:
        with self.assertRaisesRegex(ValueError, "loopback"):
            HttpTransparencyWitness(
                "https://witness.example:9443/api/v1/checkpoints",
                witness_id=WITNESS_ID,
                allowed_hosts=("witness.example",),
            )

    def test_local_tls_context_must_validate_certificate_and_hostname(self) -> None:
        insecure = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        insecure.check_hostname = False
        insecure.verify_mode = ssl.CERT_NONE
        with tempfile.TemporaryDirectory() as temporary:
            _, _, _ = _create_local_tls_certificate(Path(temporary))
            with self.assertRaisesRegex(ValueError, "verify certificates"):
                HttpTransparencyWitness(
                    "https://localhost:9443/api/v1/checkpoints",
                    witness_id=WITNESS_ID,
                    allowed_hosts=("localhost",),
                    ssl_context=insecure,
                )


if __name__ == "__main__":
    unittest.main()
