"""Load-bearing contract tests for the Bout match job payload (match-job/v1).

These tests prove behavior a downstream orchestrator (BOT-182) and result
ingestion (BOT-184) will depend on. They go past "the JSON parses": they
meta-validate the schema, validate every committed fixture, mutate valid
payloads to confirm each guard actually fires, exercise the semantic rules
JSON Schema cannot express, drive the CLI end to end, and assert the BOT-99
result-envelope taxonomy never leaks into a job payload.
"""

import copy
import glob
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.join(REPO_ROOT, "scripts")
SCHEMA_PATH = os.path.join(REPO_ROOT, "contracts", "match-job", "v1", "schema.json")
FIXTURES_DIR = os.path.join(REPO_ROOT, "contracts", "match-job", "v1", "fixtures")
INVALID_DIR = os.path.join(FIXTURES_DIR, "invalid")

sys.path.insert(0, SCRIPTS_DIR)
import validate_match_job_contract as v  # noqa: E402


def valid_fixture_paths():
    return sorted(glob.glob(os.path.join(FIXTURES_DIR, "*.json")))


def invalid_fixture_paths():
    return sorted(glob.glob(os.path.join(INVALID_DIR, "*.json")))


def load(path):
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


class SchemaTests(unittest.TestCase):
    def setUp(self):
        self.schema = v.load_schema(SCHEMA_PATH)

    def test_schema_meta_validates(self):
        # Must not raise: the schema is itself a valid JSON Schema.
        v.meta_validate(self.schema)

    def test_schema_declares_draft_2020_12(self):
        self.assertEqual(
            v.schema_draft_uri(self.schema),
            "https://json-schema.org/draft/2020-12/schema",
        )

    def test_schema_is_strict_at_top_level(self):
        # Strictness is the whole point: unknown job fields must be rejected.
        self.assertFalse(self.schema.get("additionalProperties", True))

    def test_schema_pins_protocol_and_endpoint_transport(self):
        defs = self.schema["$defs"]
        self.assertEqual(defs["schema_versions"]["properties"]["protocol_version"]["const"], 0)
        ep = defs["endpoint"]["properties"]
        self.assertEqual(ep["transport"]["const"], "mtls_http_json")
        self.assertEqual(ep["method"]["const"], "POST")
        self.assertEqual(ep["path"]["const"], "/v0/decide")

    def test_no_grpc_or_protobuf_language_in_schema(self):
        text = json.dumps(self.schema).lower()
        for banned in ("grpc", "protobuf", "proto3", "tonic", "prost"):
            self.assertNotIn(banned, text)


class ValidFixtureTests(unittest.TestCase):
    def setUp(self):
        self.schema = v.load_schema(SCHEMA_PATH)
        self.paths = valid_fixture_paths()

    def test_there_are_valid_fixtures(self):
        self.assertGreaterEqual(len(self.paths), 3)

    def test_all_valid_fixtures_pass(self):
        for path in self.paths:
            with self.subTest(fixture=os.path.basename(path)):
                errors = v.validate_file(path, self.schema)
                self.assertEqual(errors, [], "unexpected errors: {}".format(errors))

    def test_fixtures_cover_ranked_challenge_and_test(self):
        queue_types = {load(p)["queue_type"] for p in self.paths}
        self.assertTrue({"ranked", "challenge", "test"}.issubset(queue_types))

    def test_at_least_one_fixture_has_more_than_two_seats(self):
        big = []
        for p in self.paths:
            data = load(p)
            if data["table"]["table_size"] > 2 and len(data["participants"]) > 2:
                big.append(os.path.basename(p))
        self.assertTrue(big, "no fixture exercises a 3+ seat table")

    def test_valid_fixtures_have_no_result_envelope_concepts(self):
        # BOT-99 owns result statuses/failure taxonomy; none may appear here.
        for path in self.paths:
            text = load(path)
            errors = v._result_concept_errors(text)
            self.assertEqual(errors, [], "{}: {}".format(os.path.basename(path), errors))

    def test_valid_fixtures_keep_raw_seed_out_of_public_jobs(self):
        for path in self.paths:
            data = load(path)
            material = data.get("seed", {}).get("material")
            if isinstance(material, dict) and material.get("kind") == "local_test_only":
                self.assertEqual(
                    data["queue_type"],
                    "test",
                    "{} exposes raw seed material outside a test job".format(path),
                )


class InvalidFixtureTests(unittest.TestCase):
    def setUp(self):
        self.schema = v.load_schema(SCHEMA_PATH)

    def test_every_invalid_fixture_fails(self):
        paths = invalid_fixture_paths()
        self.assertGreaterEqual(len(paths), 8)
        for path in paths:
            with self.subTest(fixture=os.path.basename(path)):
                errors = v.validate_file(path, self.schema)
                self.assertNotEqual(errors, [], "expected validation errors")

    def _errors_for(self, name):
        return v.validate_file(os.path.join(INVALID_DIR, name), self.schema)

    def _assert_any(self, errors, needle):
        self.assertTrue(
            any(needle in e for e in errors),
            "no error contained {!r}; errors were {}".format(needle, errors),
        )

    def test_missing_required_field(self):
        self._assert_any(self._errors_for("missing-required-field.json"),
                         "'seed' is a required property")

    def test_unknown_top_level_field(self):
        self._assert_any(self._errors_for("unknown-top-level-field.json"), "status")

    def test_unsupported_queue_type(self):
        self._assert_any(self._errors_for("unsupported-queue-type.json"),
                         "$.queue_type")

    def test_missing_artifact_reference(self):
        self._assert_any(self._errors_for("missing-artifact-reference.json"),
                         "'image_digest' is a required property")

    def test_invalid_endpoint_transport(self):
        self._assert_any(self._errors_for("invalid-endpoint-transport.json"),
                         "$.endpoints[0].transport")

    def test_invalid_endpoint_path(self):
        self._assert_any(self._errors_for("invalid-endpoint-path.json"),
                         "$.endpoints[1].path")

    def test_duplicate_seat(self):
        self._assert_any(self._errors_for("duplicate-seat.json"),
                         "duplicate participant seats")

    def test_participant_endpoint_mismatch(self):
        errors = self._errors_for("participant-endpoint-mismatch.json")
        self._assert_any(errors, "have no endpoint")
        self._assert_any(errors, "have no participant")

    def test_incoherent_blinds(self):
        self._assert_any(self._errors_for("incoherent-blinds.json"),
                         "big_blind")

    def test_raw_seed_in_ranked(self):
        self._assert_any(self._errors_for("raw-seed-in-ranked.json"),
                         "local_test_only seed material is only permitted")

    def test_ante_set_is_rejected(self):
        self._assert_any(self._errors_for("ante-set.json"), "$.table.ante")

    def test_missing_table_seat(self):
        self._assert_any(self._errors_for("missing-table-seat.json"),
                         "missing participants for seats")

    def test_public_host_endpoint(self):
        self._assert_any(self._errors_for("public-host-endpoint.json"),
                         "not a private namespace-local")

    def test_ip_literal_endpoint(self):
        self._assert_any(self._errors_for("ip-literal-endpoint.json"),
                         "IP literal")


class MutationTests(unittest.TestCase):
    """Mutate a known-good payload to prove each guard fires in isolation."""

    def setUp(self):
        self.schema = v.load_schema(SCHEMA_PATH)
        self.base = load(os.path.join(FIXTURES_DIR, "challenge-match.json"))
        # The base must be valid, otherwise mutation tests prove nothing.
        self.assertEqual(v.validate_payload(self.base, self.schema), [])

    def mutate(self, fn):
        payload = copy.deepcopy(self.base)
        fn(payload)
        return v.validate_payload(payload, self.schema)

    def test_unknown_nested_field_fails(self):
        errors = self.mutate(lambda p: p["table"].__setitem__("rake", 5))
        self.assertNotEqual(errors, [])

    def test_wrong_schema_version_fails(self):
        errors = self.mutate(lambda p: p.__setitem__("schema_version", 2))
        self.assertNotEqual(errors, [])

    def test_wrong_protocol_version_fails(self):
        errors = self.mutate(
            lambda p: p["schema_versions"].__setitem__("protocol_version", 1)
        )
        self.assertNotEqual(errors, [])

    def test_scheme_in_host_rejected_by_pattern(self):
        # A host carrying a scheme/path fails the JSON Schema host pattern.
        errors = self.mutate(
            lambda p: p["endpoints"][0].__setitem__("host", "https://example.com")
        )
        self.assertNotEqual(errors, [])

    def test_clean_public_host_rejected_by_semantics(self):
        # A syntactically clean public FQDN passes the pattern but the semantic
        # namespace-local policy rejects it.
        errors = self.mutate(
            lambda p: p["endpoints"][0].__setitem__("host", "bots.example.com")
        )
        self.assertTrue(
            any("namespace-local" in e for e in errors), errors
        )

    def test_stack_below_big_blind_fails(self):
        errors = self.mutate(lambda p: p["table"].__setitem__("initial_stack", 10))
        self.assertTrue(any("initial_stack" in e for e in errors), errors)

    def test_starting_stack_override_below_big_blind_fails(self):
        errors = self.mutate(
            lambda p: p["participants"][0].__setitem__("starting_stack", 1)
        )
        self.assertTrue(any("starting_stack" in e for e in errors), errors)

    def test_out_of_range_seat_fails(self):
        def bump(p):
            p["participants"][2]["seat"] = 7
            p["endpoints"][2]["seat"] = 7
        errors = self.mutate(bump)
        self.assertTrue(any("outside" in e for e in errors), errors)

    def test_raw_seed_in_challenge_fails(self):
        def add_seed(p):
            p["seed"]["material"] = {
                "kind": "local_test_only",
                "seed_hex": "00112233445566778899aabbccddeeff"
                "00112233445566778899aabbccddeeff",
            }
        errors = self.mutate(add_seed)
        self.assertTrue(
            any("local_test_only" in e for e in errors), errors
        )

    def test_short_commitment_fails(self):
        errors = self.mutate(lambda p: p["seed"].__setitem__("commitment", "abcd"))
        self.assertNotEqual(errors, [])

    def test_bad_image_digest_fails(self):
        errors = self.mutate(
            lambda p: p["participants"][0]["artifacts"].__setitem__(
                "image_digest", "latest"
            )
        )
        self.assertNotEqual(errors, [])

    def test_result_status_value_anywhere_fails(self):
        # Even hidden in an otherwise-allowed string field, a BOT-99 terminal
        # status value is rejected.
        errors = self.mutate(lambda p: p.__setitem__("match_id", "completed"))
        self.assertTrue(
            any("terminal status" in e for e in errors), errors
        )


class CliTests(unittest.TestCase):
    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = v.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_meta_only_succeeds(self):
        code, out, _ = self.run_cli(["--meta-only", "--schema", SCHEMA_PATH])
        self.assertEqual(code, 0)
        self.assertIn("schema OK", out)

    def test_valid_fixtures_exit_zero(self):
        code, out, _ = self.run_cli(["--schema", SCHEMA_PATH] + valid_fixture_paths())
        self.assertEqual(code, 0)
        self.assertIn("PASS", out)

    def test_invalid_fixture_exits_nonzero_with_diagnostics(self):
        path = os.path.join(INVALID_DIR, "duplicate-seat.json")
        code, _, err = self.run_cli(["--schema", SCHEMA_PATH, path])
        self.assertEqual(code, 1)
        self.assertIn("duplicate-seat.json", err)
        self.assertIn("duplicate participant seats", err)

    def test_missing_file_is_reported_not_crashed(self):
        code, _, err = self.run_cli(
            ["--schema", SCHEMA_PATH, os.path.join(INVALID_DIR, "does-not-exist.json")]
        )
        self.assertEqual(code, 1)
        self.assertIn("file not found", err)

    def test_no_files_without_meta_only_errors(self):
        code, _, err = self.run_cli(["--schema", SCHEMA_PATH])
        self.assertEqual(code, 2)
        self.assertIn("no payload files", err)


if __name__ == "__main__":
    unittest.main()
