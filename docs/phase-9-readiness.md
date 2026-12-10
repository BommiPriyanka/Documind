# Phase 9 security, retrieval, and readiness report

Verified on 6 December 2026 in Codex Cloud. The application used PostgreSQL 17 with pgvector and a separate Python worker. The browser and backend suites ran against dedicated test databases and storage directories with synthetic fixtures.

This is a historical report from before migration `0017`; its role names and results describe the earlier four-role model.

## Checks and results

| Check | Result |
| --- | --- |
| Full backend suite | 29 passed against fresh PostgreSQL |
| Browser smoke test | 1 passed in Chromium, covering invoice and scanned PO upload, a page 2 citation, automatic matching, and a reviewer decision that completed the workflow |
| Role and tenant boundaries | Tests denied cross-workspace PDF, extraction, matching, workflow, search, and review access. Analyst, admin, and viewer roles could not record reviewer decisions |
| Request and session controls | Upload size and page limits, streamed request size, cross-site write rejection, sign-in throttling, HTTPS cookie attributes, session rotation, expiry, and logout checks passed |
| Live Ollama extraction | Qwen 2.5 1.5B supplied a vendor with verified source text. The rule-based amount remained €120 |
| Mock-provider extraction | Tests rejected invalid output and fabricated evidence, and preserved rule-based results during a provider outage |
| Schema checks | A fresh database migrated through `0009`. Downgrade to `0008` and re-upgrade passed on an isolated database. The existing development database upgraded from `0008` to `0009` with the same counts of document versions, comparisons, decisions, and workflows |
| Frontend | TypeScript type checking and Vite production build passed |
| Dependency checks | `pip check` passed. `pip-audit` and `npm audit` returned zero known advisories in the final scans. Python dependency and tooling versions were updated after the initial scan |
| Private storage | The development storage inspection reported no missing, stale temporary, or unreferenced files |
| API readiness | `GET /api/v1/ready` returned ready in the test instance and the development instance |

Starlette emitted a deprecation warning for its HTTPX test client. The tests completed successfully. Package scans covered the Python environment and npm lockfile. Container images and system packages were outside those scans.

## Retrieval evaluation

The evaluation uses synthetic documents with known answers, exact expected document versions and pages, and a separate tenant containing a decoy invoice with the same identifier. It checks that every returned citation quote exists on the page.

| Metric | PostgreSQL keywords | PostgreSQL keywords + live local MiniLM |
| --- | --- | --- |
| Correct first page for search | 2/2 | 3/3, including a semantic-only query |
| Supported answers with all expected page citations | 6/6 | 6/6 |
| Correct abstentions without citations | 3/3 | 3/3 |
| Denied cross-tenant scope requests | 3/3 | 3/3 |

The answers cover totals, the ₹2,000 invoice–PO difference, due date, delivery terms, cumulative billing from saved comparisons, and changes between revisions. This small regression set measures those scenarios. Accuracy on other vendors, layouts, languages, and scan quality needs a larger representative evaluation.

## Reproduce the backend checks

Start from the repository root with the documented development dependencies installed:

```sh
test_db=documind_test_phase9_$(date +%s)
docker compose exec -T db createdb -U documind "$test_db"
export DATABASE_URL="postgresql+psycopg://documind:documind-local@127.0.0.1:55432/$test_db"
export DOCUMIND_STORAGE="$(mktemp -d)"
export DOCUMIND_EMBEDDINGS_ENABLED=0

cd backend
../.venv/bin/alembic upgrade head
../.venv/bin/alembic check
../.venv/bin/python -m pytest -q -s --tb=short
```

For the live MiniLM result, create another fresh test database and private directory, start Ollama with `all-minilm:l6-v2` installed, and run:

```sh
DOCUMIND_EMBEDDINGS_ENABLED=1 ../.venv/bin/python -m pytest -q -s tests/test_retrieval_evaluation.py --tb=short
```

Run the migration round trip only on a disposable test database before running the suites:

```sh
../.venv/bin/alembic upgrade head
../.venv/bin/alembic downgrade 0008
../.venv/bin/alembic upgrade head
../.venv/bin/alembic check
```

From the root, the final dependency and frontend checks used:

```sh
.venv/bin/pip check
pip-audit --path .venv/lib/python3.12/site-packages
npm --prefix frontend audit
npm --prefix frontend run typecheck
npm --prefix frontend run build
```

## Reproduce the browser check

Use a fresh migrated database and private directory from the backend instructions. From `backend/`, provision a synthetic public user and workspace admin in the same organization. This command generates a private test credential file without printing passwords:

```sh
export DOCUMIND_BROWSER_ACCOUNTS="$(mktemp)"
../.venv/bin/python - <<'PY'
import json
import os
import secrets

from app.accounts import create_account
from app.platform_admins import grant

accounts = {}
for role in ("public", "admin"):
    email = f"{role}@browser.example.test"
    password = secrets.token_urlsafe()
    create_account(email, password, "Browser Smoke", role)
    accounts[role] = {"email": email, "password": password}
grant(accounts["admin"]["email"])
with open(os.environ["DOCUMIND_BROWSER_ACCOUNTS"], "w", encoding="utf-8") as stream:
    json.dump(accounts, stream)
PY
```

Start the test API and worker in two terminals from `backend/`, with the same test database and storage variables in both.

```sh
../.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8006 --no-access-log --no-proxy-headers
```

```sh
../.venv/bin/python -m app.worker
```

In another terminal, start the test frontend from `frontend/`:

```sh
DOCUMIND_DEV_API_URL=http://127.0.0.1:8006 npm run dev -- --host 127.0.0.1 --port 5183
```

With `DOCUMIND_BROWSER_ACCOUNTS` pointing to the generated file, run from `frontend/`:

```sh
DOCUMIND_BROWSER_URL=http://127.0.0.1:5183 DOCUMIND_CHROMIUM=/usr/bin/chromium npm run test:browser
```

Use the installed Chromium binary path on your machine. Each run expects a fresh database with an empty test workspace.

## Deployment readiness

The development instance is ready for local review. Production readiness depends on Phase 10. That phase must verify the target HTTPS and proxy configuration, secure cookies and trusted client addresses at ingress, database and storage access controls, a backup and restore drill, monitoring and alerts, and worker and PDF-processing isolation. The current setup uses loopback services and CLI-provisioned accounts. The production target and its external services still require approval and verification.
