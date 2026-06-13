#!/usr/bin/env python3
"""Validator for the v0 match result envelope contract (BOT-99).

This is a dependency-light, Python-standard-library validator for the
``match_result.v0`` envelope that the Infra orchestrator returns to
backend/result ingestion. BOT-99 owns this *result output* contract; the
*match job input* contract is owned by BOT-85 and is only referenced here by
id/version (see ``job_ref``), never embedded or redefined.

Run it directly to validate every fixture under
``contracts/match-result/v0/fixtures``::

    python3 scripts/validate_match_result_contract.py

It exits non-zero if any valid fixture is rejected or any invalid fixture is
accepted. The test suite in ``tests/test_match_result_contract.py`` imports
``validate_envelope`` and asserts precise rejection reasons per fixture.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, List

# ---------------------------------------------------------------------------
# Contract constants
# ---------------------------------------------------------------------------

SCHEMA_VERSION = "match_result.v0"

# Terminal statuses (exact enum). `infrastructure_error` is deliberately NOT a
# status: it is only ever a `failure_kind` under an explicit `failure_phase`.
TERMINAL_STATUSES = (
    "completed",
    "setup_failed",
    "runtime_failed",
    "canceled",
    "aborted",
)

# Phases a failure can be attributed to. `setup` and `runtime` are the load
# bearing distinction (pre-match vs in-match). `control_plane` is reserved for
# orchestrator/control-plane aborts after an unsafe/indeterminate state.
FAILURE_PHASES = ("setup", "runtime", "control_plane")

# Status -> the set of phases that status is allowed to carry. This is what
# keeps setup and runtime failures from collapsing into one bucket, and what
# keeps `canceled` distinct from `aborted`.
STATUS_PHASE_RULES: Dict[str, frozenset] = {
    "setup_failed": frozenset({"setup"}),
    "runtime_failed": frozenset({"runtime"}),
    # An external cancellation can land before or during the match, but it is
    # never a control-plane abort.
    "canceled": frozenset({"setup", "runtime"}),
    # An abort is a control-plane action after unsafe/indeterminate state.
    "aborted": frozenset({"control_plane"}),
}

# Statuses that MUST carry structured failure metadata.
FAILURE_STATUSES = frozenset(STATUS_PHASE_RULES.keys())

REPLAY_VALIDATION_STATUSES = ("validated", "failed", "pending", "skipped")
SEED_REVEAL_STATUSES = ("revealed", "withheld", "unavailable")

# `job_ref` must reference the BOT-85 match job payload by id/version only. The
# object is closed to this allowlist precisely so BOT-99 cannot quietly grow a
# second copy of the BOT-85 payload schema. `job_id` and `job_schema_version`
# mirror the BOT-85 `match-job` payload's own `job_id` (string) and
# `schema_version` (integer const, currently 1 for `contracts/match-job/v1`).
JOB_REF_REQUIRED_KEYS = ("job_id", "job_schema_version")
JOB_REF_ALLOWED_KEYS = frozenset(
    {"job_id", "job_schema_version", "job_payload_digest"}
)

# Top-level keys that would mean the BOT-85 job payload was embedded rather than
# referenced. Reject them outright.
EMBEDDED_JOB_KEYS = frozenset(
    {"job_payload", "match_job", "match_job_payload", "job"}
)

# Field names that must never appear anywhere in a result envelope, at any
# depth. Two families:
#   * raw private game state (seed bytes, deck order, hole cards, RNG state);
#   * credential-like material (kube/docker/registry/db secrets, tokens, keys).
# Public commitments are fine and intentionally NOT banned: `seed_commitment`
# and `seed_reveal` (a status object) carry no secret bytes.
BANNED_KEYS = frozenset(
    {
        # --- raw private game state ---
        "seed",
        "raw_seed",
        "seed_bytes",
        "seed_material",
        "deck",
        "deck_order",
        "hole_cards",
        "hole",
        "private_state",
        "private_cards",
        "private_to_seat",
        "rng_state",
        "mucked_hole_cards",
        # --- credential-like material ---
        "kubeconfig",
        "kube_config",
        "kubernetes_credentials",
        "dockerconfigjson",
        "docker_credentials",
        "registry_credentials",
        "registry_password",
        "password",
        "secret",
        "secrets",
        "token",
        "bearer_token",
        "api_key",
        "apikey",
        "access_key",
        "secret_key",
        "private_key",
        "tls_key",
        "client_key",
        "database_url",
        "db_handle",
        "connection_string",
        "credential",
        "credentials",
    }
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _is_int(value: Any) -> bool:
    # bool is a subclass of int; seat ids / chip counts must be real ints.
    return isinstance(value, int) and not isinstance(value, bool)


def _scan_banned_keys(node: Any, path: str, errors: List[str]) -> None:
    """Recursively reject banned key names anywhere in the envelope."""
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(key, str) and key.lower() in BANNED_KEYS:
                errors.append(
                    f"leakage: banned field '{key}' present at {path}/{key}; "
                    "raw seed/private-state/credential material must never "
                    "appear in a result envelope"
                )
            _scan_banned_keys(value, f"{path}/{key}", errors)
    elif isinstance(node, list):
        for i, item in enumerate(node):
            _scan_banned_keys(item, f"{path}[{i}]", errors)


def _failure_phase(env: Dict[str, Any]) -> Any:
    """Return the declared failure_phase, or None if there is no failure."""
    failure = env.get("failure")
    if isinstance(failure, dict):
        return failure.get("failure_phase")
    return None


def _validate_artifact_ref(ref: Any, path: str, errors: List[str]) -> None:
    """Validate the shared {uri, kind} artifact-reference shape."""
    if not isinstance(ref, dict):
        errors.append(f"{path}: artifact reference must be an object with uri/kind")
        return
    uri = ref.get("uri")
    if not isinstance(uri, str) or "://" not in uri:
        errors.append(
            f"{path}.uri: required URI-style reference is missing or malformed "
            "(e.g. 'artifact://matches/<match_id>/replay.jsonl')"
        )
    if not isinstance(ref.get("kind"), str) or not ref.get("kind"):
        errors.append(f"{path}.kind: required non-empty string is missing")


# ---------------------------------------------------------------------------
# Sub-validators
# ---------------------------------------------------------------------------


def _validate_job_ref(env: Dict[str, Any], errors: List[str]) -> None:
    job_ref = env.get("job_ref")
    if not isinstance(job_ref, dict):
        errors.append("job_ref: required object referencing the BOT-85 job payload is missing")
        return
    if not isinstance(job_ref.get("job_id"), str) or not job_ref.get("job_id"):
        errors.append("job_ref.job_id: required non-empty string is missing")
    # `job_schema_version` mirrors BOT-85's integer `schema_version` const, so
    # the result envelope pins exactly which version of the job payload it ran.
    version = job_ref.get("job_schema_version")
    if not _is_int(version) or version < 1:
        errors.append(
            "job_ref.job_schema_version: required positive integer mirroring the "
            f"BOT-85 match-job payload schema_version (e.g. 1), got {version!r}"
        )
    extra = set(job_ref.keys()) - JOB_REF_ALLOWED_KEYS
    if extra:
        errors.append(
            "job_ref: must reference the BOT-85 job payload by id/version only, "
            f"not embed it; unexpected field(s) {sorted(extra)}. BOT-85 owns the "
            "job payload schema; BOT-99 references it."
        )


def _validate_participants(env: Dict[str, Any], errors: List[str]) -> List[int]:
    participants = env.get("participants")
    seats: List[int] = []
    if not isinstance(participants, list):
        errors.append("participants: required array is missing")
        return seats
    if len(participants) < 2:
        errors.append(
            "participants: a match result must have 2+ seats; the contract is "
            "not heads-up-only and rejects single-seat results"
        )
    seen = set()
    for i, p in enumerate(participants):
        if not isinstance(p, dict):
            errors.append(f"participants[{i}]: must be an object")
            continue
        seat_id = p.get("seat_id")
        if not _is_int(seat_id):
            errors.append(f"participants[{i}].seat_id: required integer is missing")
            continue
        if seat_id in seen:
            errors.append(
                f"participants[{i}].seat_id: duplicate seat_id {seat_id}; seats "
                "must be unique"
            )
        seen.add(seat_id)
        seats.append(seat_id)
        for key in ("bot_id", "bot_version"):
            if not isinstance(p.get(key), str) or not p.get(key):
                errors.append(
                    f"participants[{i}].{key}: required non-empty string is missing"
                )
    if len(seen) < 2:
        errors.append(
            "participants: a match result must have 2+ unique seats (found "
            f"{len(seen)})"
        )
    return seats


def _validate_outcomes(
    env: Dict[str, Any], seats: List[int], status: str, errors: List[str]
) -> None:
    outcomes = env.get("participant_outcomes")
    if not isinstance(outcomes, list):
        errors.append("participant_outcomes: required array is missing")
        return
    known = set(seats)
    outcome_seats: List[int] = []
    for i, o in enumerate(outcomes):
        if not isinstance(o, dict):
            errors.append(f"participant_outcomes[{i}]: must be an object")
            continue
        seat_id = o.get("seat_id")
        if not _is_int(seat_id):
            errors.append(
                f"participant_outcomes[{i}].seat_id: required integer is missing"
            )
        else:
            outcome_seats.append(seat_id)
            if seat_id not in known:
                errors.append(
                    f"participant_outcomes[{i}].seat_id: references unknown seat "
                    f"{seat_id}; not present in participants {sorted(known)}"
                )
        # Basic outcome shape, enforced for every status that reports outcomes.
        if "net_chips" in o and not _is_int(o.get("net_chips")):
            errors.append(
                f"participant_outcomes[{i}].net_chips: must be an integer when present"
            )
        if "outcome" in o and (
            not isinstance(o.get("outcome"), str) or not o.get("outcome")
        ):
            errors.append(
                f"participant_outcomes[{i}].outcome: must be a non-empty string when present"
            )
        if "rank" in o and o.get("rank") is not None and not _is_int(o.get("rank")):
            errors.append(
                f"participant_outcomes[{i}].rank: must be an integer or null"
            )

    if status == "completed":
        if not outcomes:
            errors.append(
                "participant_outcomes: a completed result must report outcomes for "
                "its participants"
            )
            return
        # A completed result must cover each participant seat exactly once and
        # carry the actual public outcome fields. This is the ingestion contract
        # for per-seat results, so it must be unambiguous.
        counts: Dict[int, int] = {}
        for s in outcome_seats:
            counts[s] = counts.get(s, 0) + 1
        dups = sorted(s for s, c in counts.items() if c > 1)
        if dups:
            errors.append(
                f"participant_outcomes: completed result has duplicate outcome "
                f"seat_id(s) {dups}; each participant must appear exactly once"
            )
        missing = sorted(known - set(outcome_seats))
        if missing:
            errors.append(
                f"participant_outcomes: completed result is missing outcomes for "
                f"seat(s) {missing}; outcomes must cover every participant seat"
            )
        for i, o in enumerate(outcomes):
            if not isinstance(o, dict):
                continue
            if not _is_int(o.get("rank")):
                errors.append(
                    f"participant_outcomes[{i}].rank: a completed result requires "
                    "an integer standing/rank"
                )
            if not _is_int(o.get("net_chips")):
                errors.append(
                    f"participant_outcomes[{i}].net_chips: a completed result "
                    "requires an integer chip result"
                )
            if not isinstance(o.get("outcome"), str) or not o.get("outcome"):
                errors.append(
                    f"participant_outcomes[{i}].outcome: a completed result "
                    "requires a non-empty outcome string"
                )


def _validate_replay(
    env: Dict[str, Any], status: str, errors: List[str]
) -> None:
    artifacts = env.get("artifacts")
    if not isinstance(artifacts, dict):
        errors.append("artifacts: required object is missing")
        return
    if "replay" not in artifacts:
        errors.append("artifacts.replay: key is required (use null when no replay exists)")
        replay = None
    else:
        replay = artifacts.get("replay")

    phase = _failure_phase(env)

    if status == "completed" and replay is None:
        errors.append(
            "artifacts.replay: a completed result must reference a replay "
            "artifact; replay is null/absent"
        )

    # A setup-phase failure happens before the match runtime ran, so there is no
    # in-match replay to reference. Reject one rather than fabricating it.
    if status != "completed" and phase == "setup" and replay is not None:
        errors.append(
            "artifacts.replay: a setup-phase failure must not carry an in-match "
            "replay; no match runtime ran"
        )

    # Validate the optional logs[] / result_manifest references when present.
    logs = artifacts.get("logs")
    if logs is not None:
        if not isinstance(logs, list):
            errors.append("artifacts.logs: must be an array of artifact references")
        else:
            for i, ref in enumerate(logs):
                _validate_artifact_ref(ref, f"artifacts.logs[{i}]", errors)
    manifest = artifacts.get("result_manifest")
    if manifest is not None:
        _validate_artifact_ref(manifest, "artifacts.result_manifest", errors)

    if replay is None:
        return

    if not isinstance(replay, dict):
        errors.append("artifacts.replay: must be an object or null")
        return
    _validate_artifact_ref(replay, "artifacts.replay", errors)

    validation = replay.get("validation")
    if not isinstance(validation, dict):
        errors.append(
            "artifacts.replay.validation: required object is missing; a replay "
            "reference must carry its validation status"
        )
        return
    vstatus = validation.get("status")
    if vstatus not in REPLAY_VALIDATION_STATUSES:
        errors.append(
            "artifacts.replay.validation.status: must be one of "
            f"{REPLAY_VALIDATION_STATUSES}, got {vstatus!r}"
        )
    if not _is_int(validation.get("replay_schema_version")):
        errors.append(
            "artifacts.replay.validation.replay_schema_version: required "
            "integer is missing"
        )
    if status == "completed" and vstatus != "validated":
        errors.append(
            "artifacts.replay.validation.status: a completed result requires a "
            f"'validated' replay, got {vstatus!r}"
        )
    # Only a completed match yields a validated replay. A non-completed status
    # reporting a 'validated' replay would be fabricating a completed match.
    if status != "completed" and vstatus == "validated":
        errors.append(
            "artifacts.replay.validation.status: a non-completed result must not "
            f"report a 'validated' replay (status '{status}'); a validated replay "
            "implies the match completed"
        )


def _validate_seed_reveal(env: Dict[str, Any], errors: List[str]) -> None:
    seed_reveal = env.get("seed_reveal")
    if not isinstance(seed_reveal, dict):
        errors.append("seed_reveal: required object is missing")
        return
    if seed_reveal.get("status") not in SEED_REVEAL_STATUSES:
        errors.append(
            "seed_reveal.status: must be one of "
            f"{SEED_REVEAL_STATUSES}, got {seed_reveal.get('status')!r}"
        )
    # `seed_commitment` (a public hash) is allowed; raw seed bytes are caught by
    # the banned-key scan.


def _validate_metrics(env: Dict[str, Any], errors: List[str]) -> None:
    metrics = env.get("metrics")
    if not isinstance(metrics, dict):
        errors.append("metrics: required runtime metrics summary object is missing")
        return
    for key in ("hands_played", "decisions_requested", "wall_clock_ms"):
        if not _is_int(metrics.get(key)):
            errors.append(f"metrics.{key}: required integer is missing")


def _validate_failure(
    env: Dict[str, Any], status: str, seats: List[int], errors: List[str]
) -> None:
    if "failure" not in env:
        errors.append("failure: key is required (use null for completed results)")
        return
    failure = env.get("failure")

    if status == "completed":
        if failure is not None:
            errors.append(
                "failure: a completed result must not carry failure metadata; "
                "found a non-null failure object"
            )
        return

    # Non-completed statuses require structured failure metadata.
    if failure is None:
        errors.append(
            f"failure: status '{status}' requires structured failure metadata "
            "(failure_phase, failure_kind, failure_message)"
        )
        return
    if not isinstance(failure, dict):
        errors.append("failure: must be an object for non-completed results")
        return

    for key in ("failure_phase", "failure_kind", "failure_message"):
        if key not in failure or failure.get(key) in (None, ""):
            errors.append(f"failure.{key}: required field is missing or empty")

    phase = failure.get("failure_phase")
    kind = failure.get("failure_kind")

    # infrastructure_error is only valid as a kind under an explicit phase.
    if kind == "infrastructure_error" and phase not in FAILURE_PHASES:
        errors.append(
            "failure.failure_phase: 'infrastructure_error' is a failure kind and "
            "requires an explicit phase (setup/runtime/control_plane), not a "
            "phaseless catch-all"
        )

    if phase is not None and phase not in FAILURE_PHASES:
        errors.append(
            f"failure.failure_phase: must be one of {FAILURE_PHASES}, got {phase!r}"
        )
    elif phase in FAILURE_PHASES:
        allowed = STATUS_PHASE_RULES[status]
        if phase not in allowed:
            errors.append(
                f"failure.failure_phase: status '{status}' requires phase in "
                f"{sorted(allowed)}, got '{phase}'. Setup and in-match runtime "
                "failures must not collapse, and canceled must not masquerade as "
                "an aborted control-plane action."
            )

    if "retryable" in failure and not isinstance(failure.get("retryable"), bool):
        errors.append("failure.retryable: must be a boolean when present")

    seat_id = failure.get("seat_id")
    if seat_id is not None:
        if not _is_int(seat_id):
            errors.append("failure.seat_id: must be an integer when present")
        elif seat_id not in set(seats):
            errors.append(
                f"failure.seat_id: references unknown seat {seat_id}; not present "
                f"in participants {sorted(set(seats))}"
            )


# ---------------------------------------------------------------------------
# Top-level validator
# ---------------------------------------------------------------------------


def validate_envelope(env: Any) -> List[str]:
    """Return a list of human-readable contract violations.

    An empty list means the envelope satisfies the ``match_result.v0`` contract.
    """
    errors: List[str] = []

    if not isinstance(env, dict):
        return ["envelope: must be a JSON object"]

    if env.get("schema_version") != SCHEMA_VERSION:
        errors.append(
            f"schema_version: must be '{SCHEMA_VERSION}', got "
            f"{env.get('schema_version')!r}"
        )

    if not isinstance(env.get("match_id"), str) or not env.get("match_id"):
        errors.append("match_id: required non-empty string is missing")

    status = env.get("status")
    if status not in TERMINAL_STATUSES:
        errors.append(
            f"status: must be one of {TERMINAL_STATUSES}, got {status!r}. Note "
            "'infrastructure_error' is never a status."
        )

    # BOT-85 payload must be referenced, never embedded.
    embedded = set(env.keys()) & EMBEDDED_JOB_KEYS
    if embedded:
        errors.append(
            "envelope: must reference the BOT-85 job payload via job_ref, not "
            f"embed it; found embedded key(s) {sorted(embedded)}"
        )

    _validate_job_ref(env, errors)
    seats = _validate_participants(env, errors)
    if status in TERMINAL_STATUSES:
        _validate_outcomes(env, seats, status, errors)
        _validate_replay(env, status, errors)
        _validate_failure(env, status, seats, errors)
    _validate_seed_reveal(env, errors)
    _validate_metrics(env, errors)

    if "final_match_hash" not in env:
        errors.append(
            "final_match_hash: key is required (nullable placeholder until the "
            "replay hash-chain work lands)"
        )
    elif env.get("final_match_hash") is not None and not isinstance(
        env.get("final_match_hash"), str
    ):
        errors.append("final_match_hash: must be a string or null")

    engine_versions = env.get("engine_versions")
    if not isinstance(engine_versions, dict):
        errors.append("engine_versions: required object is missing")
    else:
        for key in ("engine_version", "protocol_version", "result_schema_version"):
            if not isinstance(engine_versions.get(key), str) or not engine_versions.get(key):
                errors.append(f"engine_versions.{key}: required non-empty string is missing")

    # Leakage scan runs over the whole envelope regardless of other errors.
    _scan_banned_keys(env, "", errors)

    return errors


# ---------------------------------------------------------------------------
# CLI: walk the fixture tree
# ---------------------------------------------------------------------------

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURE_ROOT = os.path.join(
    REPO_ROOT, "contracts", "match-result", "v0", "fixtures"
)


def _load(path: str) -> Any:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def _iter_fixtures(root: str):
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in sorted(filenames):
            if name.endswith(".json"):
                yield os.path.join(dirpath, name)


def main(argv: List[str]) -> int:
    if not os.path.isdir(FIXTURE_ROOT):
        print(f"fixture directory not found: {FIXTURE_ROOT}", file=sys.stderr)
        return 2

    failures = 0
    checked = 0
    for path in _iter_fixtures(FIXTURE_ROOT):
        rel = os.path.relpath(path, REPO_ROOT)
        is_invalid = f"{os.sep}invalid{os.sep}" in path
        try:
            env = _load(path)
        except json.JSONDecodeError as exc:
            print(f"FAIL  {rel}: not valid JSON ({exc})")
            failures += 1
            checked += 1
            continue
        errors = validate_envelope(env)
        checked += 1
        if is_invalid:
            if errors:
                print(f"ok    {rel}: rejected as expected ({errors[0]})")
            else:
                print(f"FAIL  {rel}: invalid fixture was ACCEPTED")
                failures += 1
        else:
            if errors:
                print(f"FAIL  {rel}: valid fixture was REJECTED")
                for err in errors:
                    print(f"        - {err}")
                failures += 1
            else:
                print(f"ok    {rel}: accepted")

    print()
    print(f"checked {checked} fixtures, {failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
