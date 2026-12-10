# DocuMind AI

Phases 0 through 9 provide a local finance workspace for uploading, reading, and reopening PDF invoices and purchase orders. The split document view shows the private original and text extracted per page. This milestone uses synthetic documents.

## Start locally

Requires Python 3.12, Node.js 22.12 or later, Docker Compose, and Tesseract with the English language data (`tesseract --list-langs` should list `eng`).

From the repository root:

```sh
cp -n .env.example .env
docker compose up -d --wait
python3 -m venv .venv
.venv/bin/pip install --upgrade pip==26.3
.venv/bin/pip install -r backend/requirements.txt
npm --prefix frontend ci
cd backend
../.venv/bin/alembic upgrade head
../.venv/bin/python -m app.accounts analyst@example.test "Local Finance" --role analyst
```

The account command prompts for a password. Start each process in a separate terminal:

| Working directory | Command |
| --- | --- |
| `backend` | `../.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8004 --no-access-log --no-proxy-headers` |
| `backend` | `../.venv/bin/python -m app.worker` |
| `frontend` | `npm run dev` |

Open `http://127.0.0.1:5173/` and sign in with the account you created. Check the API with `curl -fsS http://127.0.0.1:8004/api/v1/ready`.
Each sign-in sends a six-digit verification code to the account email. Local codes are captured by Mailpit at `http://127.0.0.1:8025`; copy the latest code into the sign-in form. If `.env` already existed before this change, add the `DOCUMIND_SMTP_*` settings from `.env.example`.

For hosted email on Render, use Resend's HTTPS API instead of SMTP. Free Render services block outbound SMTP ports. Add `DOCUMIND_RESEND_API_KEY` to the backend service environment and set `DOCUMIND_SMTP_FROM` to a sender address on a domain verified with Resend. The API sends over HTTPS; the local SMTP settings above remain for Mailpit.

### Try the first demo

1. Upload `fixtures/INV-1001-digital.pdf` as an invoice. In **Extracted fields**, check the **Printed total** of ₹12,000. Click **Page 2** beside that field to open the original page and highlight the matching line in **Page text**.
2. Upload `fixtures/PO-9001-scanned.pdf` as a purchase order. Its only page is an image, and the workspace should label the extracted text **OCR**.
3. Record a document's URL, including the page selection. Stop and start the API and worker again, then reopen that URL.
4. Run the SQL below to inspect the same documents and page text.

The database is retained in the Compose volume, and PDF files are retained in the ignored `private/` directory. Keep both for persistence. Uploads are limited to 20 MiB and 50 pages. An exact file duplicate in the same workspace links to the existing record. The worker claims queued work with a PostgreSQL row lock and saves page results and status together. Interrupted transactions roll back and the next worker can reclaim the job. Page warnings support a bounded retry that preserves successfully read pages. Job status is visible at upload and completion. Page results become visible when the job commits.

The local role codes are `admin`, `analyst`, `reviewer`, and `viewer`. All can read their organization's documents. Admins and analysts can upload or retry. Accounts are provisioned through the local CLI and use their first membership. The database stores an Argon2 password hash and an expiring session token hash. Sessions last up to eight hours, so reloading the app during an active session does not prompt for another code. Migration `0015` revokes sessions created before email-code sign-in was enforced. Local HTTP uses an HttpOnly SameSite cookie. Set `DOCUMIND_SECURE_COOKIE=1` when serving over HTTPS.

## Compare an invoice with a purchase order

1. Upload both synthetic fixtures into the same workspace if they are missing. Choose **Invoice** for `INV-1001-digital.pdf` and **Purchase order** for `PO-9001-scanned.pdf`.
2. Open the processed invoice and select **Compare with PO**. DocuMind ranks processed POs by reference and vendor. You can search for and select any accessible PO manually.
3. Select `PO-9001` and click **Compare and save**. The demo shows 10 → 12 keyboards and ₹10,000 → ₹12,000. Open **PO evidence** or **Invoice evidence** to inspect the cited page.
4. Use **Matching** in the sidebar to reopen the saved result.

Monetary comparisons use the larger of the absolute allowance or the percentage of the PO value. Quantity comparisons are exact. Different or unknown currencies prevent monetary comparison. Lower billed quantities and missing PO lines are flagged for possible partial billing. Cumulative quantities use earlier saved comparisons with the same PO version, matching vendor and currency, and distinct invoice numbers. These quantities represent comparison history. Potential duplicate invoices and ambiguous item matches are flagged for review.

Each result stores the two document versions, extracted values and evidence as they were when compared, and the applied tolerances. Analysts and admins can create comparisons. All workspace roles can read their workspace's saved results.

## Revisions, corrections, and activity

Open a document and expand **Versions and activity**. **Upload revision** keeps the original PDF and creates a new numbered version of the same document. The document library opens the latest version. Use the version list to revisit older PDFs and fields.

Under **Extracted fields**, expand **Correct a field or view history**. Select a header field, enter a corrected value or clear it explicitly, and give a reason. Enter dates as `YYYY-MM-DD`, amounts as plain decimals, and currencies as supported three-letter codes. A correction records the actor, time, previous value, and original evidence. It applies only to the selected version. A later comparison uses the corrected values and records their provenance. Earlier comparisons keep their saved values and evidence.

The activity list displays the latest 50 events for that document, including PDF uploads, revisions, corrections, processing retries, and comparisons. Older activity from before this migration has no audit event. Uploading identical file bytes returns the existing version. Repeated correction and retry requests with the same operation ID do not create a second operation. After interruption before a processing transaction commits, the worker can reclaim the job. A retry preserves already-read pages.

## Overview and finance review

The **Overview** shows document, processing, discrepancy, and pending-review counts from PostgreSQL. Use the **Document library** controls to search by filename, filter invoices or purchase orders, and sort the results.

A saved comparison with discrepancies or insufficient information enters **Review queue** automatically. Analysts and admins can also use **Send for review** on a saved comparison. Open a case to see the saved values, differences, and page evidence.

Provision a separate account in the same local workspace to test the reviewer role. For example, from `backend/` run `../.venv/bin/python -m app.accounts finance@example.test "Local Finance" --role reviewer` and choose a password at the prompt. As that user, select **Accept comparison**, **Reject comparison**, or **Request correction** and record a reason. Your decision, identity, timestamp, and linked comparison remain under **Decided**. After a correction request, update the relevant version and save a new comparison for review. Decisions apply to the saved comparison and do not trigger payments.

## Optional local Ollama assistance

By default the worker uses its extraction rules. To enable local assistance:

```sh
docker compose --profile local-ai up -d ollama
curl -fsS http://127.0.0.1:11434/api/version
docker compose exec -T -e OLLAMA_HOST=127.0.0.1:11434 ollama ollama pull qwen2.5:1.5b
```

Set `DOCUMIND_OLLAMA_ENABLED=1` in the root `.env` and restart the worker. The optional Compose service binds to loopback and disables Ollama cloud features. The worker uses only the exact installed local model tag and sends it a bounded set of labeled text excerpts. It leaves rules-based values in place and rejects unverified suggestions. If Ollama cannot be reached, the worker saves the rule results and shows its status on the document. Older extractions retain their saved fields and evidence.

Upload `fixtures/INV-OLLAMA-alternate-label.pdf` as an invoice. When the model returns a verified suggestion, the **Vendor** field reads **Example Services**, with an Ollama provenance label and a page citation. The **€120** total still comes from the rules. Mock-provider tests cover valid and invalid outputs separately from a live-model check.

## Search and ask about documents

Open **Assistant** for organization-wide access to each document's latest version. From a particular PDF, **Ask about document** opens that exact version. From a saved comparison, **Ask about invoice and PO** scopes answers to the two versions pinned to the comparison. **Search text** returns ranked passages. **Ask** uses saved fields and comparisons for supported financial questions and quotes page text for wording questions. When it cannot verify an answer, it shows no citations.

The worker indexes committed page text into overlapping chunks and PostgreSQL full-text indexes. To add local semantic search, keep the optional Ollama service running and install the MiniLM embedding model:

```sh
docker compose exec -T -e OLLAMA_HOST=127.0.0.1:11434 ollama ollama pull all-minilm:l6-v2
```

Set `DOCUMIND_EMBEDDINGS_ENABLED=1` in the root `.env` and restart the API and worker. If a document was already indexed as keyword-only, open its Assistant scope and choose **Refresh index** as an analyst or admin. Keyword search works during a local model outage. Semantic indexing uses a bounded set of chunks per version and leaves the remaining passages available to keyword search.

Try the demo questions with the saved `INV-1001` and `PO-9001` comparison:

- “What is the total on this invoice?” returns ₹12,000 from invoice page 2.
- “Why is this invoice higher than the PO?” explains the two extra keyboards and ₹2,000 difference with evidence from both documents.
- “What is the vendor’s bank branch?” abstains if that information is absent.

## Run an invoice workflow

Open an invoice and select **Start workflow**, or use **Workflows → Start workflow**. Pick a PO version manually or let DocuMind select a unique, compatible match using the invoice's PO reference. Each run stays tied to its selected invoice and PO versions. The workflow checks extraction, saves or reuses the comparison, and prepares a cited advisory summary.

The worker claims one persisted step at a time. The application shows the timeline and pauses at **Awaiting finance review** until a finance reviewer records a decision in the linked review case. For an identical saved comparison, the workflow reuses its case and any existing human decision. **Completed** means a decision was recorded and can include a rejection or correction request.

Analysts and admins can cancel an active run before it reaches finance review. A failed run can be retried up to three times. For example, upload a missing PO before retrying an automatic match. An interrupted transaction rolls back so another worker can reclaim that step. The same start or command request ID cannot create duplicate operations within a workspace.

## Sign-in and workspace roles

Accounts use the same DocuMind sign-in page. Every new sign-in requires the account password and a six-digit code sent to the verified email address. The backend reads the workspace and current role from the session.

| Role | Permissions within the assigned workspace |
| --- | --- |
| Viewer | Read documents, compare results, review history, and use cited Q&A |
| Analyst | Viewer access plus upload, correction, matching, and workflow operations |
| Finance reviewer | Viewer access plus recording finance decisions |
| Workspace admin | Analyst access plus member invitations and role management |

The first local workspace admin is provisioned through the account CLI. From `backend/`, run `../.venv/bin/python -m app.accounts admin@example.test "Local Finance" --role admin` and choose a password when prompted. Use the exact organization name if it differs. The email must be a new account.

After sign-in, an admin opens **Users & roles**, chooses a role, and creates a one-time activation link. Share the link privately with the invitee, who chooses their own password. The link expires after 24 hours. Admins can revoke an unused invitation or issue a replacement. An invitation creates a new account. Existing members keep their accounts when their roles change, and active sessions in that workspace are revoked. The last workspace admin cannot be demoted.

> Share invitations through an address the recipient can reach. A Cloud Desktop loopback link works on that Cloud machine.

## Inspect the development database

For DBeaver or pgAdmin, create a PostgreSQL connection using host `127.0.0.1`, port `55432`, database `documind`, user `documind`, and the password in your local `.env`. Run the client on the machine hosting Compose or use an authorized tunnel. For a local shell:

```sh
docker compose exec db psql -U documind -d documind
```

```sql
BEGIN READ ONLY;

SELECT d.id, d.organization_id, d.uploader_id, d.kind, v.filename,
       v.version, v.storage_key, v.sha256, v.size_bytes, v.page_count,
       j.status, j.attempts, p.page_number, p.method, p.warning, p.text
FROM documents AS d
JOIN document_versions AS v ON v.document_id = d.id
JOIN processing_jobs AS j ON j.version_id = v.id
LEFT JOIN document_pages AS p ON p.version_id = v.id
WHERE v.filename IN ('INV-1001-digital.pdf', 'PO-9001-scanned.pdf')
ORDER BY d.id, v.version, p.page_number;

COMMIT;
```

The storage key locates the original under `DOCUMIND_STORAGE`. From `backend/`, run `../.venv/bin/python -m app.inspect_storage` to list missing files and older unreferenced PDFs for reconciliation. The worker automatically extracts structured fields for existing readable versions from their saved page text. Extracted amounts are PostgreSQL `NUMERIC` values. Unsupported or missing values remain empty. A total can be validated against the subtotal, discount, tax, and shipping when all four amounts are recognized. Use the review queue to find saved finance decisions.

Extraction supports selectable and OCR page text, labeled goods and service tables, GST/VAT/sales tax labels, and several currency and number formats. Ambiguous dates or currencies remain blank. For example, a standalone dollar sign does not identify which dollar currency is used. Use the page evidence to confirm the values before relying on them.

Trace an extracted total to its evidence:

```sql
BEGIN READ ONLY;

SELECT v.filename, v.version, x.document_number, x.currency, x.printed_total,
       e.page_number, e.method, e.source_text, e.validation_outcome
FROM document_versions AS v
JOIN document_extractions AS x ON x.version_id = v.id
LEFT JOIN field_evidence AS e ON e.version_id = v.id AND e.field = 'printed_total'
WHERE v.filename = 'INV-1001-digital.pdf';

SELECT i.description, i.sku, i.quantity, i.unit_price, i.line_total, i.page_number
FROM extraction_line_items AS i
JOIN document_versions AS v ON v.id = i.version_id
WHERE v.filename = 'INV-1001-digital.pdf'
ORDER BY v.version, i.position;

COMMIT;
```

To inspect saved comparisons, run this read-only query:

```sql
BEGIN READ ONLY;

SELECT r.id, r.invoice_version_id, r.po_version_id, r.outcome,
       r.absolute_tolerance, r.percentage_tolerance, d.field, d.severity,
       d.detail ->> 'po_value' AS po_value,
       d.detail ->> 'invoice_value' AS invoice_value,
       d.detail ->> 'delta' AS difference
FROM matching_results AS r
LEFT JOIN matching_discrepancies AS d ON d.comparison_id = r.id
ORDER BY r.id DESC, d.position;

COMMIT;
```

Inspect version history and corrections for one local document. Replace `1` with its document ID:

```sql
BEGIN READ ONLY;

SELECT v.version, v.filename, v.created_at, c.field,
       c.previous_value, c.corrected_value, c.reason, u.email AS corrected_by,
       c.created_at AS corrected_at
FROM document_versions AS v
LEFT JOIN field_corrections AS c ON c.version_id = v.id
LEFT JOIN users AS u ON u.id = c.actor_id
WHERE v.document_id = 1
ORDER BY v.version, c.id;

SELECT action, version_id, record_id, actor_id, request_id, created_at
FROM audit_events
WHERE document_id = 1
ORDER BY id;

COMMIT;
```

To trace decisions to their comparison and reviewer:

```sql
BEGIN READ ONLY;

SELECT c.id AS case_id, c.comparison_id, c.status, r.invoice_version_id,
       r.po_version_id, d.decision, d.reason, u.email AS reviewer, d.created_at
FROM review_cases AS c
JOIN matching_results AS r ON r.id = c.comparison_id
LEFT JOIN review_decisions AS d ON d.case_id = c.id
LEFT JOIN users AS u ON u.id = d.reviewer_id
ORDER BY c.id DESC;

COMMIT;
```

To inspect model provenance, add `e.provider` and `e.model` to the field-evidence query above. `document_extractions.assistance_status` stores the worker's result for the document.

Inspect searchable chunks and the locally installed embedding model digest:

```sql
BEGIN READ ONLY;

SELECT v.filename, c.page_number, c.position, c.start_offset, c.end_offset,
       c.source_text, vector_dims(c.embedding) AS dimensions, c.embedding_model
FROM document_chunks AS c
JOIN document_versions AS v ON v.id = c.version_id
WHERE v.filename = 'INV-1001-digital.pdf'
ORDER BY v.id, c.page_number, c.position;

SELECT version_id, status, chunk_count, embedding_model, updated_at
FROM indexing_jobs
ORDER BY version_id;

COMMIT;
```

To inspect stored workflow state and its transitions:

```sql
BEGIN READ ONLY;

SELECT w.id, w.state, w.invoice_version_id, w.po_version_id, w.comparison_id,
       w.review_case_id, w.retry_count, s.from_state, s.state AS step_state,
       s.message, s.created_at
FROM workflow_executions AS w
JOIN workflow_steps AS s ON s.workflow_id = w.id
ORDER BY w.id, s.id;

COMMIT;
```

## Verify

See the [Phase 9 report](docs/phase-9-readiness.md) for the security results, measured retrieval outcomes, browser setup, and checks still required before deployment. The API logs route templates and request IDs. Run it with `--no-access-log --no-proxy-headers` behind the local Vite proxy to avoid logging raw query strings and trusting forwarded client addresses in development.

From the repository root, create a fresh, isolated database and private directory for each integration test run:

```sh
test_db=documind_test_$(date +%s)
docker compose exec -T db createdb -U documind "$test_db"

(
  cd backend
  export DATABASE_URL="postgresql+psycopg://documind:documind-local@127.0.0.1:55432/$test_db"
  export DOCUMIND_STORAGE="$(mktemp -d)"
  ../.venv/bin/alembic upgrade head &&
  ../.venv/bin/alembic check &&
  ../.venv/bin/python -m pytest -q
)
npm --prefix frontend run typecheck
npm --prefix frontend run build
```

Use your configured local PostgreSQL credentials if you changed the example values. The integration test exercises real PostgreSQL, native PDF extraction, and Tesseract. The browser walkthrough above exercises the frontend and restart behavior.

## Cumulative billing and case collaboration

Save a comparison for each invoice billed against the same purchase order version. Open the latest comparison and scroll to **Cumulative PO billing** to see ordered, previously billed, current, total, remaining, and excess quantities for each line. For example, bills of 40, 35, and 30 against 100 ordered show 105 billed and a 5-unit discrepancy on the third comparison. The table is a snapshot from when the comparison was saved. Comparisons saved before migration 0011 retain their original findings.

Open **Review queue** and select a pending case. An admin or analyst can assign a finance reviewer and set a due date. Use **My cases**, **Unassigned**, and **Overdue** to find work. A finance reviewer can send an analyst a question with an invoice or PO citation from a saved finding. The addressed analyst finds open questions under **Questions for me**. The case keeps the question, response, identities, timestamps, and the link to the exact document version and page.

## Finance reconciliation

On a processed invoice or purchase order, open **Correct extracted data or view history**, choose the line, and edit its quantity, SKU, or unit price. Save a reason. The original extraction and source page remain available, and the correction history records who changed each value and when. New comparisons use the corrected values. Printed totals remain as extracted from the PDF.

To include delivery evidence, open an invoice and choose **Compare with PO**, select the PO, and enable **Include a goods receipt**. Enter the receipt reference, date, and cumulative delivered quantity for each PO line in that line's unit of measure. The saved three-way comparison shows ordered, billed, and received quantities. Billing above recorded delivery creates a review finding. Receipt quantities are entered by the analyst from the goods receipt.

Choose **Export CSV** on a saved comparison to download its findings, source-page references, finance decisions available at export time, and receipt quantities when present.

For the Vercel frontend and a separately hosted Docker API and worker, see the [deployment guide](docs/deployment.md).
