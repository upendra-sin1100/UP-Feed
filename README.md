# UpFeed – AI-Powered News Aggregator

[![Live Demo](https://img.shields.io/badge/Live-Demo-brightgreen.svg)](https://up-feed.vercel.app/)

A full-stack news aggregation and reading app that pulls trending stories from Reddit, extracts & summarizes articles, and lets users save bookmarks to collections.

**Live deployment:** [https://up-feed.vercel.app/](https://up-feed.vercel.app/)

## Features

- 📰 **Multi-genre feed** – Tech, Science, AI/ML, World News with hot/trending/top sorting
- 🔍 **Search** – Find articles across Reddit with infinite scroll
- 💾 **Bookmarks & Collections** – Save articles to custom collections with color tags
- 🤖 **AI Summarization** – Extract article text and auto-summarize using NLTK
- 🎙️ **Text-to-Speech** – Listen to summaries and articles
- 📱 **Responsive UI** – Works on desktop and mobile, with an Android app built from the same React/Vite frontend
- 🌙 **Dark Mode** – Built-in theme toggle
- 🔐 **Private saved stories** – Supabase sign-in with account-owned bookmarks and collections

## Architecture

```
├── backend/                  # FastAPI server
│   ├── app/
│   │   ├── main.py          # API endpoints
│   │   ├── database.py       # Supabase client
│   │   └── models.py         # Pydantic models
│   ├── bookmarks.json        # Local backup storage
│   ├── collections.json      # Local backup storage
│   ├── requirements.txt      # Python dependencies
│   └── .env                  # Backend config
├── frontend/                 # React + Vite app
│   ├── src/
│   │   ├── App.jsx           # Main component
│   │   ├── App.css           # Styling
│   │   ├── lib/
│   │   │   └── supabase.js   # Supabase client initializer
│   │   ├── main.jsx          # Entry point
│   │   └── index.css         # Global styles
│   ├── package.json          # Node dependencies
│   ├── vite.config.js        # Vite config
│   └── .env                  # Frontend config
└── docker-compose.yml        # Docker setup
```

## Prerequisites

- **Node.js 20+** (frontend; use a current Node LTS)
- **Python 3.10+** (backend)
- **Supabase account** (required for sign-in and saved stories; news browsing works without it)

For the current database migrations and authentication setup, follow
[AUTH_SETUP.md](AUTH_SETUP.md). Private saved stories never fall back to shared JSON storage.

## Setup

### Backend

1. Create and activate a Python virtual environment:
   ```bash
   cd backend
   python -m venv venv
   venv\Scripts\activate  # Windows
   # or: source venv/bin/activate  # macOS/Linux
   ```

2. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```

3. Create `.env` file in `backend/` with:
   ```env
   VITE_SUPABASE_URL=https://your-project.supabase.co
   VITE_SUPABASE_PUBLISHABLE_KEY=your_publishable_key
   SUPABASE_URL=https://your-project.supabase.co
   DATABASE_URL=postgresql://user:password@host:5432/dbname
   ```

4. Download NLTK data:
   ```bash
   python -m nltk.downloader punkt stopwords
   ```

5. Run the server:
   ```bash
   uvicorn app.main:app --port 8000 --reload
   ```

### Frontend

1. Install dependencies:
   ```bash
   cd frontend
   npm install
   ```

2. Create `.env` file in `frontend/` with:
   ```env
   VITE_API_URL=https://upfeed.onrender.com
   VITE_SUPABASE_URL=https://your-project.supabase.co
   VITE_SUPABASE_PUBLISHABLE_KEY=your_publishable_key
   ```

3. Run dev server:
   ```bash
   npm run dev
   ```

4. Open http://localhost:5173 in your browser.

### Google sign-in

In Supabase Authentication settings, enable the Google provider and configure
its OAuth client credentials. Copy the callback URL shown in Supabase's Google
provider settings into the Google Cloud OAuth client's authorized redirect
URIs. Keep the Google client secret in Supabase; it is not a frontend setting.

Set the Supabase Site URL to `https://up-feed.vercel.app` and allow these
redirect URLs:

- `https://up-feed.vercel.app`
- `http://localhost:5173`
- `http://localhost:5173/?welcome=1` (email confirmation)

The app sends users back to the origin they signed in from. For other local
origins such as `http://127.0.0.1:5173`, add that origin to Supabase's Redirect
URLs as well. See [AUTH_SETUP.md](AUTH_SETUP.md) for email confirmation and
private saved-story setup.

## Environment Variables

All values shown below are example placeholders, not working credentials.
Store real credentials only in local ignored `.env` files or your hosting
provider's environment settings. Never commit them to Git.

### Backend (`backend/.env`)

| Variable | Description | Example |
|----------|-------------|----------|
| `NEWS_API_KEY` | NewsAPI key for article search (optional) | `abc123...` |
| `GROQ_API_KEY` | Groq API key for primary LLM calls | `your_groq_api_key` |
| `GROQ_FAST_MODEL` | Groq fast-tier model | `openai/gpt-oss-20b` |
| `GROQ_SMART_MODEL` | Groq smart-tier model | `openai/gpt-oss-120b` |
| `GEMINI_API_KEY` | Gemini API key for fallback LLM calls | `your_gemini_api_key` |
| `OPENROUTER_API_KEY` | OpenRouter API key for final LLM fallback | `your_openrouter_api_key` |
| `SUPABASE_URL` | Supabase project URL (primary) | `https://proj.supabase.co` |
| `SUPABASE_SERVICE_ROLE_KEY` | Backend-only Supabase service role key | `YOUR_SERVER_ONLY_KEY` |
| `SUPABASE_PUBLISHABLE_KEY` | Public key used to verify user sessions | `sb_publishable_...` |
| `DATABASE_URL` | PostgreSQL connection string (optional) | `postgresql://...` |
| `GOOGLE_FACTCHECK_API_KEY` | Google Fact Check Tools API key | `your_google_key` |
| `TAVILY_API_KEY` | Optional Tavily web-search key | `your_tavily_key` |
| `CRON_SECRET` | Secret required by `POST /run` | `use-a-long-random-secret` |
| `CRON_TIME_BUDGET_SECONDS` | Maximum `/run` duration | `120` |
| `CRON_INGEST_LIMIT` | Max articles to ingest per run | `25` |
| `CRON_CLASSIFY_LIMIT` | Max articles to classify per run | `10` |
| `CRON_FACTCHECK_LIMIT` | Max clusters to fact-check per run | `2` |
| `VAPID_PUBLIC_KEY` | Web Push application public key | `your_vapid_public_key` |
| `VAPID_PRIVATE_KEY` | Server-only Web Push private key (PEM) | `your_vapid_private_key` |
| `VAPID_SUBJECT` | Contact URI used for Web Push | `mailto:admin@example.com` |
| `FCM_SERVICE_ACCOUNT_JSON` | Secret Firebase service-account JSON used for Android push sending | Set the private JSON in the backend host only |

The Groq model settings default to GPT-OSS 20B (`fast`) and GPT-OSS 120B
(`smart`). Groq requests allow 4096 completion tokens for reasoning plus the
answer; the fast tier uses `reasoning_effort=low`. JSON requests retain
`response_format: {"type": "json_object"}`.

To test each LLM provider independently, set all three provider keys and run
`python smoke_test_llm.py` from the `backend/` directory.

Copy `backend/.env.example` to `backend/.env` and add real values there. Keep
the service-role and VAPID private keys on the backend only; never use a `VITE_`
prefix for them.

### Supabase migrations

Apply the numbered SQL files in `backend/migrations/` in order in the Supabase
SQL editor:

1. `001_user_saved_stories.sql` and `002_saved_story_updates.sql` — saved-story
   accounts and collections.
2. `003_ingested_articles.sql` — article storage and clustering.
3. `004_article_classification.sql` — article categories and summaries.
4. `005_factcheck_cache.sql` — cached fact-check verdicts.
5. `006_user_interests.sql` — per-user interests, RLS, and feed ranking.
6. `007_notification_copy.sql` — validated push title/body columns.
7. `008_web_push.sql` — RLS-protected subscriptions and atomic daily limits.
8. `017_native_push_devices.sql` — RLS-protected Android FCM device tokens, applied after migrations 001–016.

### News ingestion

Apply `backend/migrations/003_ingested_articles.sql` in the Supabase SQL editor,
set the backend-only `SUPABASE_SERVICE_ROLE_KEY` in `backend/.env`, install
`backend/requirements.txt`, then run `python -m app.ingest` from `backend/`.
The ingester fetches the configured NewsAPI and GNews feeds when their keys are
set, plus the existing BBC and Guardian RSS feeds. It uses deterministic,
384-dimensional NumPy hashing vectors to cluster similar headlines without
downloading a model or installing PyTorch.
The stored `text` field is limited to the description/snippet supplied by those
feeds; it does not scrape full publisher articles. The service-role key must
never be exposed in a `VITE_` variable.

After ingestion, ensure migrations 004–008 have been applied in numbered
order. Migration 007 adds the notification-copy columns used by the
classifier. Run `python -m app.classify` from `backend/` to classify
unclassified rows. Classification runs one JSON-mode `fast` LLM call per
article, waits between calls, retries invalid output once, and leaves failed
rows unclassified so a later run can retry them. It validates notification
titles (maximum 60 characters) and bodies (maximum 100 characters), generated
only from the publisher headline and description.

For fact-checking, apply `backend/migrations/005_factcheck_cache.sql`, set
`GOOGLE_FACTCHECK_API_KEY` in `backend/.env`, and optionally set
`TAVILY_API_KEY` to prefer Tavily over DuckDuckGo. Maintain trusted domains,
independent-source groups, and the untrusted list in
`backend/app/domain_reliability.json`. `check_claim` only processes articles
with a `cluster_id` and `sort` (or `feed_sort`) set to `top` or `trending`, and
caches validated results by article hash.

For cron automation, set a long random `CRON_SECRET` in `backend/.env` and
deploy with migrations 003–008 applied (and 001–002 for saved-story accounts).
`POST /run` requires the
`X-Cron-Token` header, runs ingest → classify → fact-check, and returns per-stage
counts, then sends eligible push notifications for articles newly classified
in that run. It never pushes disputed articles; unverified articles require
the user's opt-in. The database atomically caps deliveries at three articles
per user per UTC day. Defaults are a 120-second time budget and limits of 25 ingested, 10
classified, and 2 fact-checked articles; override with `CRON_TIME_BUDGET_SECONDS`,
`CRON_INGEST_LIMIT`, `CRON_CLASSIFY_LIMIT`, and `CRON_FACTCHECK_LIMIT`.
Fact-check candidates are recent (last 24 hours), classified clusters; clusters
with multiple articles are ranked as top, and single-article clusters as
trending. `GET /articles?page=1&limit=20` returns classified articles with their
summary, tags, and verdict.

Point an existing scheduler at your deployed backend with a POST request and
the secret header, for example:

```sh
curl --fail-with-body --request POST "$UPFEED_API_URL/run" \
  --header "X-Cron-Token: $CRON_SECRET"
```

The GitHub Actions **Hourly UpFeed Render Pipeline** calls
`https://upfeed.onrender.com/health` and then posts to `/run`. Set the Actions
secret `CRON_SECRET` to the same value configured on the Render backend. The
Render URL is configured in the workflow, so the `UPFEED_API_URL` GitHub secret
is no longer used.

### Frontend (`frontend/.env`)

| Variable | Description | Example |
|----------|-------------|----------|
| `VITE_API_URL` | Deployed Render backend API URL; do not set to localhost | `https://upfeed.onrender.com` |
| `VITE_SUPABASE_URL` | Supabase project URL | `https://proj.supabase.co` |
| `VITE_SUPABASE_PUBLISHABLE_KEY` | Supabase anon key | `sb_publishable_...` |
| `VITE_VAPID_PUBLIC_KEY` | Same public VAPID key as the backend setting | `your_vapid_public_key` |

Use the same VAPID public key in `VAPID_PUBLIC_KEY` and
`VITE_VAPID_PUBLIC_KEY`. The browser's **Enable notifications** button requests
permission, registers `frontend/public/service-worker.js`, and saves the
subscription to the signed-in user's row. Notification clicks open the
publisher article.

### Android app (Capacitor)

Capacitor 8 and the Android platform are initialized. Use Node 20+ and Android
Studio with its Android SDK installed. Set `VITE_API_URL` to the deployed
Render backend before building the app.

1. Register a Firebase Android app with package ID `com.upendra.upfeed`, enable
   Firebase Cloud Messaging, and place its client config at
   `frontend/android/app/google-services.json`. Git ignores this local file.
2. Apply migration
   [`backend/migrations/017_native_push_devices.sql`](backend/migrations/017_native_push_devices.sql)
   after migrations 001–016. It creates an FCM device-token table protected by
   per-user RLS.
3. Set the backend secret `FCM_SERVICE_ACCOUNT_JSON` to the Firebase service
   account JSON with permission to send Firebase Cloud Messaging messages.
   Never commit the JSON or expose it in a `VITE_` variable. Website Web Push
   continues to use VAPID.
4. Allow `com.upendra.upfeed://login-callback` in Supabase Auth redirect URLs
   for native Google sign-in and email confirmation. If overriding
   `CORS_ALLOWED_ORIGINS`, include `https://localhost` and
   `capacitor://localhost`.
5. From `frontend/`, run `npm install`, `npm run android:sync`, then
   `npm run android:open`. `android:sync` builds the website and syncs assets
   and plugins to Android. No React Router is used; the app keeps the root
   route, and Capacitor handles native authentication deep links.

### Build the Android app

Prerequisites: **Node.js 20+**, **JDK 21**, and **Android Studio** (with Android SDK + Build-Tools + Platform matching `frontend/android/variables.gradle`). Set Android Studio's **Gradle JDK** to JDK 21.

1. Ensure `frontend/.env` sets `VITE_API_URL=https://upfeed.onrender.com`.
2. Sync the web build into the Android project:
   ```bash
   cd frontend
   npm install
   npm run android:sync
   ```
3. Build a **debug APK** from `frontend/android/`:
   ```bash
   cd android
   ./gradlew assembleDebug   # Windows: gradlew.bat assembleDebug
   ```
   Output (local build file): `frontend/android/app/build/outputs/apk/debug/UpFeed-debug.apk` (the APK uses the UpFeed name).
   If `frontend/android/app/google-services.json` is absent, the Google Services plugin is skipped so the APK still builds (native push stays disabled until you add it).
4. Build a **signed release AAB**:
   - Generate an upload keystore (outside Git):
     ```bash
     keytool -genkeypair -v -keystore upload-keystore.jks -keyalg RSA -keysize 2048 -validity 10000 -alias upfeed
     ```
   - Copy `frontend/android/keystore.properties.example` to `frontend/android/keystore.properties` (git-ignored) and set `storeFile`, `storePassword`, `keyAlias`, and `keyPassword` (or set `ANDROID_KEYSTORE_PATH`, `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS`, `ANDROID_KEY_PASSWORD`).
   - Run:
     ```bash
     cd frontend/android
     ./gradlew bundleRelease   # Windows: gradlew.bat bundleRelease
     ```
   Output: `frontend/android/app/build/outputs/bundle/release/app-release.aab`.

#### Build a debug APK (Android Studio)

In Android Studio, open the project with `npm run android:open`, wait for Gradle
sync, then choose **Build → Build Bundle(s) / APK(s) → Build APK(s)**. Android
Studio reports the APK at
`frontend/android/app/build/outputs/apk/debug/UpFeed-debug.apk`.

#### Build a signed release AAB (Android Studio)

Choose **Build → Generate Signed Bundle / APK**, select **Android App Bundle**,
then select or create a keystore. Keep the keystore and passwords outside Git
and in secure backups. Select the `release` variant and finish the wizard. The
bundle is normally
`frontend/android/app/build/outputs/bundle/release/app-release.aab`.

No new frontend env variable is required for native push. Existing
`VITE_API_URL`, Supabase settings, and website-only `VITE_VAPID_PUBLIC_KEY`
remain in use; `FCM_SERVICE_ACCOUNT_JSON` is the only new backend env var.

### Local tests

From `backend/`, run `python -m unittest discover -s tests`. From `frontend/`,
run `npm run lint` and `npm run build`. To check provider credentials, run
`python smoke_test_llm.py` from `backend/`.

## API Endpoints

### News
- `GET /api/news/{genre}?limit=15&sort=hot&after=cursor` – Fetch feed by genre
- `GET /api/search?q=query&limit=15&after=cursor` – Search Reddit

### Articles
- `POST /api/read` – Extract & summarize article from URL

### Bookmarks
- `GET /api/bookmarks?collection_id=123` – Get all/filtered bookmarks
- `POST /api/bookmarks` – Create bookmark
- `DELETE /api/bookmarks/{id}` – Delete bookmark

### Collections
- `GET /api/collections` – Get all collections
- `POST /api/collections` – Create collection
- `DELETE /api/collections/{id}` – Delete collection

### Preferences and notifications
- `GET /api/preferences` / `PUT /api/preferences` – Read or update the signed-in user's interests
- `POST /api/push-subscriptions` / `DELETE /api/push-subscriptions` – Manage the signed-in user's browser subscription

## Development

### Run backend in watch mode:
```bash
cd backend
uvicorn app.main:app --reload --port 8000
```

### Run frontend in dev mode:
```bash
cd frontend
npm run dev
```

### Build frontend for production:
```bash
cd frontend
npm run build
npm run preview
```

### Lint frontend code:
```bash
cd frontend
npm run lint
```

## Testing

Try the API with curl or Postman:
```bash
# Get tech news
curl http://localhost:8000/api/news/technology?limit=5

# Search for "AI"
curl http://localhost:8000/api/search?q=AI&limit=5

# Save an article
curl -X POST http://localhost:8000/api/bookmarks \
  -H 'Content-Type: application/json' \
  -d '{
    "title": "AI News",
    "url": "https://example.com/article",
    "image_url": "https://example.com/image.jpg"
  }'
```

## Technologies

**Backend:**
- FastAPI (web framework)
- Supabase (PostgreSQL + auth)
- NLTK (NLP/summarization)
- Newspaper3k (article extraction)
- PRAW (Reddit API)
- SQLAlchemy (ORM)

**Frontend:**
- React 19
- Vite (build tool)
- CSS3 (styling)
- Capacitor (mobile support)

## Deployment

### Docker
```bash
docker-compose up
```

### Manual
1. Deploy the backend to Render using `render.yaml`
2. Deploy frontend to Vercel, Netlify, or GitHub Pages
3. Update `.env` variables in production

## Contributing

Feel free to submit issues and PRs!
