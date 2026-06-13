# Match Result Envelope — `match_result.v0`

The **match result envelope** is the contract the Infra orchestrator returns to
the platform/result-ingestion path after attempting to run one online match.
The platform should be able to ingest this envelope **without scraping logs**:
whether the match completed, whether a failure happened before or during the
match, which seat was affected, which artifacts were produced, and which public
outcomes/metrics can be recorded are all explicit fields.

- **Owner:** BOT-99 owns this result-*output* contract.
- **Input contract:** BOT-85 owns the match-*job* payload (orchestrator input).
  This envelope **references** the BOT-85 payload by id/version (`job_ref`); it
  does **not** embed or redefine its fields. See
  `docs/DECISIONS.md` (2026-06-11) in the Bout root.
- **Transport context:** the engine⇄bot action transport is mTLS HTTP/JSON
  carrying the canonical `poker-protocol::v0` envelope. There is no
  gRPC/protobuf here. This contract is plain versioned JSON.

## Non-goals (v0)

- No result-ingestion API, database schema, or replay read API (BOT-184).
- No Kubernetes orchestrator worker that produces these envelopes (BOT-182).
- No object-storage integration: artifact references are URI-style strings, not
  resolved blobs.
- No BOT-85 job-payload field definitions.
- No replay hash-chain: `final_match_hash` is a documented nullable placeholder.

## Envelope shape

Top-level keys (all required unless noted):

| Field | Type | Notes |
| --- | --- | --- |
| `schema_version` | string | Exactly `"match_result.v0"`. |
| `match_id` | string | Stable match identifier. |
| `job_ref` | object | Reference to the BOT-85 job payload — see below. |
| `status` | string | Terminal status enum — see below. |
| `participants` | array | 2+ unique seats; public attribution only. |
| `participant_outcomes` | array | Public per-seat outcomes. For `completed`, must cover every participant seat exactly once with `rank`/`net_chips`/`outcome`; for other statuses, any present outcome must reference a known seat. |
| `artifacts` | object | `replay` (object\|null), optional `logs[]`, optional `result_manifest`. |
| `seed_reveal` | object | `status` enum + optional public `seed_commitment`. No raw seed. |
| `metrics` | object | Runtime metrics summary (`hands_played`, `decisions_requested`, `wall_clock_ms`, …). |
| `final_match_hash` | string\|null | Nullable placeholder until the replay hash-chain work lands. |
| `engine_versions` | object | `engine_version`, `protocol_version`, `result_schema_version`, … |
| `failure` | object\|null | `null` for `completed`; structured metadata for every other status. |

### `job_ref` — reference, not embedding

```json
{ "job_id": "job-ranked-…", "job_schema_version": 1, "job_payload_digest": "sha256:…" }
```

- `job_id` and `job_schema_version` are required. `job_payload_digest` is
  optional (content hash for traceability).
- `job_id` and `job_schema_version` mirror the BOT-85 match job payload's own
  `job_id` (string) and integer `schema_version` const. BOT-85 ships
  `contracts/match-job/v1/` with `schema_version: 1`, so a current result
  envelope carries `job_schema_version: 1`; the field tracks whatever version
  of the job payload actually ran (BOT-85 owns the bump policy).
- The object is **closed to these three keys**. Any extra field (e.g.
  `seat_endpoints`, `ruleset_config`, `action_timeout_ms`) is rejected — that
  would mean BOT-99 had started re-owning the BOT-85 payload. Top-level
  embedding keys (`job_payload`, `match_job`, …) are likewise rejected.

## Terminal statuses

| Status | Meaning | `failure` | Allowed `failure_phase` |
| --- | --- | --- | --- |
| `completed` | Match ran to a terminal result. | `null` (must be absent of metadata) | n/a |
| `setup_failed` | Pre-match readiness/config/resource failure. | required | `setup` |
| `runtime_failed` | In-match bot/engine/game runtime failure. | required | `runtime` |
| `canceled` | Intentional external cancellation before terminal output. | required | `setup` or `runtime` |
| `aborted` | Control-plane abort after unsafe/indeterminate state. | required | `control_plane` |

`infrastructure_error` is **not** a status. It is a `failure_kind` under an
explicit `failure_phase` (e.g. a `setup`-phase image-registry auth failure or a
`runtime`-phase node eviction). This keeps the pre-match vs in-match distinction
intact instead of collapsing every infra problem into one vague bucket.

## Failure taxonomy

Structured `failure` metadata (for every non-`completed` status):

| Field | Type | Notes |
| --- | --- | --- |
| `failure_phase` | string | `setup` \| `runtime` \| `control_plane`. Constrained by `status` (table above). |
| `failure_kind` | string | Machine label, e.g. `bot_image_pull_failed`, `bot_action_timeout`, `infrastructure_error`, `external_cancellation`, `indeterminate_state`. |
| `failure_message` | string | Human-safe summary. No secrets or private game state. |
| `retryable` | bool | Optional orchestration hint. |
| `seat_id` | int | Optional; when seat-specific, must reference a known participant seat. |
| `details` | object | Optional safe diagnostics. Still subject to the leakage scan. |

Phase examples:

- **setup**: job payload rejected by Infra validation; game/engine config
  rejected before pod construction; bot image pull failure; engine/bot pod
  unready; mTLS/endpoint material missing; `infrastructure_error` during setup.
- **runtime**: bot action timeout under the severe-violation policy; bot
  crash/disconnect after match start; malformed protocol response; illegal
  action exceeding the violation policy; engine runtime failure;
  `infrastructure_error` during an active match.
- **control_plane**: orchestrator/control-plane abort after the match state
  became unsafe or indeterminate (e.g. engine unreachable mid-hand and state
  could not be reconciled).

## Artifact references

Artifacts are URI-style strings, not resolved blobs — concrete enough to
validate shape, no object storage required yet:

```text
artifact://matches/<match_id>/replay.jsonl
```

- `artifacts.replay` is `null` when no replay exists (e.g. most `setup_failed`
  / `canceled` results) and an object otherwise. A replay object carries `uri`,
  `kind`, and a `validation` object (`status` ∈
  `validated|failed|pending|skipped`, plus `replay_schema_version`).
- A `completed` result **must** reference a replay **and** that replay's
  `validation.status` must be `validated`.
- A **setup-phase failure must not carry an in-match replay** — no match
  runtime ran, so `artifacts.replay` must be `null` (enforced for any
  non-completed status whose `failure_phase` is `setup`).
- A **non-completed result must not report a `validated` replay**: a validated
  replay implies the match completed. `runtime`/`control_plane`-phase results
  may reference a partial replay, but its `validation.status` must be
  `failed`/`pending`/`skipped`. Non-completed results report available/partial
  artifacts honestly and never fabricate a validated replay.
- `logs[]` and `result_manifest` are optional references with the same
  `{uri, kind}` shape, and are validated when present (a malformed log entry or
  result-manifest reference is rejected).

## Metrics summary

`metrics` carries a public runtime summary. v0 requires at least
`hands_played`, `decisions_requested`, and `wall_clock_ms` (integers).
Additional counters (`decisions_timed_out`, `engine_compute_ms`, …) are allowed
and forward-compatible.

## Privacy / security exclusions

The validator rejects, at **any depth**, raw private game state and
credential-like material by field name. This includes (non-exhaustive):
`raw_seed`, `seed`, `seed_bytes`, `deck`, `deck_order`, `hole_cards`,
`private_state`, `rng_state`; and `kubeconfig`, `docker_credentials`,
`registry_password`, `password`, `secret`, `token`, `api_key`, `private_key`,
`database_url`, `connection_string`, `credentials`.

Public commitments are intentionally allowed: `seed_commitment` (a SHA-256
hash) and the `seed_reveal.status` object carry no secret bytes. Seed reveal is
expressed as a status (`revealed|withheld|unavailable`) plus an optional public
commitment — never the raw seed.

## Forward compatibility

- `match_result.v1` would be a sibling directory; this v0 contract is frozen
  once consumed by BOT-182/BOT-184.
- Evolution within v0 is **additive**: new optional fields are fine and the
  validator does not reject unknown top-level keys (except embedding/leakage
  keys). Renaming or repurposing a field, or changing the status/phase rules,
  is a version bump.
- `final_match_hash` stays nullable until the replay hash-chain lands; that work
  will populate it without a breaking change.

## Validate locally

From the repo root:

```bash
python3 scripts/validate_match_result_contract.py     # walk the fixture tree
python3 -m unittest discover -s tests                 # contract rule tests
```
