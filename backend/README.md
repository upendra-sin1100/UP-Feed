---
title: Up Feed API
sdk: docker
app_port: 7860
---

# Up Feed API

This Docker Space runs the Up Feed FastAPI backend. It downloads the
`all-MiniLM-L6-v2` embedding model while building the image and runs the API on
port 7860 as a non-root user.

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
| `DATABASE_URL` | Secret; optional PostgreSQL connection string |
| `CORS_ALLOWED_ORIGINS` | Variable; comma-separated frontend origins |

Set `CORS_ALLOWED_ORIGINS` to the frontend origins that need API access, for
example `https://up-feed.vercel.app,http://localhost:5173`. The production
frontend origin is always allowed by the backend; the current local development
origin is included in the default list.

## GitHub Actions deployment

Add a GitHub Actions **secret** named `HF_TOKEN` with write access to the Space,
and a repository **variable** named `HF_SPACE` containing
`username/space-name`. The workflow deploys `backend/` to that Space on pushes
to `main` that change files in `backend/`.

## URLs to update after deployment

The Space API URL is `https://<username>-<space-name>.hf.space`. Update:

- `VITE_API_URL` in the Vercel project settings to the Space API URL, then
  redeploy the frontend.
- `VITE_API_URL` in `frontend/.env` for local development, if desired.
- The GitHub Actions `UPFEED_API_URL` secret used by the scheduled pipeline
  workflow to the Space API URL.
- `CORS_ALLOWED_ORIGINS` in Space settings to include
  `https://up-feed.vercel.app` and any local frontend origin you use.

The frontend's Supabase Auth redirect URLs remain frontend URLs and do not need
to change when the API moves.
