# Running SoloBiz on Google Cloud Run

This moves the public app (`solobiz.dev`) and the admin portal (`admin.solobiz.dev`) from Render to Google Cloud Run's free tier. The database stays where it is (Neon, through `DATABASE_URL`), so no data is copied or moved.

Render stays deployable as a fallback. `render.yaml` and the Render build and start commands are unchanged.

You run every command in this guide yourself. Nothing here has been deployed and no DNS has been changed.

## What the code now does

- `Dockerfile` builds the React app in `web/` in one stage, then runs the Python app on `python:3.13-slim` as a non-root user. It starts with `uvicorn app:app --host 0.0.0.0 --port ${PORT:-8080} --proxy-headers --forwarded-allow-ips='*'`.
- `Dockerfile.admin` runs the admin portal (`server.admin_app`) with Gunicorn. It does not include the public app's `api/` package or the React build, so the admin service shares only the database.
- `.dockerignore` keeps `.git`, `node_modules`, `web/dist`, `__pycache__`, `*.db`, `.env`, tests, e2e and docs out of the image.
- `server/hosting.py` detects where the app runs (Render sets `RENDER`, Cloud Run sets `K_SERVICE`, and any `DATABASE_URL` counts as hosted). Hosted runs get secure session cookies unless `SESSION_COOKIE_SECURE` or `ADMIN_COOKIE_SECURE` says otherwise.
- `/healthz` reports the version from `APP_VERSION`, falling back to `GIT_COMMIT` or `RENDER_GIT_COMMIT`.
- Database connections are opened when a request needs them (no startup pool), so an idle instance holds no connections.
- Migrations run at startup under a PostgreSQL advisory lock, so two instances starting together do not race. Each migration is written to be safe to run again. This change adds no new migration.

## Before you start

1. **Confirm a backup of the Neon database.** Take a branch or export in the Neon console. Deploying does not change the data, but confirm the backup before the first deploy.
2. **Copy the environment variable names and values from the Render dashboard** (Environment tab). You will re-enter them in step 5. Do not paste values into chat.
3. Keep the Render service running until the Cloud Run deploy has passed the smoke test.

Set your variables once in your own terminal:

```bash
export PROJECT_ID=your-project-id
export BILLING_ACCOUNT=XXXXXX-XXXXXX-XXXXXX
export REGION=europe-west1
gcloud config set project "$PROJECT_ID"
```

## 1. Enable the APIs

```bash
gcloud services enable run.googleapis.com cloudbuild.googleapis.com \
  artifactregistry.googleapis.com secretmanager.googleapis.com
```

## 2. Create the image repository (used by the admin build)

```bash
gcloud artifacts repositories create solobiz \
  --repository-format=docker --location="$REGION" \
  --description="SoloBiz container images"
```

## 3. Set a $1 budget alert

Free-tier usage should cost nothing, but a budget warns you if it does. A budget sends alerts; it does not stop spending.

```bash
gcloud billing budgets create \
  --billing-account="$BILLING_ACCOUNT" \
  --display-name="solobiz-free-tier" \
  --budget-amount=1USD \
  --filter-projects="projects/$PROJECT_ID" \
  --threshold-rule=percent=0.5 \
  --threshold-rule=percent=0.9 \
  --threshold-rule=percent=1.0
```

## 4. Store secrets in Secret Manager

Create each secret from your own terminal, typing the value at the prompt or piping it from your password manager. Never paste a value into chat or into a file in the repository.

```bash
# Repeat for each secret. Type or paste the value at the hidden prompt.
read -rs -p "SECRET_KEY value: " VALUE; echo
printf '%s' "$VALUE" | gcloud secrets create solobiz-secret-key --data-file=-
unset VALUE
```

Secrets to create (the names are what the commands below use):

| Secret name | Environment variable |
|---|---|
| `solobiz-secret-key` | `SECRET_KEY` |
| `solobiz-admin-secret-key` | `ADMIN_SECRET_KEY` |
| `solobiz-database-url` | `DATABASE_URL` (see step 6) |
| `solobiz-flw-secret-key` | `FLW_SECRET_KEY` |
| `solobiz-flw-secret-hash` | `FLW_SECRET_HASH` |
| `solobiz-resend-api-key` | `RESEND_API_KEY` |
| `solobiz-gmail-app-password` | `GMAIL_APP_PASSWORD` |
| `solobiz-smtp-password` | `SMTP_PASSWORD` |
| `solobiz-vapid-private-key` | `VAPID_PRIVATE_KEY` |

Let the Cloud Run runtime service account read them. Its default name is `PROJECT_NUMBER-compute@developer.gserviceaccount.com`:

```bash
PROJECT_NUMBER=$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')
for s in solobiz-secret-key solobiz-admin-secret-key solobiz-database-url \
         solobiz-flw-secret-key solobiz-flw-secret-hash solobiz-resend-api-key \
         solobiz-gmail-app-password solobiz-smtp-password solobiz-vapid-private-key; do
  gcloud secrets add-iam-policy-binding "$s" \
    --member="serviceAccount:$PROJECT_NUMBER-compute@developer.gserviceaccount.com" \
    --role=roles/secretmanager.secretAccessor
done
```

## 5. Deploy the main app

Use the deploy command from the plan. It builds the root `Dockerfile` with Cloud Build:

```bash
gcloud run deploy solobiz --source . \
  --region "$REGION" \
  --allow-unauthenticated \
  --memory 512Mi --cpu 1 \
  --min-instances 0 --max-instances 2 \
  --concurrency 40 --timeout 60
```

Then set the environment variables and secrets. Fill each non-secret value from the Render dashboard. `APP_VERSION` is set from the commit you are deploying:

```bash
gcloud run services update solobiz --region "$REGION" \
  --update-env-vars "APP_VERSION=$(git rev-parse --short HEAD),ADMIN_COOKIE_SECURE=true,SESSION_COOKIE_SECURE=true,SITE_BASE_DOMAIN=solobiz.dev,SITE_URL_SCHEME=https,SITE_SUBDOMAINS=<copy from Render>,FLW_BASE_URL=<copy from Render>,GMAIL_USER=<copy from Render>,RESEND_FROM_EMAIL=<copy from Render>,SMTP_SERVER=<copy from Render>,SMTP_PORT=<copy from Render>,SMTP_USER=<copy from Render>,VAPID_PUBLIC_KEY=<copy from Render>,VAPID_SUBJECT=<copy from Render>" \
  --update-secrets "SECRET_KEY=solobiz-secret-key:latest,DATABASE_URL=solobiz-database-url:latest,FLW_SECRET_KEY=solobiz-flw-secret-key:latest,FLW_SECRET_HASH=solobiz-flw-secret-hash:latest,RESEND_API_KEY=solobiz-resend-api-key:latest,GMAIL_APP_PASSWORD=solobiz-gmail-app-password:latest,SMTP_PASSWORD=solobiz-smtp-password:latest,VAPID_PRIVATE_KEY=solobiz-vapid-private-key:latest"
```

**Push notifications.** Push messages are sent in a background thread after the response is returned. Without CPU allocated between requests, that work can stall until the next request reaches the same instance. Adding `--no-cpu-throttling` delivers them within about 300 ms. The trade-off is that the instance's CPU is billed while it is running, not only during requests. With `--min-instances 0` the instance stops after a short idle period, so the cost stays small. Decide this before go-live:

```bash
gcloud run services update solobiz --region "$REGION" --no-cpu-throttling
```

**Cold starts.** With `--min-instances 0`, the first request after an idle period starts a new instance. That takes a few seconds, and includes the Neon database waking from its own idle suspension. Set `--min-instances 1` only if the slow first load matters more than the free tier.

## 6. Database (Neon)

Use Neon's **pooled** connection string (its host contains `-pooler`), with `sslmode=require`, for `DATABASE_URL`. Up to 80 connections can be open at once (2 instances × concurrency 40), and the pooler handles that. The direct endpoint can run out of connections under that load.

Store it as the `solobiz-database-url` secret (step 4). Use the same database as Render, so no data is copied.

## 7. Smoke test

```bash
RUN_URL=$(gcloud run services describe solobiz --region "$REGION" --format='value(status.url)')
deploy/smoke.sh "$RUN_URL"
```

The script checks `/healthz`, `/`, `/login`, `/site/<slug>`, a `/media/` path, `/api/session`, and that a POST without a CSRF token is refused with `400 Invalid request token`. Set `SMOKE_SITE_SLUG` to a published website slug, and `SMOKE_MEDIA_PATH` to a real `/media/<token>` path, to test those routes against live data:

```bash
SMOKE_SITE_SLUG=your-slug SMOKE_MEDIA_PATH=/media/your-token deploy/smoke.sh "$RUN_URL"
```

Before any DNS change, check `/healthz` shows your commit in `version`.

## 8. Point solobiz.dev at Cloud Run

```bash
gcloud beta run domain-mappings create --service solobiz --domain solobiz.dev --region "$REGION"
gcloud beta run domain-mappings create --service solobiz --domain www.solobiz.dev --region "$REGION"
```

1. The first command asks you to verify ownership of `solobiz.dev`. Google gives you a **TXT record** to add at your DNS host. Verify in Google Search Console if prompted.
2. The mapping lists the **A and AAAA records** Cloud Run needs. Add them at your DNS host.
3. If the DNS host is Cloudflare, set these records to **DNS only** (grey cloud) until the certificate shows Active:
   ```bash
   gcloud beta run domain-mappings describe --domain solobiz.dev --region "$REGION"
   ```
4. Once the certificate is Active, you can turn the proxy back on if you use it.
5. The **Cloudflare Worker route is unchanged.** `cloudflare/worker.js` fetches `https://solobiz.dev`, which now resolves to Cloud Run. Check that the business-website subdomains still load after the switch.

Remove the old Render custom domain only after the new one has been live for a while.

## 9. Flutterwave webhook

In the Flutterwave dashboard, set the webhook URL to:

```
https://solobiz.dev/api/billing/webhook
```

The webhook is checked by its secret hash (`FLW_SECRET_HASH`), so that value must match the dashboard. If the dashboard also has a redirect or callback URL, point it at the `solobiz.dev` address.

## 10. Admin portal (second service)

Build and deploy the admin image with Cloud Build, using the explicit config:

```bash
gcloud builds submit --config deploy/cloudbuild.admin.yaml \
  --substitutions=_TAG="$(git rev-parse --short HEAD)" .
```

Then set its variables. It reads the same database, and uses only its own admin key:

```bash
gcloud run services update solobiz-admin --region "$REGION" \
  --update-env-vars "ADMIN_COOKIE_SECURE=true" \
  --update-secrets "DATABASE_URL=solobiz-database-url:latest,ADMIN_SECRET_KEY=solobiz-admin-secret-key:latest"
```

Map `admin.solobiz.dev` with the same steps as in step 8, substituting `--service solobiz-admin`. Keep the admin service on its own domain. Do not link it to the main app's routes.

## Environment variable checklist

| Variable | Where it goes | Notes |
|---|---|---|
| `SECRET_KEY` | secret | Session signing key. At least 32 characters. |
| `ADMIN_SECRET_KEY` | secret | Admin portal signing key. Used by the `solobiz-admin` service only. |
| `DATABASE_URL` | secret | Neon pooled URL with `sslmode=require`. |
| `ADMIN_COOKIE_SECURE` | env | `true` on Cloud Run. |
| `SESSION_COOKIE_SECURE` | env | `true` on Cloud Run. |
| `APP_VERSION` | env | Set from the commit, e.g. `$(git rev-parse --short HEAD)`. Shown by `/healthz`. |
| `ALLOW_DEV_OTP` | **do not set** | Development-only code that skips real OTP delivery. Must never be set in production. |
| `SITE_BASE_DOMAIN` | env | `solobiz.dev`. |
| `SITE_SUBDOMAINS` | env | Copy from Render. |
| `SITE_URL_SCHEME` | env | `https`. |
| `FLW_BASE_URL` | env | Copy from Render. |
| `FLW_SECRET_KEY` | secret | Flutterwave API key. |
| `FLW_SECRET_HASH` | secret | Must match the webhook secret in the Flutterwave dashboard. |
| `RESEND_API_KEY` | secret | Email via Resend. |
| `RESEND_FROM_EMAIL` | env | Copy from Render. |
| `GMAIL_USER` | env | Copy from Render. |
| `GMAIL_APP_PASSWORD` | secret | Gmail app password. |
| `SMTP_SERVER`, `SMTP_PORT`, `SMTP_USER`, `SMTP_USERNAME` | env | Copy from Render. `SMTP_USERNAME` is an alias of `SMTP_USER`; set whichever Render uses. |
| `SMTP_PASSWORD` | secret | SMTP password. |
| `VAPID_PUBLIC_KEY` | env | Public key for push notifications. |
| `VAPID_PRIVATE_KEY` | secret | Private key for push notifications. |
| `VAPID_SUBJECT` | env | Copy from Render. |

`PORT` is set by Cloud Run; do not set it yourself.

## Run it locally with Docker

```bash
docker build -t solobiz:local .
docker run --rm -p 8080:8080 \
  -e SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')" \
  -v solobiz-data:/data \
  solobiz:local
```

Without `DATABASE_URL`, the container uses SQLite in the `/data` volume. Set `DATABASE_URL` to test against Neon instead. Then run the smoke test:

```bash
deploy/smoke.sh http://localhost:8080
```

Do not set `ALLOW_DEV_OTP` unless you are testing sign-in locally.

## Optional: GitHub Actions deploys

`.github/workflows/cloud-run.yml` is **disabled until you enable it.** It runs only when you start it by hand, and never on push. To enable it:

1. Create a Workload Identity pool and provider for GitHub, and a deploy service account with the roles `run.admin`, `iam.serviceAccountUser`, `cloudbuild.builds.editor` and `artifactregistry.writer`. Restrict the provider to this repository.
2. Add these **repository variables** (not secrets): `CLOUD_RUN_DEPLOY_ENABLED=true`, `GCP_PROJECT_ID`, `GCP_WORKLOAD_IDENTITY_PROVIDER`, `GCP_DEPLOY_SERVICE_ACCOUNT`.
3. Run the **Deploy to Cloud Run** workflow from the Actions tab.

The workflow keeps the secrets and environment variables you set in step 5, so re-running it does not remove them.

## Rollback

Render has not been removed, so rolling back needs no rebuild.

1. **Send traffic back to Render.** Remove the Cloud Run domain mappings:
   ```bash
   gcloud beta run domain-mappings delete --domain solobiz.dev --region "$REGION"
   gcloud beta run domain-mappings delete --domain www.solobiz.dev --region "$REGION"
   ```
   Then point DNS back at Render's records.
2. **Restore the Flutterwave webhook** to the Render URL.
3. **Roll back a bad Cloud Run revision** without changing DNS:
   ```bash
   gcloud run revisions list --service solobiz --region "$REGION"
   gcloud run services update-traffic solobiz --region "$REGION" --to-revisions=REVISION_NAME=100
   ```

The database is the same Neon database on both hosts, so no data is lost on rollback. If a later change adds a migration, check that the previous version still runs against the migrated schema before rolling back.
