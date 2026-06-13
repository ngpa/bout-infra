#!/usr/bin/env python3
"""Dry-run validator for the Bout match job payload contract (match-job/v1).

This validates one or more match job payload files against the versioned JSON
Schema *and* a set of semantic rules that JSON Schema cannot express cleanly
(exact seat coverage, participant/endpoint seat alignment, coherent
blind/stack ordering, private-seed handling, and the BOT-99 result-concept
exclusion).

It launches no infrastructure: it is the producer-side / dry-run check the
backend matchmaker (and CI) run before a job is ever queued.

Usage:
    validate_match_job_contract.py [--schema PATH] FILE [FILE ...]
    validate_match_job_contract.py --meta-only [--schema PATH]

Exit status is 0 only when the schema meta-validates and every payload passes;
otherwise it is non-zero and each failure is printed with the file and a
JSON-path-ish location.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import sys
from typing import Any, Dict, List, Optional, Tuple

try:
    import jsonschema
    from jsonschema.validators import validator_for
except ImportError:  # pragma: no cover - exercised only without the dep
    sys.stderr.write(
        "error: the 'jsonschema' package is required. "
        "Install it with: python3 -m pip install -r requirements-dev.txt\n"
    )
    raise

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)
DEFAULT_SCHEMA_PATH = os.path.join(
    REPO_ROOT, "contracts", "match-job", "v1", "schema.json"
)

# BOT-99 owns the result envelope and the terminal status / failure taxonomy.
# None of these may appear as a job-output concept in a BOT-85 job payload.
FORBIDDEN_RESULT_KEYS = frozenset(
    {
        "status",
        "terminal_status",
        "failure_phase",
        "failure_kind",
        "failure_message",
        "outcome",
        "participant_outcomes",
        "standings",
        "winner",
        "runtime_metrics",
        "final_match_hash",
        "replay_validation_status",
        "seed_reveal",
    }
)

# Terminal status string values from BOT-99's taxonomy. These must never appear
# as a value anywhere in a job payload.
FORBIDDEN_STATUS_VALUES = frozenset(
    {"completed", "setup_failed", "runtime_failed", "canceled", "cancelled", "aborted"}
)

# A bot action endpoint must be a private, namespace-local Kubernetes service
# DNS name reached via service discovery, never a public host or a raw pod IP
# (see docs/DECISIONS.md, 2026-06-09 runtime topology: DNS/service discovery,
# not direct pod IPs; no public ingress). Accepted host shapes are a bare
# service label (no dots) or a cluster-DNS service FQDN.
NAMESPACE_LOCAL_SUFFIXES = (".svc.cluster.local", ".svc")


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


def load_json(path: str) -> Any:
    """Load a JSON document, raising ValueError with the path on failure."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError as exc:
        raise ValueError("{}: file not found".format(path)) from exc
    except json.JSONDecodeError as exc:
        raise ValueError("{}: invalid JSON: {}".format(path, exc)) from exc


def load_schema(path: str = DEFAULT_SCHEMA_PATH) -> Dict[str, Any]:
    """Load the match job schema document."""
    schema = load_json(path)
    if not isinstance(schema, dict):
        raise ValueError("{}: schema must be a JSON object".format(path))
    return schema


# ---------------------------------------------------------------------------
# Meta-validation
# ---------------------------------------------------------------------------


def meta_validate(schema: Dict[str, Any]) -> None:
    """Confirm the schema is itself a valid JSON Schema for its declared draft.

    Raises jsonschema.exceptions.SchemaError if the schema is malformed.
    """
    cls = validator_for(schema)
    cls.check_schema(schema)


def schema_draft_uri(schema: Dict[str, Any]) -> Optional[str]:
    """Return the $schema dialect URI the schema declares, if any."""
    value = schema.get("$schema")
    return value if isinstance(value, str) else None


# ---------------------------------------------------------------------------
# Schema validation
# ---------------------------------------------------------------------------


def _format_path(parts: Any) -> str:
    out = "$"
    for part in parts:
        if isinstance(part, int):
            out += "[{}]".format(part)
        else:
            out += ".{}".format(part)
    return out


def schema_errors(payload: Any, schema: Dict[str, Any]) -> List[str]:
    """Return JSON-Schema validation errors for one payload, best-effort sorted."""
    cls = validator_for(schema)
    validator = cls(schema)
    errors = sorted(validator.iter_errors(payload), key=lambda e: list(e.absolute_path))
    out: List[str] = []
    for err in errors:
        out.append("{}: {}".format(_format_path(err.absolute_path), err.message))
    return out


# ---------------------------------------------------------------------------
# Semantic validation (what JSON Schema cannot express cleanly)
# ---------------------------------------------------------------------------


def _walk_strings_and_keys(node: Any, path: Tuple[Any, ...]) -> List[Tuple[Tuple[Any, ...], str, Any]]:
    """Yield (path, kind, value) for every object key ('key') and string leaf
    ('value') in a JSON document."""
    found: List[Tuple[Tuple[Any, ...], str, Any]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            found.append((path + (key,), "key", key))
            found.extend(_walk_strings_and_keys(value, path + (key,)))
    elif isinstance(node, list):
        for i, value in enumerate(node):
            found.extend(_walk_strings_and_keys(value, path + (i,)))
    elif isinstance(node, str):
        found.append((path, "value", node))
    return found


def _result_concept_errors(payload: Any) -> List[str]:
    errors: List[str] = []
    for path, kind, value in _walk_strings_and_keys(payload, ()):
        if kind == "key" and value in FORBIDDEN_RESULT_KEYS:
            errors.append(
                "{}: result-envelope concept '{}' is owned by BOT-99 and must not "
                "appear in a job payload".format(_format_path(path), value)
            )
        if kind == "value" and value.lower() in FORBIDDEN_STATUS_VALUES:
            errors.append(
                "{}: value '{}' is a BOT-99 terminal status and must not appear "
                "in a job payload".format(_format_path(path), value)
            )
    return errors


def _int_or_none(value: Any) -> Optional[int]:
    # bool is a subclass of int; reject it so True/False is not read as 1/0.
    if isinstance(value, bool):
        return None
    return value if isinstance(value, int) else None


def _seat_list(items: Any) -> Optional[List[int]]:
    if not isinstance(items, list):
        return None
    seats: List[int] = []
    for item in items:
        if not isinstance(item, dict):
            return None
        seat = _int_or_none(item.get("seat"))
        if seat is None:
            return None
        seats.append(seat)
    return seats


def _endpoint_host_errors(endpoints: Any) -> List[str]:
    errors: List[str] = []
    if not isinstance(endpoints, list):
        return errors
    for i, endpoint in enumerate(endpoints):
        if not isinstance(endpoint, dict):
            continue
        host = endpoint.get("host")
        if not isinstance(host, str) or not host:
            continue
        try:
            ipaddress.ip_address(host)
            errors.append(
                "$.endpoints[{}].host: '{}' is an IP literal; endpoints must use "
                "namespace-local service DNS, not pod IPs".format(i, host)
            )
            continue
        except ValueError:
            pass
        lowered = host.lower()
        is_bare_label = "." not in lowered
        is_cluster_dns = lowered.endswith(NAMESPACE_LOCAL_SUFFIXES)
        if not (is_bare_label or is_cluster_dns):
            errors.append(
                "$.endpoints[{}].host: '{}' is not a private namespace-local "
                "service host (expected a bare service name or a *.svc / "
                "*.svc.cluster.local FQDN); public endpoints are not a valid "
                "target".format(i, host)
            )
    return errors


def semantic_errors(payload: Any) -> List[str]:
    """Return semantic-contract violations for one payload.

    Defensive against a malformed payload: each check guards its own inputs so
    a shape the JSON Schema already rejected does not raise here.
    """
    errors: List[str] = []
    if not isinstance(payload, dict):
        return ["$: payload must be a JSON object"]

    errors.extend(_result_concept_errors(payload))

    table = payload.get("table")
    table = table if isinstance(table, dict) else {}
    table_size = _int_or_none(table.get("table_size"))

    participants = payload.get("participants")
    endpoints = payload.get("endpoints")
    participant_seats = _seat_list(participants)
    endpoint_seats = _seat_list(endpoints)

    # --- Participant seats exactly cover the configured table -----------------
    if participant_seats is not None:
        seat_set = set(participant_seats)
        if len(participant_seats) != len(seat_set):
            dupes = sorted(
                s for s in seat_set if participant_seats.count(s) > 1
            )
            errors.append(
                "$.participants: duplicate participant seats {}".format(dupes)
            )
        if table_size is not None:
            expected = set(range(table_size))
            missing = sorted(expected - seat_set)
            extra = sorted(seat_set - expected)
            if missing:
                errors.append(
                    "$.participants: missing participants for seats {} "
                    "(table_size={})".format(missing, table_size)
                )
            if extra:
                errors.append(
                    "$.participants: participant seats {} are outside "
                    "0..{} (table_size={})".format(extra, table_size - 1, table_size)
                )

    # --- Endpoint seats align exactly with participant seats ------------------
    if endpoint_seats is not None:
        endpoint_set = set(endpoint_seats)
        if len(endpoint_seats) != len(endpoint_set):
            dupes = sorted(s for s in endpoint_set if endpoint_seats.count(s) > 1)
            errors.append("$.endpoints: duplicate endpoint seats {}".format(dupes))
        if participant_seats is not None:
            seat_set = set(participant_seats)
            no_endpoint = sorted(seat_set - endpoint_set)
            no_participant = sorted(endpoint_set - seat_set)
            if no_endpoint:
                errors.append(
                    "$.endpoints: participant seats {} have no endpoint".format(
                        no_endpoint
                    )
                )
            if no_participant:
                errors.append(
                    "$.endpoints: endpoint seats {} have no participant".format(
                        no_participant
                    )
                )

    # --- Coherent positive blind / stack ordering -----------------------------
    sb = _int_or_none(table.get("small_blind"))
    bb = _int_or_none(table.get("big_blind"))
    initial_stack = _int_or_none(table.get("initial_stack"))
    if sb is not None and bb is not None and bb < sb:
        errors.append(
            "$.table: big_blind ({}) must be >= small_blind ({})".format(bb, sb)
        )
    if bb is not None and initial_stack is not None and initial_stack < bb:
        errors.append(
            "$.table: initial_stack ({}) must be >= big_blind ({}) so every "
            "seat can post".format(initial_stack, bb)
        )
    if isinstance(participants, list) and bb is not None:
        for i, participant in enumerate(participants):
            if not isinstance(participant, dict):
                continue
            override = _int_or_none(participant.get("starting_stack"))
            if override is not None and override < bb:
                errors.append(
                    "$.participants[{}].starting_stack ({}) must be >= big_blind "
                    "({})".format(i, override, bb)
                )

    # --- Endpoints must be private, namespace-local hosts --------------------
    errors.extend(_endpoint_host_errors(endpoints))

    # --- Private seed material handling --------------------------------------
    queue_type = payload.get("queue_type")
    seed = payload.get("seed")
    seed = seed if isinstance(seed, dict) else {}
    material = seed.get("material")
    if isinstance(material, dict) and material.get("kind") == "local_test_only":
        if queue_type != "test":
            errors.append(
                "$.seed.material: raw local_test_only seed material is only "
                "permitted for queue_type 'test', not '{}'".format(queue_type)
            )

    return errors


# ---------------------------------------------------------------------------
# Combined validation
# ---------------------------------------------------------------------------


def validate_payload(payload: Any, schema: Dict[str, Any]) -> List[str]:
    """Return every schema + semantic error for one in-memory payload."""
    return schema_errors(payload, schema) + semantic_errors(payload)


def validate_file(path: str, schema: Dict[str, Any]) -> List[str]:
    """Load and validate a single payload file. A load failure is one error."""
    try:
        payload = load_json(path)
    except ValueError as exc:
        return [str(exc)]
    return validate_payload(payload, schema)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate Bout match job payloads against the match-job/v1 contract."
    )
    parser.add_argument(
        "files", nargs="*", help="match job payload JSON files to validate"
    )
    parser.add_argument(
        "--schema",
        default=DEFAULT_SCHEMA_PATH,
        help="path to schema.json (default: contracts/match-job/v1/schema.json)",
    )
    parser.add_argument(
        "--meta-only",
        action="store_true",
        help="only meta-validate the schema; do not require payload files",
    )
    args = parser.parse_args(argv)

    try:
        schema = load_schema(args.schema)
        meta_validate(schema)
    except (ValueError, jsonschema.exceptions.SchemaError) as exc:
        sys.stderr.write("schema invalid ({}): {}\n".format(args.schema, exc))
        return 2
    sys.stdout.write("schema OK: {}\n".format(args.schema))

    if args.meta_only:
        return 0

    if not args.files:
        sys.stderr.write("error: no payload files given (use --meta-only to skip)\n")
        return 2

    failures = 0
    for path in args.files:
        errors = validate_file(path, schema)
        if errors:
            failures += 1
            sys.stderr.write("FAIL {}\n".format(path))
            for err in errors:
                sys.stderr.write("  - {}\n".format(err))
        else:
            sys.stdout.write("PASS {}\n".format(path))

    if failures:
        sys.stderr.write(
            "\n{} of {} payload(s) failed validation\n".format(failures, len(args.files))
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
