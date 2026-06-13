# bout-infra

Infrastructure and cross-component **contracts** for Bout's online match
runtime (the orchestrator that runs one match in an isolated Kubernetes match
namespace and returns a durable result).

## Contracts

### Match result envelope — `match_result.v0`

- Location: [`contracts/match-result/v0/`](contracts/match-result/v0/)
- Docs: [`contracts/match-result/v0/README.md`](contracts/match-result/v0/README.md)
- Fixtures: `contracts/match-result/v0/fixtures/` (valid) and
  `contracts/match-result/v0/fixtures/invalid/` (negative cases).

This is the contract the Infra orchestrator returns to backend/result
ingestion after attempting one online match: terminal status, structured
setup-vs-runtime failure taxonomy, participant outcomes, artifact/replay
references, runtime metrics, and seed-reveal status.

**Ownership split:** **BOT-99** owns this result-*output* contract. **BOT-85**
owns the match-*job* payload (orchestrator *input*). This envelope references
the BOT-85 payload by id/version (`job_ref`); it does not redefine those
fields. See `docs/DECISIONS.md` (2026-06-11) in the Bout root.

## Validation

Dependency-light, Python-standard-library only (no third-party packages):

```bash
python3 scripts/validate_match_result_contract.py
python3 -m unittest discover -s tests
```

- `scripts/validate_match_result_contract.py` walks the fixture tree, accepts
  every valid fixture, and rejects every fixture under `invalid/`. It exits
  non-zero if any valid fixture is rejected or any invalid fixture is accepted.
- `tests/test_match_result_contract.py` asserts each invalid fixture fails for
  its specific, named contract reason, and mutates a known-good envelope to
  prove every rule (status enum, setup/runtime phase distinction,
  `infrastructure_error` phase requirement, 2+ unique seats, outcome→seat
  references, required validated replay for completed, BOT-85 reference-only
  `job_ref`, and raw-seed/private-state/credential leakage rejection) is
  load-bearing.
