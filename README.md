# bout-infra

Infrastructure and cross-boundary **contracts** for the Bout platform.

## Contracts

### Match job payload (`contracts/match-job/`)

The versioned backend/matchmaker-emitted match job payload that the
orchestrator consumes to run one match (owner: **BOT-85**). See
[`contracts/match-job/README.md`](contracts/match-job/README.md) for the field
overview, ownership split with the BOT-99 result envelope, transport posture,
and the schema compatibility policy.

- Schema: [`contracts/match-job/v1/schema.json`](contracts/match-job/v1/schema.json)
  (JSON Schema Draft 2020-12, strict).
- Fixtures: `contracts/match-job/v1/fixtures/` (valid ranked/challenge/test jobs
  plus an `invalid/` set the validator must reject).
- Validator: [`scripts/validate_match_job_contract.py`](scripts/validate_match_job_contract.py).
- Tests: [`tests/test_match_job_contract.py`](tests/test_match_job_contract.py).

## Developing

A schema validator dependency (`jsonschema`) is needed; everything else is the
Python standard library.

```bash
# from the repo root
python3 -m pip install -r requirements-dev.txt

# run the load-bearing contract tests
python3 -m unittest discover -s tests

# dry-run validate one or more job payloads (exits non-zero on any failure)
python3 scripts/validate_match_job_contract.py contracts/match-job/v1/fixtures/*.json

# meta-validate the schema only
python3 scripts/validate_match_job_contract.py --meta-only
```

CI (`.github/workflows/ci.yml`) runs the same `unittest` suite and validator
invocation on every push and pull request.
