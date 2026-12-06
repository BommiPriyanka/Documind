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
```

Check `https://<api-hostname>/api/v1/ready` for a 200 response before connecting Vercel. Create a reviewer and an analyst for the initial verification.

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
