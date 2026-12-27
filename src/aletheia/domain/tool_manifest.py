from __future__ import annotations

from dataclasses import dataclass
import copy
import hashlib
import ipaddress
import json
import math
import re
from typing import Any, Mapping
from urllib.parse import urlsplit


MAX_MANIFEST_BYTES = 262_144
MAX_JSON_DEPTH = 32
MAX_ARRAY_ITEMS = 256

_TOOL_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{1,127}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_GIT_SHA = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")

TOOL_CATEGORIES = frozenset({
    "formal_kernel", "proof_generator", "proof_dataset", "computer_algebra",
    "numerical_backend", "interval_arithmetic", "optimization_solver", "geometry",
    "topology", "graph_theory", "number_theory", "pde_hpc", "benchmark",
    "bibliography", "verifier", "other",
})
SOURCE_ORIGINS = frozenset({
    "first_party", "fork", "upstream", "mirror", "dataset", "index", "unknown",
})
OUTPUT_ARTIFACTS = frozenset({
    "formal_proof", "kernel_trace", "symbolic_result", "exact_finite_result",
    "numerical_result", "interval_certificate", "optimization_certificate",
    "geometry_trace", "topology_result", "simulation_result", "dataset_record",
    "benchmark_result", "conjecture", "counterexample", "other",
})
NETWORK_MODES = frozenset({"disabled", "allowlisted", "enabled"})
TRUST_CLASSES = frozenset({
    "untrusted_generator", "untrusted_dataset", "symbolic_engine", "numerical_solver",
    "interval_backend", "formal_kernel", "independent_verifier", "bibliographic_source",
    "other",
})
VERIFICATION_MODES = frozenset({
    "none", "replay", "certificate_verifier", "independent_reproduction",
})


class ManifestValidationError(ValueError):
    """A mathematical tool manifest violates the ALETHEIA trust-boundary contract."""

    def __init__(self, path: str, code: str, message: str) -> None:
        self.path = path
        self.code = code
        super().__init__(f"{path}: {message} [{code}]")


def _fail(path: str, code: str, message: str) -> None:
    raise ManifestValidationError(path, code, message)


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            _fail("$", "DUPLICATE_KEY", f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def _reject_non_finite(value: str) -> None:
    _fail("$", "NON_FINITE_NUMBER", f"non-finite JSON number {value!r} is forbidden")


def _check_tree(value: Any, path: str = "$", depth: int = 0) -> None:
    if depth > MAX_JSON_DEPTH:
        _fail(path, "MAX_DEPTH", f"JSON nesting exceeds {MAX_JSON_DEPTH}")
    if isinstance(value, dict):
        for key, child in value.items():
            if not isinstance(key, str):
                _fail(path, "INVALID_KEY", "object keys must be strings")
            try:
                key.encode("utf-8", errors="strict")
            except UnicodeEncodeError as exc:
                raise ManifestValidationError(path, "INVALID_UNICODE", "object keys must contain valid Unicode scalar values") from exc
            _check_tree(child, f"{path}.{key}", depth + 1)
    elif isinstance(value, list):
        if len(value) > MAX_ARRAY_ITEMS:
            _fail(path, "MAX_ITEMS", f"array exceeds {MAX_ARRAY_ITEMS} items")
        for index, child in enumerate(value):
            _check_tree(child, f"{path}[{index}]", depth + 1)
    elif isinstance(value, str):
        try:
            value.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise ManifestValidationError(path, "INVALID_UNICODE", "strings must contain valid Unicode scalar values") from exc
    elif type(value) is float:
        if not math.isfinite(value):
            _fail(path, "NON_FINITE_NUMBER", "non-finite numbers are forbidden")
    elif value is None or type(value) in (int, bool):
        return
    else:
        _fail(path, "INVALID_JSON_VALUE", f"unsupported value type {type(value).__name__}")


def _object(
    value: Any,
    path: str,
    *,
    required: frozenset[str],
    allowed: frozenset[str],
) -> dict[str, Any]:
    if not isinstance(value, dict):
        _fail(path, "TYPE_OBJECT", "value must be a JSON object")
    missing = required.difference(value)
    if missing:
        _fail(path, "MISSING_FIELD", f"missing required fields: {', '.join(sorted(missing))}")
    extra = set(value).difference(allowed)
    if extra:
        _fail(path, "UNKNOWN_FIELD", f"unknown fields: {', '.join(sorted(extra))}")
    return value


def _string(
    value: Any,
    path: str,
    *,
    minimum: int = 0,
    maximum: int,
    pattern: re.Pattern[str] | None = None,
    nullable: bool = False,
) -> str | None:
    if value is None and nullable:
        return None
    if not isinstance(value, str):
        _fail(path, "TYPE_STRING", "value must be a string")
    if len(value) < minimum or len(value) > maximum:
        _fail(path, "STRING_LENGTH", f"string length must be between {minimum} and {maximum}")
    if value != value.strip():
        _fail(path, "STRING_WHITESPACE", "leading or trailing whitespace is not allowed")
    if "\x00" in value:
        _fail(path, "NUL_BYTE", "NUL characters are not allowed")
    if pattern is not None and pattern.fullmatch(value) is None:
        _fail(path, "STRING_PATTERN", "string does not match the required format")
    return value


def _boolean(value: Any, path: str) -> bool:
    if type(value) is not bool:
        _fail(path, "TYPE_BOOLEAN", "value must be a boolean")
    return value


def _integer(value: Any, path: str, *, minimum: int, maximum: int | None = None) -> int:
    if type(value) is not int:
        _fail(path, "TYPE_INTEGER", "value must be an integer (booleans are not integers here)")
    if value < minimum or (maximum is not None and value > maximum):
        upper = f" and at most {maximum}" if maximum is not None else ""
        _fail(path, "INTEGER_RANGE", f"value must be at least {minimum}{upper}")
    return value


def _enum(value: Any, path: str, choices: frozenset[str]) -> str:
    if not isinstance(value, str) or value not in choices:
        _fail(path, "INVALID_ENUM", f"value must be one of: {', '.join(sorted(choices))}")
    return value


def _array_of_strings(value: Any, path: str, *, maximum_items: int = MAX_ARRAY_ITEMS) -> list[str]:
    if not isinstance(value, list):
        _fail(path, "TYPE_ARRAY", "value must be an array")
    if len(value) > maximum_items:
        _fail(path, "MAX_ITEMS", f"array exceeds {maximum_items} items")
    seen: set[str] = set()
    for index, item in enumerate(value):
        entry_path = f"{path}[{index}]"
        _string(item, entry_path, minimum=1, maximum=128)
        if item in seen:
            _fail(entry_path, "DUPLICATE_ITEM", "array values must be unique")
        seen.add(item)
    return value


def _https_uri(value: Any, path: str) -> str:
    uri = _string(value, path, minimum=8, maximum=2048)
    if any(ord(character) <= 0x20 or ord(character) == 0x7F or character == "\\" for character in uri):
        _fail(path, "INVALID_URI_CHARACTER", "URI contains whitespace, control characters, or backslashes")
    try:
        parsed = urlsplit(uri)
        port = parsed.port
    except ValueError:
        _fail(path, "INVALID_URI", "URI contains an invalid host or port")
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        _fail(path, "HTTPS_REQUIRED", "URI must use HTTPS and include a hostname")
    if parsed.username is not None or parsed.password is not None:
        _fail(path, "URI_CREDENTIALS", "userinfo is forbidden in repository and evidence URIs")
    if parsed.query or parsed.fragment:
        _fail(path, "URI_QUERY_FRAGMENT", "query strings and fragments are forbidden")
    if port not in (None, 443):
        _fail(path, "URI_PORT", "only the default HTTPS port is permitted")
    hostname = parsed.hostname.lower()
    if hostname in {"localhost", "localhost.localdomain"} or hostname.endswith(".localhost"):
        _fail(path, "LOCAL_URI", "local hostnames are forbidden in source manifests")
    if hostname.endswith(".local"):
        _fail(path, "LOCAL_URI", "local network hostnames are forbidden in source manifests")
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        address = None
    if address is not None:
        _fail(path, "IP_LITERAL_URI", "IP literal URIs are forbidden; use a pinned public hostname")
    if not parsed.path.startswith("/"):
        _fail(path, "INVALID_URI_PATH", "HTTPS URI must contain an absolute path")
    return uri


def _artifact_path(value: Any, path: str) -> str | None:
    if value is None:
        return None
    normalized = _string(value, path, minimum=1, maximum=1024)
    if normalized.startswith(("/", "\\")) or "\\" in normalized:
        _fail(path, "UNSAFE_PATH", "artifact path must be relative and use forward slashes")
    if re.match(r"^[A-Za-z]:", normalized):
        _fail(path, "UNSAFE_PATH", "Windows drive paths are forbidden")
    segments = normalized.split("/")
    if any(segment in {"", ".", ".."} for segment in segments):
        _fail(path, "UNSAFE_PATH", "artifact path contains an empty, current, or parent segment")
    if any(segment.endswith((" ", ".")) for segment in segments):
        _fail(path, "UNSAFE_PATH", "artifact path contains a Windows-ambiguous segment")
    return normalized


def _validate_tool(value: Any) -> None:
    path = "$.tool"
    tool = _object(
        value, path,
        required=frozenset({"id", "name", "category"}),
        allowed=frozenset({"id", "name", "category", "version", "description"}),
    )
    _string(tool["id"], f"{path}.id", minimum=2, maximum=128, pattern=_TOOL_ID)
    _string(tool["name"], f"{path}.name", minimum=1, maximum=160)
    _enum(tool["category"], f"{path}.category", TOOL_CATEGORIES)
    if "version" in tool:
        _string(tool["version"], f"{path}.version", maximum=128, nullable=True)
    if "description" in tool:
        _string(tool["description"], f"{path}.description", maximum=2000)


def _validate_source(value: Any) -> None:
    path = "$.source"
    source = _object(
        value, path,
        required=frozenset({"repository_url", "owner", "repository", "origin", "ref"}),
        allowed=frozenset({
            "repository_url", "owner", "repository", "origin", "upstream_url", "ref",
            "commit_sha", "artifact_path", "blob_sha", "snapshot_complete",
        }),
    )
    uri = _https_uri(source["repository_url"], f"{path}.repository_url")
    owner = _string(source["owner"], f"{path}.owner", minimum=1, maximum=100)
    repository = _string(source["repository"], f"{path}.repository", minimum=1, maximum=100)
    origin = _enum(source["origin"], f"{path}.origin", SOURCE_ORIGINS)
    _string(source["ref"], f"{path}.ref", minimum=1, maximum=256)
    upstream = source.get("upstream_url")
    if upstream is not None:
        _https_uri(upstream, f"{path}.upstream_url")
    if origin in {"fork", "mirror"} and upstream is None:
        _fail(f"{path}.upstream_url", "UPSTREAM_REQUIRED", "fork and mirror sources require an explicit upstream URL")
    if "commit_sha" in source:
        _string(source["commit_sha"], f"{path}.commit_sha", maximum=64, pattern=_GIT_SHA, nullable=True)
    artifact = _artifact_path(source.get("artifact_path"), f"{path}.artifact_path")
    if "blob_sha" in source:
        _string(source["blob_sha"], f"{path}.blob_sha", maximum=40, pattern=re.compile(r"^[0-9a-f]{40}$"), nullable=True)
    complete = _boolean(source.get("snapshot_complete", False), f"{path}.snapshot_complete")
    if complete:
        if source.get("commit_sha") is None:
            _fail(f"{path}.commit_sha", "INCOMPLETE_SNAPSHOT", "complete snapshots require a commit SHA")
        if artifact is None:
            _fail(f"{path}.artifact_path", "INCOMPLETE_SNAPSHOT", "complete snapshots require an artifact path")
        if source.get("blob_sha") is None:
            _fail(f"{path}.blob_sha", "INCOMPLETE_SNAPSHOT", "complete snapshots require an artifact blob SHA")

    parsed = urlsplit(uri)
    if parsed.hostname and parsed.hostname.lower() == "github.com":
        segments = [segment for segment in parsed.path.split("/") if segment]
        if len(segments) != 2:
            _fail(f"{path}.repository_url", "GITHUB_REPOSITORY_URL", "GitHub repository URL must identify exactly owner/repository")
        url_owner = segments[0]
        url_repository = segments[1][:-4] if segments[1].endswith(".git") else segments[1]
        if url_owner.casefold() != owner.casefold() or url_repository.casefold() != repository.casefold():
            _fail(f"{path}.repository_url", "REPOSITORY_IDENTITY_MISMATCH", "URL owner/repository does not match manifest identity")


def _validate_capabilities(value: Any) -> None:
    path = "$.capabilities"
    capabilities = _object(
        value, path,
        required=frozenset({"mathematical_domains", "input_formats", "output_artifacts"}),
        allowed=frozenset({
            "mathematical_domains", "input_formats", "output_artifacts",
            "supports_deterministic_replay", "requires_network",
        }),
    )
    _array_of_strings(capabilities["mathematical_domains"], f"{path}.mathematical_domains")
    _array_of_strings(capabilities["input_formats"], f"{path}.input_formats")
    artifacts = capabilities["output_artifacts"]
    if not isinstance(artifacts, list) or len(artifacts) > MAX_ARRAY_ITEMS:
        _fail(f"{path}.output_artifacts", "TYPE_ARRAY", "output_artifacts must be a bounded array")
    seen_artifacts: set[str] = set()
    for index, artifact in enumerate(artifacts):
        normalized_artifact = _enum(artifact, f"{path}.output_artifacts[{index}]", OUTPUT_ARTIFACTS)
        if normalized_artifact in seen_artifacts:
            _fail(f"{path}.output_artifacts[{index}]", "DUPLICATE_ITEM", "output_artifacts values must be unique")
        seen_artifacts.add(normalized_artifact)
    if "supports_deterministic_replay" in capabilities:
        _boolean(capabilities["supports_deterministic_replay"], f"{path}.supports_deterministic_replay")
    if "requires_network" in capabilities:
        _boolean(capabilities["requires_network"], f"{path}.requires_network")


def _validate_execution(value: Any, capabilities: Mapping[str, Any]) -> None:
    path = "$.execution"
    execution = _object(
        value, path,
        required=frozenset({"runtime", "command_argv", "network_mode", "timeout_seconds", "deterministic"}),
        allowed=frozenset({
            "runtime", "runtime_version", "command_argv", "configuration_sha256",
            "environment_sha256", "timeout_seconds", "memory_limit_mb", "network_mode",
            "deterministic", "seed",
        }),
    )
    _string(execution["runtime"], f"{path}.runtime", minimum=1, maximum=128)
    if "runtime_version" in execution:
        _string(execution["runtime_version"], f"{path}.runtime_version", maximum=128, nullable=True)
    argv = execution["command_argv"]
    if not isinstance(argv, list) or not 1 <= len(argv) <= 128:
        _fail(f"{path}.command_argv", "ARGV_LENGTH", "command_argv must contain between 1 and 128 arguments")
    for index, argument in enumerate(argv):
        _string(argument, f"{path}.command_argv[{index}]", minimum=1, maximum=4096)
    for field in ("configuration_sha256", "environment_sha256"):
        if field in execution:
            _string(execution[field], f"{path}.{field}", maximum=64, pattern=_SHA256, nullable=True)
    _integer(execution["timeout_seconds"], f"{path}.timeout_seconds", minimum=1, maximum=86400)
    if "memory_limit_mb" in execution and execution["memory_limit_mb"] is not None:
        _integer(execution["memory_limit_mb"], f"{path}.memory_limit_mb", minimum=1)
    network_mode = _enum(execution["network_mode"], f"{path}.network_mode", NETWORK_MODES)
    deterministic = _boolean(execution["deterministic"], f"{path}.deterministic")
    if "seed" in execution and execution["seed"] is not None:
        _integer(execution["seed"], f"{path}.seed", minimum=0)
    if capabilities.get("requires_network") is True and network_mode == "disabled":
        _fail(f"{path}.network_mode", "NETWORK_CONTRACT", "network_mode cannot be disabled when capabilities require network")
    if capabilities.get("supports_deterministic_replay") is True and not deterministic:
        _fail(f"{path}.deterministic", "REPLAY_CONTRACT", "deterministic replay capability requires deterministic execution")


def _validate_trust(value: Any) -> None:
    path = "$.trust"
    trust = _object(
        value, path,
        required=frozenset({"declared_class", "verification_mode", "status_promotion_allowed"}),
        allowed=frozenset({
            "declared_class", "verification_mode", "verifier_id", "verifier_build_sha256",
            "dependencies_fingerprint_sha256", "status_promotion_allowed", "trust_registry_reference",
        }),
    )
    declared_class = _enum(trust["declared_class"], f"{path}.declared_class", TRUST_CLASSES)
    verification_mode = _enum(trust["verification_mode"], f"{path}.verification_mode", VERIFICATION_MODES)
    if _boolean(trust["status_promotion_allowed"], f"{path}.status_promotion_allowed") is not False:
        _fail(f"{path}.status_promotion_allowed", "TRUST_PROMOTION_FORBIDDEN", "tool manifests cannot promote claim trust status")
    verifier_id = trust.get("verifier_id")
    verifier_build = trust.get("verifier_build_sha256")
    dependency_hash = trust.get("dependencies_fingerprint_sha256")
    if verifier_id is not None:
        _string(verifier_id, f"{path}.verifier_id", minimum=1, maximum=128)
    if verifier_build is not None:
        _string(verifier_build, f"{path}.verifier_build_sha256", maximum=64, pattern=_SHA256)
    if dependency_hash is not None:
        _string(dependency_hash, f"{path}.dependencies_fingerprint_sha256", maximum=64, pattern=_SHA256)
    if "trust_registry_reference" in trust:
        _string(trust["trust_registry_reference"], f"{path}.trust_registry_reference", maximum=256, nullable=True)
    if verification_mode == "none":
        if any(value is not None for value in (verifier_id, verifier_build, dependency_hash)):
            _fail(path, "VERIFIER_WITHOUT_MODE", "verifier identity and fingerprints require a verification mode")
    else:
        if verifier_id is None or verifier_build is None:
            _fail(path, "VERIFIER_IDENTITY_REQUIRED", "verification modes require verifier_id and verifier_build_sha256")
    if declared_class in {"formal_kernel", "independent_verifier"} and verification_mode == "none":
        _fail(f"{path}.verification_mode", "TRUST_CLASS_REQUIRES_VERIFICATION", "formal kernels and independent verifiers require replay or certificate verification")


def _validate_licensing(value: Any) -> None:
    path = "$.licensing"
    licensing = _object(
        value, path,
        required=frozenset({"spdx_expression", "redistribution_reviewed"}),
        allowed=frozenset({"spdx_expression", "license_evidence_url", "redistribution_reviewed"}),
    )
    spdx = _string(licensing["spdx_expression"], f"{path}.spdx_expression", minimum=1, maximum=128, nullable=True)
    evidence = licensing.get("license_evidence_url")
    if evidence is not None:
        _https_uri(evidence, f"{path}.license_evidence_url")
    reviewed = _boolean(licensing["redistribution_reviewed"], f"{path}.redistribution_reviewed")
    if reviewed and (spdx is None or evidence is None):
        _fail(path, "LICENSE_EVIDENCE_REQUIRED", "redistribution review requires an SPDX expression and HTTPS license evidence URL")


def _validate_manifest(value: Any) -> dict[str, Any]:
    manifest = _object(
        value, "$",
        required=frozenset({
            "manifest_version", "tool", "source", "capabilities", "execution", "trust", "licensing",
        }),
        allowed=frozenset({
            "manifest_version", "tool", "source", "capabilities", "execution", "trust", "licensing", "notes",
        }),
    )
    if type(manifest["manifest_version"]) is not int or manifest["manifest_version"] != 1:
        _fail("$.manifest_version", "UNSUPPORTED_VERSION", "manifest_version must be integer 1")
    _validate_tool(manifest["tool"])
    _validate_source(manifest["source"])
    _validate_capabilities(manifest["capabilities"])
    _validate_execution(manifest["execution"], manifest["capabilities"])
    _validate_trust(manifest["trust"])
    _validate_licensing(manifest["licensing"])
    if "notes" in manifest:
        notes = manifest["notes"]
        if not isinstance(notes, list) or len(notes) > 100:
            _fail("$.notes", "TYPE_ARRAY", "notes must be an array of at most 100 entries")
        for index, note in enumerate(notes):
            _string(note, f"$.notes[{index}]", maximum=2000)
    return manifest


@dataclass(frozen=True, slots=True)
class ValidatedMathematicalToolManifest:
    """Immutable identity of a validated, non-executable tool manifest."""

    canonical_json: str
    sha256: str
    tool_id: str
    category: str
    repository_url: str

    def __post_init__(self) -> None:
        if not isinstance(self.canonical_json, str):
            _fail("$", "INVALID_CANONICAL_JSON", "canonical_json must be text")
        try:
            encoded = self.canonical_json.encode("utf-8", errors="strict")
            if len(encoded) > MAX_MANIFEST_BYTES:
                _fail("$", "MAX_BYTES", f"manifest exceeds {MAX_MANIFEST_BYTES} bytes")
            value = json.loads(
                self.canonical_json,
                object_pairs_hook=_reject_duplicate_keys,
                parse_constant=_reject_non_finite,
            )
        except ManifestValidationError:
            raise
        except (UnicodeEncodeError, json.JSONDecodeError, RecursionError) as exc:
            raise ManifestValidationError("$", "INVALID_CANONICAL_JSON", "canonical manifest JSON is invalid") from exc
        _check_tree(value)
        manifest = _validate_manifest(value)
        expected_canonical = json.dumps(
            manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        expected_hash = hashlib.sha256(expected_canonical.encode("utf-8")).hexdigest()
        if self.canonical_json != expected_canonical or self.sha256 != expected_hash:
            _fail("$", "MANIFEST_IDENTITY_MISMATCH", "canonical manifest and SHA-256 identity do not match")
        if (
            self.tool_id != manifest["tool"]["id"]
            or self.category != manifest["tool"]["category"]
            or self.repository_url != manifest["source"]["repository_url"]
        ):
            _fail("$", "MANIFEST_METADATA_MISMATCH", "manifest summary fields do not match canonical content")

    @classmethod
    def from_json(cls, raw: str | bytes) -> ValidatedMathematicalToolManifest:
        if isinstance(raw, bytes):
            try:
                text = raw.decode("utf-8", errors="strict")
            except UnicodeDecodeError as exc:
                raise ManifestValidationError("$", "INVALID_UTF8", "manifest must be valid UTF-8") from exc
        elif isinstance(raw, str):
            text = raw
        else:
            raise TypeError("raw manifest must be str or bytes")
        if not text:
            _fail("$", "EMPTY_DOCUMENT", "manifest document is empty")
        try:
            encoded = text.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise ManifestValidationError("$", "INVALID_UNICODE", "manifest text contains invalid Unicode") from exc
        if len(encoded) > MAX_MANIFEST_BYTES:
            _fail("$", "MAX_BYTES", f"manifest exceeds {MAX_MANIFEST_BYTES} bytes")
        try:
            value = json.loads(
                text,
                object_pairs_hook=_reject_duplicate_keys,
                parse_constant=_reject_non_finite,
            )
        except ManifestValidationError:
            raise
        except (json.JSONDecodeError, RecursionError) as exc:
            raise ManifestValidationError("$", "INVALID_JSON", "manifest is not valid JSON") from exc
        _check_tree(value)
        manifest = _validate_manifest(value)
        canonical = json.dumps(
            manifest,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        return cls(
            canonical_json=canonical,
            sha256=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
            tool_id=manifest["tool"]["id"],
            category=manifest["tool"]["category"],
            repository_url=manifest["source"]["repository_url"],
        )

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> ValidatedMathematicalToolManifest:
        if not isinstance(value, Mapping):
            raise TypeError("manifest value must be a mapping")
        try:
            copied = copy.deepcopy(dict(value))
            raw = json.dumps(
                copied,
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            )
        except (TypeError, ValueError, RecursionError) as exc:
            raise ManifestValidationError("$", "INVALID_MAPPING", "manifest mapping is not JSON-compatible") from exc
        return cls.from_json(raw)

    def to_dict(self) -> dict[str, Any]:
        return json.loads(self.canonical_json)
