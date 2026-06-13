# bout-infra

Infrastructure and cross-boundary **contracts** for the Bout platform — the
versioned data contracts that connect the backend/matchmaker, the orchestrator
that runs one match in an isolated Kubernetes match namespace, and result
ingestion.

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

### Match result envelope (`contracts/match-result/`)

The versioned envelope the Infra orchestrator returns to backend/result
ingestion after attempting one online match (owner: **BOT-99**): terminal
status, structured setup-vs-runtime failure taxonomy, participant outcomes,
artifact/replay references, runtime metrics, and seed-reveal status. The
platform can ingest it without scraping logs. See
[`contracts/match-result/v0/README.md`](contracts/match-result/v0/README.md).

- Docs/fields: [`contracts/match-result/v0/README.md`](contracts/match-result/v0/README.md).
- Fixtures: `contracts/match-result/v0/fixtures/` (one valid fixture per
  terminal status, plus an `invalid/` set the validator must reject).
- Validator: [`scripts/validate_match_result_contract.py`](scripts/validate_match_result_contract.py).
- Tests: [`tests/test_match_result_contract.py`](tests/test_match_result_contract.py).

**Ownership split (BOT-180, see `docs/DECISIONS.md` 2026-06-11):** BOT-85 owns
the match-*job* payload (orchestrator **input**); BOT-99 owns the match-*result*
envelope (orchestrator **output**). The result envelope references the job
payload by id/version (`job_ref` → BOT-85 `job_id` + `schema_version`); it does
not redefine those fields, and no result-output concept belongs in the job
payload.

## Developing

The match-job contract uses a JSON Schema validator dependency (`jsonschema`);
the match-result contract is Python standard library only. Both contracts' test
suites are discovered together under `tests/`.

```bash
# from the repo root
python3 -m pip install -r requirements-dev.txt

# run every contract's load-bearing tests (match-job + match-result)
python3 -m unittest discover -s tests

# match job payload: validate fixtures / meta-validate the schema
python3 scripts/validate_match_job_contract.py contracts/match-job/v1/fixtures/*.json
python3 scripts/validate_match_job_contract.py --meta-only

# match result envelope: walk its whole fixture tree (valid pass, invalid reject)
python3 scripts/validate_match_result_contract.py
```

CI (`.github/workflows/ci.yml`) runs the `unittest` suite and each contract's
validator on every push and pull request.
