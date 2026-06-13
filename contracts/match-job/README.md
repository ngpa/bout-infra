# Match Job Payload Contract

The **match job payload** is the versioned, backend/matchmaker-emitted input
that the orchestrator consumes to run one match. The orchestrator (BOT-182)
translates it into engine-server match config (BOT-42); the engine itself never
creates infrastructure and receives only match config plus the per-seat
endpoint map.

This directory is the single source of truth for that contract.

```text
contracts/match-job/
  README.md            <- this file (ownership + compatibility policy)
  v1/
    schema.json        <- strict JSON Schema (Draft 2020-12)
    fixtures/
      ranked-match.json      <- valid: 2-seat ranked job
      challenge-match.json   <- valid: 3-seat challenge job
      test-match.json        <- valid: 4-seat test job (local-test seed)
      invalid/               <- payloads that MUST be rejected
```

## Ownership

Resolved by [BOT-180](https://linear.app/bot-competition-platform/issue/BOT-180)
(see `docs/DECISIONS.md`, 2026-06-11: *Match Job Payload and Result Envelope
Have Separate Ticket Owners*):

| Contract | Direction | Owner |
| --- | --- | --- |
| **Match job payload** (this directory) | backend/matchmaker → orchestrator/engine **input** | **BOT-85** |
| Match result envelope + terminal status / failure taxonomy | engine/orchestrator → platform **output** | **BOT-99** |

BOT-99 *consumes* this payload (it specifies how the Infra orchestrator
validates and loads it) but does **not** redefine these fields. Conversely,
**no result-envelope concept belongs in this payload.** The validator rejects
result-output keys (`status`, `failure_phase`, `failure_kind`, `winner`,
`standings`, `runtime_metrics`, `final_match_hash`, …) and BOT-99's terminal
status values (`completed`, `setup_failed`, `runtime_failed`, `canceled`,
`aborted`) anywhere in a job payload.

## What the payload covers

- **Identity / versioning** — `schema_version`, `job_id`, `match_id`,
  `queue_type` (`ranked` | `challenge` | `test`), `match_format`
  (`single_table_match` | `cash_table`).
- **Game & engine** — `game.game_id`, `game.game_version`,
  `game.ruleset_version`, and the `game.engine` artifact (`version`,
  `image_ref`, `image_digest`).
- **Schema versions** — `schema_versions.protocol_version` (pinned to the
  canonical `poker-protocol::v0` envelope), `state_schema_version`,
  `replay_schema_version`, `audit_schema_version`, so replay/result/audit
  artifacts stay attributable.
- **Table config** — `table_size`, `betting` (`no_limit`), `small_blind`,
  `big_blind`, `initial_stack`, `max_hands`, `violation_threshold`. Antes are a
  **reserved** value: only `null`/absent is accepted, mirroring the engine's
  BOT-56 rejection of ante-bearing config.
- **Participants** — one per occupied seat: `seat`, `player_id`, `creator_id`,
  `bot_id`, `bot_version_id`, `resource_tier`, and immutable `artifacts`
  (`source_ref`, `source_hash`, `artifact_hash`, `image_ref`, `image_digest`).
- **Endpoints** — one per occupied seat: the private per-seat bot action
  endpoint requirement. `transport` is `mtls_http_json`, `method` is `POST`,
  and `path` is `/v0/decide`, carrying the canonical `poker-protocol::v0`
  envelope. `network_scope` is `namespace_local`; `mtls` carries **secret
  references**, never raw key/cert material. Per-seat `timeout_ms` overrides the
  match-level `decision_policy.decision_timeout_ms`.
- **Seed** — `seed.commitment` (`sha256(seed)`, safe to publish) plus optional
  seed-contribution metadata. Raw seed material never appears in a public
  (ranked/challenge) job; the only sanctioned raw shape is `material.kind =
  local_test_only` (a 32-byte hex seed) for **test** jobs, or an opaque
  `secret_ref` resolved by the orchestrator. The contract does not recompute the
  commitment — that is BOT-47 seed-contribution territory.
- **Artifacts** — write-target destination refs for the produced log, replay,
  and result-manifest artifacts (and an optional audit destination).

The contract is **N-seat**, never heads-up-only: `participants` and `endpoints`
each require at least two entries, `table_size` is `2..10`, and the semantic
validator enforces exact seat coverage. The committed fixtures exercise 2-, 3-,
and 4-seat tables.

## Transport

The per-seat bot action lane is private **mTLS HTTP/JSON** carrying the
canonical `poker-protocol::v0` `ActionRequest` / `ActionResponse` envelope at
`POST /v0/decide`. The transport is always HTTP/JSON, never a binary RPC
framing (see `docs/DECISIONS.md`, 2026-06-09: *Action Transport Is mTLS
HTTP/JSON*). There is no `.proto`, no codegen, and no gRPC anywhere in this
contract. The HTTP framing of the action lane itself is specified by BOT-45 in
`bot-interface`.

## Validation

The contract is checked two ways, both run in CI and locally:

1. **JSON Schema** (`v1/schema.json`, Draft 2020-12, strict —
   `additionalProperties: false` everywhere) catches shape, required fields,
   enums, pinned consts (transport/method/path/protocol), and hash/digest
   patterns.
2. **Semantic validation** (`scripts/validate_match_job_contract.py`) catches
   what JSON Schema cannot express cleanly: exact participant seat coverage of
   the table, participant↔endpoint seat alignment, duplicate seats, coherent
   positive blind/stack ordering, private-seed handling, and the BOT-99
   result-concept exclusion.

```bash
python3 -m pip install -r requirements-dev.txt
python3 -m unittest discover -s tests
python3 scripts/validate_match_job_contract.py contracts/match-job/v1/fixtures/*.json
```

## Compatibility policy

The schema is versioned by directory (`v1/`, `v2/`, …) and by the
`schema_version` const inside it.

**Backwards-compatible** (no version bump required):

- Adding a new **optional** field with a default-safe absence.
- Documentation/`description` edits that do not change validation.

**Breaking** (requires a new schema version directory + `schema_version` bump +
**fixture diff review**):

- Adding or removing a **required** field.
- Removing any field.
- Changing the **semantic meaning** of an enum value, or removing/renaming one.
- Changing the interpretation of a hash/digest or version field.
- Tightening a constraint such that previously valid jobs now fail.

When the schema version changes, every fixture under `v1/fixtures/` is copied
forward and the diff is reviewed deliberately — the contract fixtures are the
record of what a real queued job looked like at each version, and a downstream
consumer (BOT-182 orchestrator, BOT-184 ingestion) reads them as the spec.

## Scope

This is a **contract-only** package: schema, fixtures, validator, tests, docs,
and CI. It deliberately does **not** implement the backend queue, the
Kubernetes orchestrator worker (BOT-182), engine-server changes (BOT-42),
bot-interface/SDK changes, result ingestion (BOT-184), or the BOT-99 result
envelope / failure taxonomy.
