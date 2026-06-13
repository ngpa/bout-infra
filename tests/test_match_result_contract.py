"""Tests for the v0 match result envelope contract (BOT-99).

These tests do two complementary things:

1. Walk the committed fixture tree and assert every valid fixture is accepted
   and every invalid fixture is rejected *for a precise, named reason* (not just
   "some error"). This keeps the negative fixtures honest.

2. Start from a known-good envelope and mutate one rule at a time, proving each
   contract guarantee is load-bearing — removing the guarantee from the
   validator would make one of these fail.

Run with::

    python3 -m unittest discover -s tests
"""

from __future__ import annotations

import copy
import json
import os
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "scripts"))

import validate_match_result_contract as contract  # noqa: E402

FIXTURE_ROOT = os.path.join(
    REPO_ROOT, "contracts", "match-result", "v0", "fixtures"
)
INVALID_ROOT = os.path.join(FIXTURE_ROOT, "invalid")


def load(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def valid_fixture(name: str) -> dict:
    return load(os.path.join(FIXTURE_ROOT, name))


def errors_contain(errors, needle: str) -> bool:
    return any(needle in e for e in errors)


# Each invalid fixture is paired with a substring that must appear in the
# rejection reasons. This is what makes negative fixtures meaningful: the
# fixture must fail for *this* contract reason, not incidentally.
INVALID_FIXTURE_REASONS = {
    "missing_failure_metadata.json": "requires structured failure metadata",
    "setup_runtime_phase_collapsed.json": "Setup and in-match runtime failures must not collapse",
    "infrastructure_error_without_phase.json": "'infrastructure_error' is a failure kind and requires an explicit phase",
    "completed_missing_replay_ref.json": "completed result must reference a replay artifact",
    "single_seat_result.json": "2+ seats",
    "raw_seed_leak.json": "banned field 'raw_seed'",
    "embedded_job_payload.json": "must reference the BOT-85 job payload by id/version only",
    "credential_leak.json": "banned field 'registry_password'",
    "unknown_seat_outcome.json": "references unknown seat 7",
    "completed_with_failure.json": "must not carry failure metadata",
    "aborted_wrong_phase.json": "requires phase in ['control_plane']",
    "duplicate_seat.json": "duplicate seat_id",
    "completed_replay_missing_validation.json": "validation: required object is missing",
    "infrastructure_error_status.json": "status: must be one of",
    "setup_failed_with_replay.json": "setup-phase failure must not carry an in-match replay",
    "non_completed_validated_replay.json": "must not report a 'validated' replay",
    "completed_incomplete_outcomes.json": "missing outcomes for seat(s) [2]",
    "completed_duplicate_outcome_seat.json": "duplicate outcome seat_id(s) [0]",
    "completed_outcome_missing_fields.json": "requires an integer chip result",
    "malformed_log_ref.json": "artifacts.logs[0]: artifact reference must be an object",
    "malformed_result_manifest.json": "artifacts.result_manifest.uri",
}


class ValidFixtureTests(unittest.TestCase):
    def test_all_valid_fixtures_accepted(self):
        names = [
            n
            for n in os.listdir(FIXTURE_ROOT)
            if n.endswith(".json")
        ]
        self.assertTrue(names, "expected valid fixtures at the fixture root")
        for name in sorted(names):
            with self.subTest(fixture=name):
                errors = contract.validate_envelope(valid_fixture(name))
                self.assertEqual(
                    errors, [], f"{name} should be valid but got: {errors}"
                )

    def test_every_terminal_status_has_a_valid_fixture(self):
        seen = set()
        for name in os.listdir(FIXTURE_ROOT):
            if not name.endswith(".json"):
                continue
            env = valid_fixture(name)
            if not contract.validate_envelope(env):
                seen.add(env["status"])
        self.assertEqual(
            seen,
            set(contract.TERMINAL_STATUSES),
            "every terminal status needs at least one passing valid fixture",
        )

    def test_completed_multi_seat_fixture_has_three_plus_seats(self):
        env = valid_fixture("completed_six_max.json")
        self.assertEqual(env["status"], "completed")
        seats = {p["seat_id"] for p in env["participants"]}
        self.assertGreaterEqual(
            len(seats), 3, "contract must prove non-heads-up support"
        )
        self.assertEqual(contract.validate_envelope(env), [])

    def test_setup_failure_is_setup_phase_and_has_no_replay(self):
        env = valid_fixture("setup_failed.json")
        self.assertEqual(env["status"], "setup_failed")
        self.assertEqual(env["failure"]["failure_phase"], "setup")
        self.assertIsNone(
            env["artifacts"]["replay"],
            "a setup failure must not fabricate an in-match replay",
        )

    def test_runtime_failure_is_runtime_phase_with_partial_replay(self):
        env = valid_fixture("runtime_failed.json")
        self.assertEqual(env["status"], "runtime_failed")
        self.assertEqual(env["failure"]["failure_phase"], "runtime")
        self.assertIsNotNone(env["artifacts"]["replay"])
        self.assertNotEqual(
            env["artifacts"]["replay"]["validation"]["status"], "validated"
        )

    def test_canceled_and_aborted_are_distinct_phases(self):
        canceled = valid_fixture("canceled.json")
        aborted = valid_fixture("aborted.json")
        self.assertEqual(canceled["status"], "canceled")
        self.assertEqual(aborted["status"], "aborted")
        self.assertIn(canceled["failure"]["failure_phase"], ("setup", "runtime"))
        self.assertEqual(aborted["failure"]["failure_phase"], "control_plane")

    def test_infrastructure_error_is_a_kind_under_a_phase_not_a_status(self):
        env = valid_fixture("setup_failed_infrastructure.json")
        self.assertEqual(env["status"], "setup_failed")
        self.assertEqual(env["failure"]["failure_kind"], "infrastructure_error")
        self.assertIn(env["failure"]["failure_phase"], contract.FAILURE_PHASES)
        self.assertEqual(contract.validate_envelope(env), [])
        self.assertNotIn("infrastructure_error", contract.TERMINAL_STATUSES)

    def test_completed_replay_is_validated(self):
        for name in ("completed_six_max.json", "completed_heads_up.json"):
            env = valid_fixture(name)
            self.assertEqual(
                env["artifacts"]["replay"]["validation"]["status"], "validated"
            )

    def test_job_ref_is_a_reference_not_an_embedded_payload(self):
        env = valid_fixture("completed_six_max.json")
        self.assertLessEqual(
            set(env["job_ref"].keys()), contract.JOB_REF_ALLOWED_KEYS
        )
        # job_schema_version mirrors BOT-85's integer schema_version const
        # (match-job/v1 ships schema_version 1).
        self.assertEqual(env["job_ref"]["job_schema_version"], 1)
        self.assertIsInstance(env["job_ref"]["job_schema_version"], int)

    def test_job_ref_rejects_non_integer_version(self):
        env = copy.deepcopy(valid_fixture("completed_six_max.json"))
        env["job_ref"]["job_schema_version"] = "match_job.v0"
        self.assertTrue(
            errors_contain(
                contract.validate_envelope(env),
                "job_ref.job_schema_version: required positive integer",
            )
        )


class InvalidFixtureTests(unittest.TestCase):
    def test_all_invalid_fixtures_rejected_for_named_reason(self):
        names = [n for n in os.listdir(INVALID_ROOT) if n.endswith(".json")]
        self.assertTrue(names, "expected invalid fixtures")
        # Every invalid fixture must have a declared expected reason.
        self.assertEqual(
            set(names),
            set(INVALID_FIXTURE_REASONS),
            "every invalid fixture must be paired with an expected rejection reason",
        )
        for name in sorted(names):
            with self.subTest(fixture=name):
                errors = contract.validate_envelope(
                    load(os.path.join(INVALID_ROOT, name))
                )
                self.assertTrue(errors, f"{name} should be rejected")
                needle = INVALID_FIXTURE_REASONS[name]
                self.assertTrue(
                    errors_contain(errors, needle),
                    f"{name} rejected, but not for the expected reason "
                    f"{needle!r}; got: {errors}",
                )


class MutationRuleTests(unittest.TestCase):
    """Mutate a known-good envelope to prove each rule is load-bearing."""

    def setUp(self):
        self.base = valid_fixture("completed_six_max.json")
        # Sanity: baseline really is valid.
        self.assertEqual(contract.validate_envelope(self.base), [])

    def mutate(self, **changes) -> dict:
        env = copy.deepcopy(self.base)
        env.update(changes)
        return env

    def test_schema_version_must_match(self):
        env = self.mutate(schema_version="match_result.v1")
        self.assertTrue(
            errors_contain(contract.validate_envelope(env), "schema_version")
        )

    def test_status_enum_is_closed(self):
        env = self.mutate(status="weird_status")
        self.assertTrue(
            errors_contain(
                contract.validate_envelope(env), "status: must be one of"
            )
        )

    def test_infrastructure_error_is_not_a_valid_status(self):
        env = self.mutate(status="infrastructure_error")
        self.assertTrue(
            errors_contain(
                contract.validate_envelope(env), "status: must be one of"
            )
        )

    def test_two_unique_seats_required(self):
        env = copy.deepcopy(self.base)
        env["participants"] = env["participants"][:1]
        env["participant_outcomes"] = env["participant_outcomes"][:1]
        self.assertTrue(
            errors_contain(contract.validate_envelope(env), "2+ seats")
        )

    def test_duplicate_seats_rejected(self):
        env = copy.deepcopy(self.base)
        env["participants"][1]["seat_id"] = env["participants"][0]["seat_id"]
        self.assertTrue(
            errors_contain(contract.validate_envelope(env), "duplicate seat_id")
        )

    def test_outcomes_must_reference_known_seats(self):
        env = copy.deepcopy(self.base)
        env["participant_outcomes"][0]["seat_id"] = 99
        self.assertTrue(
            errors_contain(
                contract.validate_envelope(env), "references unknown seat 99"
            )
        )

    def test_completed_requires_replay(self):
        env = copy.deepcopy(self.base)
        env["artifacts"]["replay"] = None
        self.assertTrue(
            errors_contain(
                contract.validate_envelope(env),
                "completed result must reference a replay artifact",
            )
        )

    def test_completed_outcomes_must_cover_every_seat(self):
        env = copy.deepcopy(self.base)
        env["participant_outcomes"] = env["participant_outcomes"][:-1]
        self.assertTrue(
            errors_contain(
                contract.validate_envelope(env),
                "missing outcomes for seat(s)",
            )
        )

    def test_completed_outcomes_reject_duplicate_seat(self):
        env = copy.deepcopy(self.base)
        env["participant_outcomes"][1]["seat_id"] = env["participant_outcomes"][0][
            "seat_id"
        ]
        self.assertTrue(
            errors_contain(
                contract.validate_envelope(env),
                "duplicate outcome seat_id(s)",
            )
        )

    def test_completed_outcome_requires_shape(self):
        env = copy.deepcopy(self.base)
        del env["participant_outcomes"][0]["net_chips"]
        del env["participant_outcomes"][0]["outcome"]
        errors = contract.validate_envelope(env)
        self.assertTrue(errors_contain(errors, "requires an integer chip result"))
        self.assertTrue(errors_contain(errors, "requires a non-empty outcome string"))

    def test_setup_phase_failure_must_not_carry_replay(self):
        env = copy.deepcopy(self.base)
        env["status"] = "setup_failed"
        env["participant_outcomes"] = []
        env["failure"] = {
            "failure_phase": "setup",
            "failure_kind": "bot_pod_unready",
            "failure_message": "no match ran",
        }
        # replay object is still present from the completed baseline.
        self.assertTrue(
            errors_contain(
                contract.validate_envelope(env),
                "setup-phase failure must not carry an in-match replay",
            )
        )

    def test_non_completed_must_not_report_validated_replay(self):
        env = copy.deepcopy(self.base)
        env["status"] = "runtime_failed"
        env["participant_outcomes"] = [
            {"seat_id": p["seat_id"], "rank": None, "net_chips": 0, "outcome": "forfeited"}
            for p in env["participants"]
        ]
        env["failure"] = {
            "failure_phase": "runtime",
            "failure_kind": "bot_action_timeout",
            "failure_message": "still validated replay",
        }
        # replay validation.status is still 'validated' from the baseline.
        self.assertTrue(
            errors_contain(
                contract.validate_envelope(env),
                "must not report a 'validated' replay",
            )
        )

    def test_malformed_log_ref_rejected(self):
        env = copy.deepcopy(self.base)
        env["artifacts"]["logs"] = ["not-a-ref"]
        self.assertTrue(
            errors_contain(
                contract.validate_envelope(env),
                "artifacts.logs[0]: artifact reference must be an object",
            )
        )

    def test_malformed_result_manifest_rejected(self):
        env = copy.deepcopy(self.base)
        env["artifacts"]["result_manifest"] = {"uri": "not-uri"}
        self.assertTrue(
            errors_contain(
                contract.validate_envelope(env), "artifacts.result_manifest.uri"
            )
        )

    def test_completed_requires_validated_replay(self):
        env = copy.deepcopy(self.base)
        env["artifacts"]["replay"]["validation"]["status"] = "failed"
        self.assertTrue(
            errors_contain(
                contract.validate_envelope(env),
                "completed result requires a 'validated' replay",
            )
        )

    def test_replay_requires_validation_shape(self):
        env = copy.deepcopy(self.base)
        del env["artifacts"]["replay"]["validation"]
        self.assertTrue(
            errors_contain(
                contract.validate_envelope(env),
                "validation: required object is missing",
            )
        )

    def test_completed_must_not_carry_failure(self):
        env = copy.deepcopy(self.base)
        env["failure"] = {
            "failure_phase": "runtime",
            "failure_kind": "bot_action_timeout",
            "failure_message": "nope",
        }
        self.assertTrue(
            errors_contain(
                contract.validate_envelope(env),
                "must not carry failure metadata",
            )
        )

    def test_non_completed_requires_failure(self):
        env = copy.deepcopy(self.base)
        env["status"] = "runtime_failed"
        env["failure"] = None
        self.assertTrue(
            errors_contain(
                contract.validate_envelope(env),
                "requires structured failure metadata",
            )
        )

    def test_setup_runtime_phase_must_not_collapse(self):
        env = copy.deepcopy(self.base)
        env["status"] = "setup_failed"
        env["artifacts"]["replay"] = None
        env["participant_outcomes"] = []
        env["failure"] = {
            "failure_phase": "runtime",
            "failure_kind": "bot_pod_unready",
            "failure_message": "mislabeled",
        }
        self.assertTrue(
            errors_contain(
                contract.validate_envelope(env),
                "Setup and in-match runtime failures must not collapse",
            )
        )

    def test_runtime_failure_cannot_claim_setup_phase(self):
        env = copy.deepcopy(self.base)
        env["status"] = "runtime_failed"
        env["artifacts"]["replay"] = None
        env["participant_outcomes"] = []
        env["failure"] = {
            "failure_phase": "setup",
            "failure_kind": "bot_action_timeout",
            "failure_message": "mislabeled",
        }
        self.assertTrue(
            errors_contain(
                contract.validate_envelope(env),
                "status 'runtime_failed' requires phase in ['runtime']",
            )
        )

    def test_aborted_requires_control_plane_phase(self):
        env = copy.deepcopy(self.base)
        env["status"] = "aborted"
        env["artifacts"]["replay"] = None
        env["participant_outcomes"] = []
        env["failure"] = {
            "failure_phase": "runtime",
            "failure_kind": "indeterminate_state",
            "failure_message": "wrong phase",
        }
        self.assertTrue(
            errors_contain(
                contract.validate_envelope(env),
                "requires phase in ['control_plane']",
            )
        )

    def test_canceled_cannot_use_control_plane_phase(self):
        env = copy.deepcopy(self.base)
        env["status"] = "canceled"
        env["artifacts"]["replay"] = None
        env["participant_outcomes"] = []
        env["failure"] = {
            "failure_phase": "control_plane",
            "failure_kind": "external_cancellation",
            "failure_message": "cancel is not an abort",
        }
        self.assertTrue(
            errors_contain(
                contract.validate_envelope(env),
                "status 'canceled' requires phase",
            )
        )

    def test_infrastructure_error_requires_explicit_phase(self):
        env = copy.deepcopy(self.base)
        env["status"] = "runtime_failed"
        env["artifacts"]["replay"] = None
        env["participant_outcomes"] = []
        env["failure"] = {
            "failure_kind": "infrastructure_error",
            "failure_message": "no phase given",
        }
        self.assertTrue(
            errors_contain(
                contract.validate_envelope(env),
                "'infrastructure_error' is a failure kind and requires an explicit phase",
            )
        )

    def test_failure_seat_id_must_be_known(self):
        env = copy.deepcopy(self.base)
        env["status"] = "runtime_failed"
        env["artifacts"]["replay"] = None
        env["participant_outcomes"] = []
        env["failure"] = {
            "failure_phase": "runtime",
            "failure_kind": "bot_action_timeout",
            "failure_message": "bad seat",
            "seat_id": 42,
        }
        self.assertTrue(
            errors_contain(
                contract.validate_envelope(env),
                "failure.seat_id: references unknown seat 42",
            )
        )

    def test_job_ref_must_be_reference_only(self):
        env = copy.deepcopy(self.base)
        env["job_ref"]["seat_endpoints"] = {"0": "https://x/v0/decide"}
        self.assertTrue(
            errors_contain(
                contract.validate_envelope(env),
                "must reference the BOT-85 job payload by id/version only",
            )
        )

    def test_embedded_job_payload_key_rejected(self):
        env = copy.deepcopy(self.base)
        env["job_payload"] = {"anything": True}
        self.assertTrue(
            errors_contain(
                contract.validate_envelope(env),
                "found embedded key(s)",
            )
        )

    def test_raw_seed_leak_rejected(self):
        env = copy.deepcopy(self.base)
        env["seed_reveal"]["raw_seed"] = "deadbeef"
        self.assertTrue(
            errors_contain(
                contract.validate_envelope(env), "banned field 'raw_seed'"
            )
        )

    def test_hole_cards_leak_rejected(self):
        env = copy.deepcopy(self.base)
        env["artifacts"]["hole_cards"] = {"0": ["As", "Kd"]}
        self.assertTrue(
            errors_contain(
                contract.validate_envelope(env), "banned field 'hole_cards'"
            )
        )

    def test_private_state_leak_rejected(self):
        env = copy.deepcopy(self.base)
        env["private_state"] = {"deck": []}
        errors = contract.validate_envelope(env)
        self.assertTrue(errors_contain(errors, "banned field 'private_state'"))

    def test_credential_leak_rejected(self):
        env = copy.deepcopy(self.base)
        env["metrics"]["kubeconfig"] = "apiVersion: v1 ..."
        self.assertTrue(
            errors_contain(
                contract.validate_envelope(env), "banned field 'kubeconfig'"
            )
        )

    def test_final_match_hash_is_a_required_nullable_placeholder(self):
        env = copy.deepcopy(self.base)
        del env["final_match_hash"]
        self.assertTrue(
            errors_contain(
                contract.validate_envelope(env), "final_match_hash: key is required"
            )
        )
        env2 = self.mutate(final_match_hash="sha256:abc")
        self.assertEqual(contract.validate_envelope(env2), [])

    def test_metrics_summary_required(self):
        env = copy.deepcopy(self.base)
        del env["metrics"]["hands_played"]
        self.assertTrue(
            errors_contain(
                contract.validate_envelope(env), "metrics.hands_played"
            )
        )


class FixtureTreeCliTests(unittest.TestCase):
    def test_cli_over_whole_tree_succeeds(self):
        import contextlib
        import io

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = contract.main([])
        self.assertEqual(
            rc, 0, f"validator CLI must pass over the whole fixture tree:\n{buf.getvalue()}"
        )


if __name__ == "__main__":
    unittest.main()
