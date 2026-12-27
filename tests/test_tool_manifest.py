from __future__ import annotations

import json
from pathlib import Path
import unittest

from aletheia.domain.tool_manifest import (
    MAX_MANIFEST_BYTES,
    ManifestValidationError,
    ValidatedMathematicalToolManifest,
)


def valid_manifest() -> dict[str, object]:
    return {
        "manifest_version": 1,
        "tool": {
            "id": "lean4.kernel",
            "name": "Lean 4 Kernel",
            "category": "formal_kernel",
            "version": "4.12.0",
            "description": "Pinned formal proof checker.",
        },
        "source": {
            "repository_url": "https://github.com/leanprover/lean4",
            "owner": "leanprover",
            "repository": "lean4",
            "origin": "upstream",
            "ref": "v4.12.0",
            "snapshot_complete": False,
        },
        "capabilities": {
            "mathematical_domains": ["logic", "type_theory"],
            "input_formats": ["lean"],
            "output_artifacts": ["formal_proof", "kernel_trace"],
            "supports_deterministic_replay": True,
            "requires_network": False,
        },
        "execution": {
            "runtime": "lean",
            "runtime_version": "4.12.0",
            "command_argv": ["lake", "env", "lean", "Main.lean"],
            "configuration_sha256": "a" * 64,
            "environment_sha256": "b" * 64,
            "timeout_seconds": 120,
            "memory_limit_mb": 2048,
            "network_mode": "disabled",
            "deterministic": True,
            "seed": 0,
        },
        "trust": {
            "declared_class": "formal_kernel",
            "verification_mode": "replay",
            "verifier_id": "lean-kernel-v4",
            "verifier_build_sha256": "c" * 64,
            "dependencies_fingerprint_sha256": "d" * 64,
            "status_promotion_allowed": False,
            "trust_registry_reference": "formal-kernels/lean4",
        },
        "licensing": {
            "spdx_expression": "Apache-2.0",
            "license_evidence_url": "https://github.com/leanprover/lean4/blob/master/LICENSE",
            "redistribution_reviewed": True,
        },
        "notes": ["Manifest is declarative and never executes its command_argv."],
    }


class MathematicalToolManifestTests(unittest.TestCase):
    def assert_manifest_error(self, value: str | bytes, expected_code: str) -> None:
        with self.assertRaises(ManifestValidationError) as raised:
            ValidatedMathematicalToolManifest.from_json(value)
        self.assertEqual(raised.exception.code, expected_code)

    def test_checked_in_json_schema_is_valid_and_preserves_trust_boundaries(self) -> None:
        schema_path = Path(__file__).resolve().parents[1] / "schemas" / "mathematical-tool-manifest.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
        self.assertEqual(schema["properties"]["manifest_version"]["const"], 1)
        self.assertEqual(schema["properties"]["trust"]["properties"]["status_promotion_allowed"]["const"], False)
        self.assertGreaterEqual(len(schema["allOf"]), 8)
        self.assertEqual(
            schema["properties"]["source"]["properties"]["repository_url"]["pattern"],
            "^https://",
        )

    def test_valid_manifest_is_normalized_and_hashed_deterministically(self) -> None:
        first = ValidatedMathematicalToolManifest.from_mapping(valid_manifest())
        second = ValidatedMathematicalToolManifest.from_mapping(valid_manifest())
        self.assertEqual(first.sha256, second.sha256)
        self.assertEqual(first.canonical_json, second.canonical_json)
        self.assertEqual(len(first.sha256), 64)
        self.assertEqual(first.tool_id, "lean4.kernel")
        self.assertEqual(first.category, "formal_kernel")
        self.assertEqual(first.repository_url, "https://github.com/leanprover/lean4")

    def test_valid_manifest_accepts_utf8_bytes(self) -> None:
        raw = json.dumps(valid_manifest(), ensure_ascii=False).encode("utf-8")
        parsed = ValidatedMathematicalToolManifest.from_json(raw)
        self.assertEqual(parsed.to_dict()["tool"]["name"], "Lean 4 Kernel")

    def test_canonical_json_is_stable_across_input_property_order(self) -> None:
        original = valid_manifest()
        reordered = {
            key: original[key]
            for key in reversed(tuple(original.keys()))
        }
        first = ValidatedMathematicalToolManifest.from_mapping(original)
        second = ValidatedMathematicalToolManifest.from_mapping(reordered)
        self.assertEqual(first.canonical_json, second.canonical_json)
        self.assertEqual(first.sha256, second.sha256)

    def test_non_finite_exponent_numbers_are_rejected(self) -> None:
        raw = json.dumps(valid_manifest()).replace('"seed": 0', '"seed": 1e10000')
        self.assert_manifest_error(raw, "NON_FINITE_NUMBER")

    def test_raw_python_string_with_surrogate_is_rejected_without_leaking_encoding_error(self) -> None:
        with self.assertRaises(ManifestValidationError) as raised:
            ValidatedMathematicalToolManifest.from_json("\ud800")
        self.assertEqual(raised.exception.code, "INVALID_UNICODE")

    def test_validated_manifest_constructor_rechecks_canonical_identity(self) -> None:
        parsed = ValidatedMathematicalToolManifest.from_mapping(valid_manifest())
        with self.assertRaises(ManifestValidationError) as raised:
            ValidatedMathematicalToolManifest(
                canonical_json=parsed.canonical_json,
                sha256="0" * 64,
                tool_id=parsed.tool_id,
                category=parsed.category,
                repository_url=parsed.repository_url,
            )
        self.assertEqual(raised.exception.code, "MANIFEST_IDENTITY_MISMATCH")

    def test_from_mapping_does_not_retain_mutable_input_references(self) -> None:
        source = valid_manifest()
        parsed = ValidatedMathematicalToolManifest.from_mapping(source)
        source["tool"]["name"] = "mutated after validation"
        source["capabilities"]["mathematical_domains"].append("untrusted")
        self.assertEqual(parsed.to_dict()["tool"]["name"], "Lean 4 Kernel")
        self.assertNotIn("untrusted", parsed.to_dict()["capabilities"]["mathematical_domains"])

    def test_duplicate_json_keys_are_rejected_at_all_object_levels(self) -> None:
        self.assert_manifest_error(
            '{"manifest_version":1,"manifest_version":1}',
            "DUPLICATE_KEY",
        )
        self.assert_manifest_error(
            '{"tool":{"id":"a","id":"b"}}',
            "DUPLICATE_KEY",
        )

    def test_non_finite_json_numbers_are_rejected(self) -> None:
        raw = json.dumps(valid_manifest()).replace('"timeout_seconds": 120', '"timeout_seconds": NaN')
        self.assert_manifest_error(raw, "NON_FINITE_NUMBER")

    def test_invalid_utf8_bytes_are_rejected(self) -> None:
        self.assert_manifest_error(b"\xff\xfe\xfa", "INVALID_UTF8")

    def test_unpaired_unicode_surrogates_are_rejected(self) -> None:
        raw = json.dumps(valid_manifest()).replace(
            '"Lean 4 Kernel"',
            '"\\ud800"',
        )
        self.assert_manifest_error(raw, "INVALID_UNICODE")

    def test_unpaired_unicode_in_object_keys_is_rejected(self) -> None:
        raw = json.dumps(valid_manifest()).replace(
            '"manifest_version": 1',
            '"\\ud800": 1, "manifest_version": 1',
        )
        self.assert_manifest_error(raw, "INVALID_UNICODE")

    def test_manifest_size_limit_is_enforced_before_json_parsing(self) -> None:
        raw = " " * (MAX_MANIFEST_BYTES + 1)
        self.assert_manifest_error(raw, "MAX_BYTES")

    def test_json_nesting_limit_is_enforced(self) -> None:
        manifest = valid_manifest()
        manifest["notes"] = [[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[["too deep"]]]]]]]]]]]]]]]]]]]]]]]]]]]]]]]]]]]
        raw = json.dumps(manifest)
        self.assert_manifest_error(raw, "MAX_DEPTH")

    def test_root_must_be_an_object_with_exact_fields(self) -> None:
        self.assert_manifest_error("[]", "TYPE_OBJECT")
        manifest = valid_manifest()
        manifest["unexpected"] = True
        with self.assertRaises(ManifestValidationError) as raised:
            ValidatedMathematicalToolManifest.from_mapping(manifest)
        self.assertEqual(raised.exception.code, "UNKNOWN_FIELD")

    def test_manifest_version_requires_integer_one_not_boolean(self) -> None:
        manifest = valid_manifest()
        manifest["manifest_version"] = True
        with self.assertRaises(ManifestValidationError) as raised:
            ValidatedMathematicalToolManifest.from_mapping(manifest)
        self.assertEqual(raised.exception.code, "UNSUPPORTED_VERSION")

    def test_tool_id_pattern_and_nested_unknown_fields_are_enforced(self) -> None:
        manifest = valid_manifest()
        manifest["tool"]["id"] = "../kernel"
        with self.assertRaises(ManifestValidationError) as raised:
            ValidatedMathematicalToolManifest.from_mapping(manifest)
        self.assertEqual(raised.exception.code, "STRING_PATTERN")

        manifest = valid_manifest()
        manifest["tool"]["shell"] = "bash"
        with self.assertRaises(ManifestValidationError) as raised:
            ValidatedMathematicalToolManifest.from_mapping(manifest)
        self.assertEqual(raised.exception.code, "UNKNOWN_FIELD")

    def test_repository_urls_require_https_without_credentials_or_local_hosts(self) -> None:
        invalid_urls = (
            "http://github.com/leanprover/lean4",
            "https://user:password@github.com/leanprover/lean4",
            "https://127.0.0.1/leanprover/lean4",
            "https://localhost/leanprover/lean4",
            "https://github.com/leanprover/lean4?token=secret",
            "https://github.com/leanprover/lean4#readme",
            "https://github.com/leanprover/lean4\\evil",
        )
        for uri in invalid_urls:
            manifest = valid_manifest()
            manifest["source"]["repository_url"] = uri
            with self.subTest(uri=uri), self.assertRaises(ManifestValidationError):
                ValidatedMathematicalToolManifest.from_mapping(manifest)

    def test_github_repository_url_must_match_owner_and_repository(self) -> None:
        manifest = valid_manifest()
        manifest["source"]["repository_url"] = "https://github.com/other/lean4"
        with self.assertRaises(ManifestValidationError) as raised:
            ValidatedMathematicalToolManifest.from_mapping(manifest)
        self.assertEqual(raised.exception.code, "REPOSITORY_IDENTITY_MISMATCH")

    def test_forks_and_mirrors_require_explicit_upstream(self) -> None:
        for origin in ("fork", "mirror"):
            manifest = valid_manifest()
            manifest["source"]["origin"] = origin
            with self.subTest(origin=origin), self.assertRaises(ManifestValidationError) as raised:
                ValidatedMathematicalToolManifest.from_mapping(manifest)
            self.assertEqual(raised.exception.code, "UPSTREAM_REQUIRED")

    def test_artifact_paths_reject_traversal_absolute_and_windows_paths(self) -> None:
        for unsafe_path in ("../secret.txt", "/etc/passwd", "C:\\Windows\\system.ini", "safe/../../escape", "folder\\file"):
            manifest = valid_manifest()
            manifest["source"]["artifact_path"] = unsafe_path
            with self.subTest(path=unsafe_path), self.assertRaises(ManifestValidationError) as raised:
                ValidatedMathematicalToolManifest.from_mapping(manifest)
            self.assertEqual(raised.exception.code, "UNSAFE_PATH")

    def test_complete_source_snapshot_requires_commit_artifact_and_blob_hash(self) -> None:
        manifest = valid_manifest()
        manifest["source"]["snapshot_complete"] = True
        with self.assertRaises(ManifestValidationError) as raised:
            ValidatedMathematicalToolManifest.from_mapping(manifest)
        self.assertEqual(raised.exception.code, "INCOMPLETE_SNAPSHOT")

        manifest["source"].update({
            "commit_sha": "1" * 40,
            "artifact_path": "src/Main.lean",
            "blob_sha": "2" * 40,
        })
        parsed = ValidatedMathematicalToolManifest.from_mapping(manifest)
        self.assertEqual(parsed.to_dict()["source"]["artifact_path"], "src/Main.lean")

    def test_commit_and_blob_hashes_must_use_exact_lowercase_formats(self) -> None:
        for field, value in (("commit_sha", "A" * 40), ("blob_sha", "z" * 40)):
            manifest = valid_manifest()
            manifest["source"][field] = value
            with self.subTest(field=field), self.assertRaises(ManifestValidationError):
                ValidatedMathematicalToolManifest.from_mapping(manifest)

    def test_arrays_reject_duplicate_and_unhashable_artifact_values(self) -> None:
        manifest = valid_manifest()
        manifest["capabilities"]["mathematical_domains"] = ["logic", "logic"]
        with self.assertRaises(ManifestValidationError) as raised:
            ValidatedMathematicalToolManifest.from_mapping(manifest)
        self.assertEqual(raised.exception.code, "DUPLICATE_ITEM")

        manifest = valid_manifest()
        manifest["capabilities"]["output_artifacts"] = [["formal_proof"]]
        with self.assertRaises(ManifestValidationError) as raised:
            ValidatedMathematicalToolManifest.from_mapping(manifest)
        self.assertEqual(raised.exception.code, "INVALID_ENUM")

    def test_boolean_values_cannot_masquerade_as_timeout_or_seed_integers(self) -> None:
        for field, value in (("timeout_seconds", True), ("seed", False)):
            manifest = valid_manifest()
            manifest["execution"][field] = value
            with self.subTest(field=field), self.assertRaises(ManifestValidationError) as raised:
                ValidatedMathematicalToolManifest.from_mapping(manifest)
            self.assertEqual(raised.exception.code, "TYPE_INTEGER")

    def test_command_argv_requires_non_empty_nul_free_arguments(self) -> None:
        for argv in ([], ["lake", "lean\x00file"]):
            manifest = valid_manifest()
            manifest["execution"]["command_argv"] = argv
            with self.subTest(argv=argv), self.assertRaises(ManifestValidationError):
                ValidatedMathematicalToolManifest.from_mapping(manifest)

    def test_network_and_deterministic_replay_contracts_must_agree(self) -> None:
        manifest = valid_manifest()
        manifest["capabilities"]["requires_network"] = True
        manifest["execution"]["network_mode"] = "disabled"
        with self.assertRaises(ManifestValidationError) as raised:
            ValidatedMathematicalToolManifest.from_mapping(manifest)
        self.assertEqual(raised.exception.code, "NETWORK_CONTRACT")

        manifest = valid_manifest()
        manifest["capabilities"]["supports_deterministic_replay"] = True
        manifest["execution"]["deterministic"] = False
        with self.assertRaises(ManifestValidationError) as raised:
            ValidatedMathematicalToolManifest.from_mapping(manifest)
        self.assertEqual(raised.exception.code, "REPLAY_CONTRACT")

    def test_manifest_can_never_promote_claim_trust_status(self) -> None:
        manifest = valid_manifest()
        manifest["trust"]["status_promotion_allowed"] = True
        with self.assertRaises(ManifestValidationError) as raised:
            ValidatedMathematicalToolManifest.from_mapping(manifest)
        self.assertEqual(raised.exception.code, "TRUST_PROMOTION_FORBIDDEN")

    def test_formal_kernel_requires_verification_mode_and_build_identity(self) -> None:
        manifest = valid_manifest()
        manifest["trust"].update({
            "verification_mode": "none",
            "verifier_id": None,
            "verifier_build_sha256": None,
            "dependencies_fingerprint_sha256": None,
        })
        with self.assertRaises(ManifestValidationError) as raised:
            ValidatedMathematicalToolManifest.from_mapping(manifest)
        self.assertEqual(raised.exception.code, "TRUST_CLASS_REQUIRES_VERIFICATION")

        manifest = valid_manifest()
        manifest["trust"]["verifier_build_sha256"] = None
        with self.assertRaises(ManifestValidationError) as raised:
            ValidatedMathematicalToolManifest.from_mapping(manifest)
        self.assertEqual(raised.exception.code, "VERIFIER_IDENTITY_REQUIRED")

    def test_verifier_fingerprints_are_forbidden_without_verification_mode(self) -> None:
        manifest = valid_manifest()
        manifest["trust"]["verification_mode"] = "none"
        with self.assertRaises(ManifestValidationError) as raised:
            ValidatedMathematicalToolManifest.from_mapping(manifest)
        self.assertEqual(raised.exception.code, "VERIFIER_WITHOUT_MODE")

    def test_redistribution_review_requires_license_expression_and_evidence(self) -> None:
        manifest = valid_manifest()
        manifest["licensing"]["license_evidence_url"] = None
        with self.assertRaises(ManifestValidationError) as raised:
            ValidatedMathematicalToolManifest.from_mapping(manifest)
        self.assertEqual(raised.exception.code, "LICENSE_EVIDENCE_REQUIRED")

        manifest = valid_manifest()
        manifest["licensing"]["spdx_expression"] = ""
        with self.assertRaises(ManifestValidationError) as raised:
            ValidatedMathematicalToolManifest.from_mapping(manifest)
        self.assertEqual(raised.exception.code, "STRING_LENGTH")

    def test_unreviewed_proprietary_manifest_remains_valid_but_not_redistributable(self) -> None:
        manifest = valid_manifest()
        manifest["licensing"] = {
            "spdx_expression": None,
            "redistribution_reviewed": False,
        }
        parsed = ValidatedMathematicalToolManifest.from_mapping(manifest)
        self.assertFalse(parsed.to_dict()["licensing"]["redistribution_reviewed"])

    def test_mapping_rejects_non_json_values_and_non_string_keys(self) -> None:
        manifest = valid_manifest()
        manifest["execution"]["extra"] = float("nan")
        with self.assertRaises(ManifestValidationError) as raised:
            ValidatedMathematicalToolManifest.from_mapping(manifest)
        self.assertEqual(raised.exception.code, "INVALID_MAPPING")

        manifest = valid_manifest()
        manifest["notes"] = [{1: "not a string key"}]
        with self.assertRaises(ManifestValidationError) as raised:
            ValidatedMathematicalToolManifest.from_mapping(manifest)
        self.assertEqual(raised.exception.code, "INVALID_MAPPING")


if __name__ == "__main__":
    unittest.main()
