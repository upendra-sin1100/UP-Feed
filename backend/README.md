---
title: Up Feed API
sdk: docker
app_port: 7860
---

# Up Feed API

This Docker image runs the Up Feed FastAPI backend on port 7860 as a non-root
user. Headline similarity uses deterministic 384-dimensional NumPy hashing
vectors; no model is downloaded and no PyTorch runtime is installed.

## Space variables and secrets

In the Space's **Settings → Variables and secrets**, copy the values already
configured for the Render backend. Do not put secret values in this repository.
Mark credentials and private keys as **Secrets**; use **Variables** for
non-sensitive configuration.

| Name | Type / use |
| --- | --- |
| `NEWS_API_KEY` | Secret; optional NewsAPI access (`NEWSAPI_KEY` is also accepted) |
| `GNEWS_KEY` | Secret; optional GNews access |
| `GROQ_API_KEY` | Secret; optional Groq access |
| `GROQ_FAST_MODEL` | Variable; fast model name |
| `GROQ_SMART_MODEL` | Variable; smart model name |
| `GEMINI_API_KEY` | Secret; optional Gemini access |
| `OPENROUTER_API_KEY` | Secret; optional OpenRouter access |
| `SUPABASE_URL` | Variable; Supabase project URL |
| `SUPABASE_SERVICE_ROLE_KEY` | Secret; backend database/ingestion access |
| `SUPABASE_PUBLISHABLE_KEY` | Variable; key used to verify user sessions |
| `GOOGLE_FACTCHECK_API_KEY` | Secret; optional Google Fact Check access |
| `TAVILY_API_KEY` | Secret; optional Tavily search access |
| `CRON_SECRET` | Secret; required to authorize `POST /run` |
| `CRON_TIME_BUDGET_SECONDS` | Variable; pipeline time budget |
| `CRON_INGEST_LIMIT` | Variable; ingestion limit |
| `CRON_CLASSIFY_LIMIT` | Variable; classification limit |
| `CRON_FACTCHECK_LIMIT` | Variable; fact-check limit |
| `CRON_INGEST_CATEGORIES` | Variable; optional ingestion category filter |
| `VAPID_PUBLIC_KEY` | Variable; push notification public key |
| `VAPID_PRIVATE_KEY` | Secret; push notification private key |
| `VAPID_SUBJECT` | Variable; push notification contact URI |
| `FCM_SERVICE_ACCOUNT_JSON` | Secret; Firebase service-account JSON for Android push delivery |
| `DATABASE_URL` | Secret; optional PostgreSQL connection string |
| `CORS_ALLOWED_ORIGINS` | Variable; comma-separated frontend origins |
| `ARTICLE_SIMILARITY_THRESHOLD` | Optional variable; defaults to `0.72` |

Set `CORS_ALLOWED_ORIGINS` to the frontend origins that need API access, for
example `https://up-feed.vercel.app,http://localhost:5173`. The production
frontend origin is always allowed by the backend; the current local development
origin is included in the default list.

## GitHub Actions deployment

Add a GitHub Actions **secret** named `HF_TOKEN` with write access to the Space,
and a repository **variable** named `HF_SPACE` containing
`username/space-name`. The Hugging Face workflow is manual-only; it does not
deploy when code is pushed.

## Reset embeddings from the previous model

Pause scheduled/manual ingestion, then run
[`migrations/014_hashing_embeddings_reset.sql`](migrations/014_hashing_embeddings_reset.sql)
in the Supabase SQL editor before deploying the hashing-vector backend. It
makes the embedding column nullable, clears only the old embedding values, and
makes the cluster RPC ignore null embeddings. It does not delete articles,
clusters, saved stories, or other data. Deploy the new backend and then resume
ingestion. The migration is safe to rerun. Migrations 001–013 do not need to be
rerun if they have already been applied.

No environment changes are required. `ARTICLE_SIMILARITY_THRESHOLD` is
optional; the default is tuned for the added headline-pair tests.

## URLs to update after deployment

The Space API URL is `https://<username>-<space-name>.hf.space`. Update:

- `VITE_API_URL` in the Vercel project settings to the Space API URL, then
  redeploy the frontend.
- `VITE_API_URL` in `frontend/.env` for local development, if desired.
- The GitHub Actions `UPFEED_API_URL` secret used by the scheduled pipeline
  workflow to the Space API URL.
- `CORS_ALLOWED_ORIGINS` in Space settings to include
  `https://up-feed.vercel.app` and any local frontend origin you use.

The backend also allows Capacitor's Android WebView origins
`https://localhost` and `capacitor://localhost`. If you override
`CORS_ALLOWED_ORIGINS`, these two origins are still appended by the app.

For Android FCM, apply
[`migrations/017_native_push_devices.sql`](migrations/017_native_push_devices.sql)
after migrations 001–016. Store the Firebase service-account JSON in the
backend host's `FCM_SERVICE_ACCOUNT_JSON` secret. Never commit this JSON or
place it in a frontend `VITE_` variable. The Android app's separate
`google-services.json` is client configuration, not the service-account key;
keep the local file under `frontend/android/app/` (Git ignores it).

The frontend's Supabase Auth redirect URLs remain frontend URLs and do not need
to change when the API moves.
