# Deploy DocuMind with Vercel and a Docker host

The React frontend runs on Vercel. One Linux Docker host runs the FastAPI API, a persistent worker, and Caddy for HTTPS. The API and worker share a private PDF volume. PostgreSQL can run on Supabase. This deployment starts with an empty workspace unless you separately restore the database and corresponding PDF files.

## Prepare Supabase and the host

1. Use a dedicated Supabase project. Disable the Data API in its settings before running migrations. DocuMind authorizes reads and writes through FastAPI and connects directly to PostgreSQL.
2. Enable pgvector in Supabase. Use the direct connection if the host supports IPv6 or Supabase's **Session pooler** for an IPv4-only host. Set `DATABASE_URL` on the Docker host to the connection string with the `postgresql+psycopg://` scheme and `sslmode=require`. If Supabase installed the extension in the `extensions` schema and `vector` is outside the connection's search path, include `public,extensions` in that role's database search path.
3. Point an API hostname at the Docker host and allow inbound HTTPS and HTTP for Caddy. Put `DOCUMIND_API_HOST` and `DATABASE_URL` in an owner-only `deploy/.env.production` file on the host.
4. From the checkout, run the following commands. The migration must complete before the API and worker start. The account command prompts for the initial password.

```sh
docker compose --env-file deploy/.env.production -f deploy/compose.yaml up -d --build
docker compose --env-file deploy/.env.production -f deploy/compose.yaml ps -a
docker compose --env-file deploy/.env.production -f deploy/compose.yaml exec api \
  python -m app.accounts admin@example.test "Finance" --role admin
docker compose --env-file deploy/.env.production -f deploy/compose.yaml exec api \
  python -m app.platform_admins grant admin@example.test
```

The platform-admin command is optional and must be run separately for each trusted platform operator. Workspace admin access alone does not grant visibility across workspaces. Check `https://<api-hostname>/api/v1/ready` for a 200 response before connecting Vercel. Create a public user for the initial sign-in check.

## Connect Vercel

Use the Vite preset and `frontend` as the project root. Once the API has a real HTTPS hostname, add `frontend/vercel.json` with the API rewrite first and the React Router fallback second. Replace the example hostname before committing:

```json
{
  "rewrites": [
    { "source": "/api/v1/:path*", "destination": "https://api.example.com/api/v1/:path*" },
    { "source": "/((?!api/|assets/).*)", "destination": "/index.html" }
  ]
}
```

Keeping the API under the Vercel origin preserves the browser's session cookies and the PDF viewer's same-origin requests. In the deployed app, verify secure cookies, digital and scanned PDF upload, worker completion, login throttling behind the proxy, and reopening a PDF after restarting the services. Back up the PDF volume alongside the PostgreSQL database and test restoring both before uploading real finance documents.

## Render single-service digital PDF demo

For the existing Render Web Service, use the repository root and `deploy/Dockerfile`. Set
`PORT=8004` and the health check path to `/api/v1/ready`. The container now applies Alembic
migrations at startup, before binding the API port, and accepts Render's `PORT` value. Set these variables in Render:

| Variable | Value |
| --- | --- |
| `DATABASE_URL` | Supabase Session pooler PostgreSQL URI with the `postgresql+psycopg://` scheme and `sslmode=require` |
| `DOCUMIND_SECURE_COOKIE` | `1` |
| `DOCUMIND_STORAGE_BACKEND` | `supabase` |
| `SUPABASE_URL` | HTTPS project origin, without a trailing path |
| `SUPABASE_STORAGE_BUCKET` | Name of your private PDF bucket |
| `SUPABASE_STORAGE_KEY` | Server-side Supabase secret or legacy service-role key |
| `DOCUMIND_PROCESSING_MODE` | `inline` |

Keep the Data API disabled and the PDF bucket private. The storage key and database URL belong on Render.
Apply Alembic migrations from a trusted shell connected to the same database before starting Render,
and provision the first account there if needed. Point the Vercel rewrite above to the Render HTTPS origin.
Sign-in is password-only; no email delivery configuration is required.

In this mode the API saves PDFs in the bucket and extracts text before returning from an
upload. It accepts searchable PDFs or JPEG/PNG images (multiple images become one multi-page PDF),
up to 5 MiB and 10 pages per document, including new versions. Images are read with the bundled
Tesseract OCR engine. The API builds the keyword index on upload and can index existing
readable pages when a user searches or asks a question. The API advances workflows through matching
and evidence preparation, then waits for a workspace admin to record a decision. Open the details of an
older queued workflow to resume it. Hosted PDF uploads still require searchable text. Local mode uses the
private directory and worker, including OCR for scanned PDFs. If you reuse a database with documents originally
uploaded to your Mac, copy their original PDFs to the private bucket under the same storage keys before
trying to view them through Render.

After deployment, sign in on the Vercel site with the account password, upload the synthetic digital invoice, check its page text,
refresh, and open the original PDF. Verify the object in Supabase Storage and the page rows in the Table Editor.


### Optional hosted answers

Set `DOCUMIND_HOSTED_RAG=1` and `OPENAI_API_KEY` in Render to enable hosted answer synthesis.
The default is `gpt-4.1-mini`. Override it with `DOCUMIND_RAG_MODEL` if your account uses a
different model that supports structured output. Enable this only if your organization authorizes
sending questions, document filenames, and retrieved excerpts to OpenAI. API usage can incur charges.
With the option unset, the assistant uses local retrieval and deterministic answers.

In **Assistant → Scope → Choose an invoice and PO**, select the two documents and click
**Check invoice against PO**, or ask your own question. This checks the selected versions without
creating a saved comparison.

### Public personal workspaces

Apply migrations through `0017` as part of a coordinated backend deployment. Migration `0015`
revoked sessions during the earlier email-code rollout; `0016` removes the unused OTP challenge table;
`0017` adds platform administration, records registration dates for new accounts, and consolidates legacy
workspace roles into `admin` and `public`. Existing accounts retain their passwords and receive the
`public` workspace role unless they were admins. Older users' registration dates remain unknown.
Upload versions created before this migration are attributed to their document's original uploader,
because historical per-version uploaders were not recorded.
The current API readiness
check expects the database revision for the running build. After the backend is updated, set
`DOCUMIND_PUBLIC_SIGNUP=1` on Render to show **Create a personal account**. Keep the Supabase Data API
disabled and the PDF bucket private. Personal sign-up uses a username, contact email, and password.
The contact email is not used for sign-in or verified by email.
Allow 25 document versions per personal workspace.

| Access | Capabilities |
| --- | --- |
| Personal account | Upload invoices and POs, view document PDFs and extracted data, correct extracted values, compare invoices and POs, view history and export comparisons |
| Team public user | Document and matching tools, workflow controls, corrections, review participation, and responses to questions addressed to them |
| Team admin | Public-user tools plus invitations, membership roles, workspace access activity, and finance decisions |
| Platform admin | A separate explicit grant for the metadata-only cross-workspace dashboard |

Public personal accounts receive a separate organization and cannot access other workspaces. Existing
team members whose old roles were analyst, reviewer, or viewer are mapped to `public`; only workspace
admins can record finance decisions. The **Platform administration** dashboard reports account, upload,
processing-outcome, and correction metadata; it does not expose extracted content or PDFs. To grant or
remove that global capability from a trusted shell, run
`python -m app.platform_admins grant <existing-login>` or
`python -m app.platform_admins revoke <existing-login>` with the deployed backend environment. Ask the
operator to sign out and back in after a grant.
