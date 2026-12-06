# Likarchive — Claude Code Instructions

## What this project is

A local Python/Playwright scraper that logs into LinkedIn, navigates to the user's saved posts page (`/my-items/saved-posts/`), paginates through the full list via infinite scroll, and stores extracted posts in a local SQLite database. Daily auto-sync via a scheduler. GCP Cloud Run deployment planned for a later phase.

On session start, also read LIKARCHIVE_RESTART.md for current state and next steps.

**Placeholders:** this repo is public and meant to be forkable, so docs and code use `<PROJECT_ID>`, `<PROJECT_NUMBER>`, `<REGION>` and `<GITHUB_REPO>` instead of real values. This copy's real values are in `CLAUDE.local.md` (gitignored, loaded automatically). Never commit real project IDs/numbers; put new ones there. `README.md` has the setup guide for a fresh copy.

## File structure

```
scraper.py           — Playwright scroll loop, DOM extraction, main entry point
save_session.py      — One-time manual login; saves browser_profile/ (debugging) + auth_state.json (runtime auth)
db.py                — SQLite schema, upsert logic, sync logging, FTS5, tag helpers
db_sync.py           — GCS download_db()/upload_db() — no-op locally, active only when K_SERVICE is set (Phase 5)
cloud_auth.py        — Secret Manager fetch_auth_state() — no-op locally, active only when K_SERVICE is set (Phase 5)
scheduler.py         — Daily cron wrapper around scraper.run_sync()
query.py             — CLI browser/search: recent posts, FTS search, author filter
tagger.py            — Claude API auto-tagger (claude-haiku-4-5-20251001); tag_posts() called automatically from scraper.py after a clean scrape
app.py               — Flask web UI — search, filter, browse saved posts (Phase 3)
clerk_auth.py        — Clerk require_auth Flask decorator, gates all /api/* routes (Phase 9)
templates/index.html — Single-page vanilla JS frontend served by app.py
bq_sink.py            — BigQuery mirror of liked_posts (push()), called from scraper.py's run_sync() after db_sync.upload_db() — feeds the RAG layer below (Phase 8, repurposed)
ai_rag/               — Hand-written RAG layer behind the GUI's "Ask Archive" panel (Phase 10)
  bq_embedding.py       — Builds the remote embedding model + liked_posts_embedding table; run manually (`python -m ai_rag.bq_embedding`), not wired into run_sync()
  bq_retrieval_query.py — vector_search_call(question, top_k) — VECTOR_SEARCH with an inline ML.GENERATE_EMBEDDING subquery, so callers only ever pass plain text
  api_ask.py            — stream_answer(client, question, history) — retrieves via the above, then streams a Claude Opus 5.5 answer (multi-turn, web-search fallback) as events; called from app.py's /api/ask (SSE)
requirements.txt     — Full deps, used by the scraper's Dockerfile (heavy, Chromium-inclusive)
requirements-ui.txt  — GUI-only deps subset, used by Dockerfile.ui (lightweight, Phase 9 follow-up)
Dockerfile           — Scraper image (Playwright/Chromium) — also what likarchive-scraper runs
Dockerfile.ui        — GUI-only image (python:3.11-slim, no browser) — what likarchive-ui runs
.env.example         — Copy to .env and fill in credentials
CLAUDE.md            — This file
NOTES.md             — Current state, known issues, next steps
```

## Running locally

```bash
pip install -r requirements.txt
playwright install chromium
cp .env.example .env          # fill in ANTHROPIC_API_KEY (and DB_PATH if needed)
python save_session.py        # one-time: log in manually, saves browser_profile/ + auth_state.json
python scraper.py             # one-off sync (skip save_session.py if auth_state.json exists)
python scheduler.py           # daily auto-sync (runs immediately, then 08:00 daily)
```

## Environment variables (.env)

| Variable            | Default             | Description                                                                          |
| ------------------- | ------------------- | ------------------------------------------------------------------------------------ |
| `LINKEDIN_EMAIL`    | —                   | LinkedIn login email — stored for reference; not read by code (login is manual)      |
| `LINKEDIN_PASSWORD` | —                   | LinkedIn password — stored for reference; not read by code (login is manual)         |
| `DB_PATH`           | `linkedin_likes.db` | SQLite file path                                                                     |
| `HEADLESS`          | `false`             | Set `true` for headless Chromium (default headful for debugging)                     |
| `SCROLL_PAUSE_MS`   | `2000`              | Pause between scrolls in ms                                                          |
| `MAX_POSTS`         | `0`                 | Cap per sync run — 0 = unlimited                                                     |
| `MAX_CONSECUTIVE_SKIPPED` | `40`          | Stop scrolling once this many already-known, unchanged posts show up in a row (saved posts come back newest-first, so this means "reached previously-synced content"). Set `0` to disable and fall back to scrollHeight-staleness-only stopping, for a deliberate full re-scan of the backlog. |
| `BROWSER_PROFILE`   | `browser_profile`   | Playwright persistent profile dir — headed local debugging only, not read at runtime |
| `STATE_PATH`        | `auth_state.json`   | Portable Playwright `storage_state()` export — what `scraper.py` actually loads      |
| `ANTHROPIC_API_KEY` | —                   | Claude API key — required for `tagger.py`'s `tag_posts()`. Called from `scraper.py`'s `run_sync()` on every checkpoint in Cloud Run (tags incrementally as new posts are found, so a later timeout doesn't lose tagging progress) and again as a final catch-all after a clean scrape. Locally from `.env`; in Cloud Run, mounted from the `anthropic-api-key` Secret Manager secret via `--set-secrets` (native Cloud Run mechanism — no custom fetch code needed, unlike `auth_state.json`) |
| `K_SERVICE`         | —                   | Set automatically by Cloud Run — presence toggles the `db_sync.py`/`cloud_auth.py` calls in `run_sync()`. Never set locally. |
| `GCP_PROJECT`       | —                   | GCP project ID — required by `cloud_auth.py` when `K_SERVICE` is set (Phase 5)       |
| `GCS_BUCKET`        | `likarchive-db`     | GCS bucket for SQLite persistence (Phase 5)                                          |
| `AUTH_STATE_SECRET` | `linkedin-auth-state` | Secret Manager secret name holding `auth_state.json` (Phase 5)                     |
| `GCP_PROJECT`       | —                   | Also read by `bq_sink.py` and `ai_rag/bq_embedding.py`/`bq_retrieval_query.py` (Phase 8/10) — same var as above, just a second set of call sites |
| `BQ_DATASET`        | `likarchive`        | BigQuery dataset for `bq_sink.py`'s mirror table and the RAG embedding table (Phase 8/10) |
| `BQ_LOCATION`       | `europe-west2`      | Region of the BigQuery dataset and connection (Phase 10) |
| `BQ_CONNECTION_ID`  | `likarchive_vertex_conn` | BigQuery connection id. `ai_rag/bq_embedding.py` builds `CONNECTION` as `<GCP_PROJECT>.<BQ_LOCATION>.<BQ_CONNECTION_ID>` unless `CONNECTION` is set whole (Phase 10) |
| `CLERK_AUTHORIZED_PARTIES` | `http://localhost:5000` | Comma-separated origins Clerk accepts sign-ins from. Set on the Cloud Run service to include its URL, or sign-in fails there |
| `ENDPOINT`          | `text-embedding-005` | Vertex embedding model endpoint (Phase 10)                                           |
| `EMBEDDING_MODEL`   | `linkedinposts_text_embedding` | Name of the remote BigQuery ML model `ai_rag/bq_embedding.py` creates/uses (Phase 10) |

## Database schema

**liked_posts**

- `post_url` TEXT UNIQUE — primary key, direct LinkedIn post URL (activity URN)
- `author_name` TEXT
- `author_profile` TEXT — URL to author's LinkedIn profile
- `post_text` TEXT — full post body
- `post_timestamp` TEXT — relative timestamp as scraped (e.g. "3w", "2d")
- `post_date` TEXT — approximate ISO date reconstructed from `post_timestamp` + `scraped_at`; used for date-range filtering in the GUI
- `text_hash` TEXT — MD5 of post_text, used for change detection on upsert
- `scraped_at` TEXT — ISO timestamp of first insert
- `last_updated` TEXT — ISO timestamp of last overwrite (hash changed)

**sync_log**

- One row per sync run: start/end time, posts seen/new/updated/skipped, status, error

**posts_fts** (FTS5 virtual table, content-backed on `liked_posts`)

- Columns: `post_url` (UNINDEXED), `author_name`, `post_text`
- Rebuilt automatically via `INSERT INTO posts_fts(posts_fts) VALUES('rebuild')` in `init_db()`
- Kept in sync on every upsert — delete+reinsert on update, insert on new row

**tags**

- `id` INTEGER PRIMARY KEY, `name` TEXT UNIQUE — normalised tag vocabulary

**post_tags**

- `post_url` → `liked_posts.post_url`, `tag_id` → `tags.id` — many-to-many join table

## Key design decisions

- **Auth**: manual login once via `save_session.py`, which writes two things — a persistent browser profile (`browser_profile/`, for headed local debugging) and a portable Playwright `storage_state()` JSON export (`auth_state.json`). `scraper.py` loads `auth_state.json` at runtime via `STATE_PATH` — no credentials are read by any code. The persistent profile is NOT used at runtime: Chromium encrypts its cookies with an OS-level key (macOS Keychain / Linux libsecret), so a profile created on macOS does not decrypt inside a Linux container (confirmed via Docker testing — LinkedIn silently redirected to the login page). `storage_state()` sidesteps this because Playwright manages the encoding itself rather than delegating to the OS, which is why it's the artifact that travels into Docker/Cloud Run. Re-run `save_session.py` if the session expires. Credentials are stored in `.env` for personal reference only.
- **Session-expiry visibility**: when `auth_state.json` expires, LinkedIn redirects `/my-items/saved-posts/` to `/login`, `/authwall`, or `/checkpoint`. `scrape_saves()` in `scraper.py` checks `page.url` against `AUTH_FAILURE_MARKERS` right after navigation and raises immediately if matched — without this check, a dead session silently produces `posts_seen=0` and a `status='success'` sync_log row, indistinguishable from "no new saved posts today." The raised error propagates to `finish_sync_log()` as `status='error'` with a message telling you to re-run `save_session.py` (and, in Cloud Run, push a new Secret Manager version). `app.py` exposes `/api/sync_status` (latest `sync_log` row), and `templates/index.html` shows a red banner with that message on page load if the last sync errored. **What's still manual**: re-authenticating itself (2FA/CAPTCHA means it can't be scripted); this only gets you *notified* quickly. For Cloud Run, the daily Cloud Scheduler job failing is also visible in Cloud Logging/Cloud Scheduler's own run history — a Cloud Monitoring alert policy on repeated Cloud Run failures would close the last gap (push notification instead of having to check the GUI or logs); not yet built, candidate for Phase 7.
- **Deduplication**: `post_url` is the primary key. On each sync, post text is MD5-hashed and compared — insert if new, overwrite if hash differs, skip if identical.
- **Scroll**: height-based stale detection — stops after 4 consecutive scrolls with no DOM height change.
- **Python version**: use `Optional[str]` / `Optional[dict]` (typing module) not `str | None` — target is Python 3.9 compatibility on Mac.

## Confirmed working selectors (as of 2026-06-25)

Selectors were updated after LinkedIn changed their DOM structure. Author name no longer uses `aria-hidden`; timestamp span is now a plain direct child of the paragraph. Company page posts use `/company/` in the profile URL instead of `/in/`.

| Target         | Selector                                                                                                    |
| -------------- | ----------------------------------------------------------------------------------------------------------- |
| Card container | `[data-chameleon-result-urn*="urn:li:activity"]`                                                            |
| Post URL       | `a[href*="/feed/update/"][data-test-app-aware-link]`                                                        |
| Author name    | `span[dir="ltr"]` inside `.entity-result__content-actor a[href*="/in/"], a[href*="/company/"]`              |
| Author profile | `.entity-result__content-actor a[href*="/in/"], .entity-result__content-actor a[href*="/company/"]`         |
| Post text      | `p.entity-result__content-summary--3-lines`                                                                 |
| Timestamp      | `p.t-black--light.t-12 > span` (direct child; falls back to `p.t-black--light > span`)                     |

## Querying the database

```bash
# Recent posts
sqlite3 linkedin_likes.db "SELECT author_name, post_timestamp, substr(post_text,1,80) FROM liked_posts ORDER BY scraped_at DESC LIMIT 10;"

# Sync history
sqlite3 -column -header linkedin_likes.db "SELECT id, started_at, status, posts_seen, posts_new FROM sync_log ORDER BY id DESC LIMIT 5;"

# FTS search
sqlite3 linkedin_likes.db "SELECT lp.author_name, substr(lp.post_text,1,100) FROM posts_fts JOIN liked_posts lp ON posts_fts.rowid=lp.id WHERE posts_fts MATCH 'leadership' ORDER BY rank LIMIT 10;"

# Tags and post counts
sqlite3 -column -header linkedin_likes.db "SELECT t.name, COUNT(*) n FROM tags t JOIN post_tags pt ON t.id=pt.tag_id GROUP BY t.name ORDER BY n DESC;"

# Posts with all their tags
sqlite3 -column -header linkedin_likes.db "SELECT lp.author_name, substr(lp.post_text,1,60), GROUP_CONCAT(t.name,', ') tags FROM liked_posts lp JOIN post_tags pt ON lp.post_url=pt.post_url JOIN tags t ON pt.tag_id=t.id GROUP BY lp.post_url LIMIT 10;"
```

Use `query.py` for interactive browsing — it wraps the FTS and author filter queries with formatted output.

## Roadmap

### Phase 1 — Local core (complete)

- [x] Fix DOM selectors for `/my-items/saved-posts/`
- [x] Remove debug `page_dump.html` write — selectors confirmed
- [x] Rename `scrape_likes` → `scrape_saves` for clarity
- [x] Simple read UI — `query.py` CLI (browse, FTS search, author filter)
- [x] Full-text search — SQLite FTS5 virtual table (`posts_fts`)
- [x] Claude API integration — `tagger.py` auto-tags posts via `claude-haiku-4-5-20251001`

### Phase 2 — Local test sync (complete)

- [x] Set `MAX_POSTS=100` in `.env` and run `python scraper.py`
- [x] Full archive (`MAX_POSTS=0`) deferred to Phase 6 staging on Cloud Run
- [x] Verify row count via `query.py` and spot-check a few posts after completion

### Phase 3 — GUI (complete)

- [x] Build `app.py` — Flask web UI serving the local SQLite DB
  - Single-page interface, no auth needed (local only at this stage)
  - Stack: Flask backend + vanilla JS frontend (no build step, keep it simple)
- [x] Post list view
  - Paginated card layout — author name, `post_date` (absolute `YYYY-MM-DD`, since `post_mvp`, 2026-08-09 — previously showed the relative LinkedIn timestamp like "3w"), post text truncated to ~3 lines, tags
  - Each card links out to the original LinkedIn post (direct URL)
  - Click to expand full post text inline; default sort by most-recent LinkedIn post date
- [x] Filters (sidebar or top bar)
  - Filter by tag — multi-select, populated from `tags` table via `tagger.py`
  - Filter by author name — dropdown populated from distinct `author_name` values
  - Filter by date range — native `<input type="date">` calendar pickers (From/To) against `post_date`, `date_to` inclusive (since `post_mvp`, 2026-08-09 — previously "Month Year" `<select>` dropdowns)
  - Filters combine with AND logic; reset button to clear all
- [x] Full-text search
  - Search box hits the existing FTS5 `posts_fts` virtual table (300ms debounce)
  - Results ranked by relevance (SQLite FTS5 `rank` column)
  - Compatible with active filters — search within current filtered set
- [x] Run and test locally: `python app.py` → http://localhost:5000

### Phase 4 — Containerisation (complete)

- [x] Write `Dockerfile`
  - Base image: `mcr.microsoft.com/playwright/python:v1.44.0-jammy` (deviation from originally planned `python:3.11-slim` — ships Python 3.11 + Playwright + Chromium prebuilt on Ubuntu Jammy, `playwright install-deps` fails on Debian Trixie)
  - `HEADLESS=true` default env var — no display in Cloud Run
  - Scraper entrypoint (default `CMD`): `python scraper.py`
  - GUI: override `CMD` with `gunicorn --bind 0.0.0.0:8080 app:app` at `docker run` / Cloud Run
- [x] Write `.dockerignore` — excludes `.env`, `*.db`, `browser_profile/`, `auth_state.json`, `__pycache__`, `.git`, docs
- [x] Build and test locally
  - `docker build -t likarchive .` — succeeds
  - GUI container (`gunicorn` + mounted `/data` volume) verified end-to-end: real posts/tags/pagination served correctly at `localhost:8080`
  - Scraper container: initial attempt with the persistent `browser_profile/` (copied in from macOS) failed — LinkedIn redirected to login, because Chromium's OS-level cookie encryption (macOS Keychain) doesn't decrypt on Linux. Fixed by switching runtime auth to Playwright `storage_state()` (`auth_state.json`), which Playwright encodes itself rather than delegating to the OS. See `save_session.py` / `scraper.py` / `STATE_PATH`.
  - Re-verified with `auth_state.json`: scraper container reached the real saved-posts page, extracted real cards, wrote to the mounted DB (`seen=3, new=0, skipped=3` on a `MAX_POSTS=3` capped run against already-archived posts). Confirmed working end-to-end.

### Phase 5 — GCP infrastructure (complete)

**Note — plan updated from the original roadmap:** `LINKEDIN_EMAIL`/`LINKEDIN_PASSWORD` are not read by any code (login is manual only via `save_session.py`), so they don't need a Secret Manager entry — storing them there would protect nothing that's actually load-bearing. The artifact that actually needs protecting is `auth_state.json` — a live LinkedIn session (Playwright `storage_state()` export). Treat it as a bearer token, not a password.

**Project**: reusing existing GCP project `<PROJECT_ID>` (not a fresh dedicated project — a deliberate choice to avoid extra setup). Region: `europe-west2` throughout, per the original roadmap.

- [x] `db_sync.py` — `download_db()`/`upload_db()` via `google-cloud-storage`, wired into `run_sync()` in `scraper.py` (gated on `K_SERVICE` being set — no-op locally)
- [x] `cloud_auth.py` — `fetch_auth_state()` via `google-cloud-secret-manager`, wired into `run_sync()` the same way
- [x] GCP project setup
  - APIs enabled: `run.googleapis.com`, `cloudscheduler.googleapis.com`, `secretmanager.googleapis.com`, `artifactregistry.googleapis.com`, `storage.googleapis.com`
  - Service account created: `likarchive-sa@<PROJECT_ID>.iam.gserviceaccount.com`
  - **Billing gotcha hit during setup**: the project's linked billing account was closed (`OPEN: False`) — had to be reactivated in the console (payment method re-verification) before any API could be enabled. After reactivation, `gcloud billing projects link` then failed with `FAILED_PRECONDITION: Cloud billing quota exceeded` — this was a red herring: reactivating the account had already auto-restored its pre-existing link to this project (`gcloud billing projects describe` confirmed `billingEnabled: true`), so the "link" call was attempting a redundant new link. If this ever recurs (e.g. spinning up a genuinely new project), check `gcloud billing projects describe <PROJECT_ID>` before assuming the quota error means real work is needed.
- [x] Secret Manager
  - Secret `linkedin-auth-state` created, version 1 = the working `auth_state.json` as of 2026-07-23
  - `likarchive-sa` granted `roles/secretmanager.secretAccessor` scoped to this secret only
  - **Re-auth procedure (manual, no way around this):** when the LinkedIn session in `auth_state.json` expires, run `save_session.py` locally again, then push the new file as a fresh secret version: `gcloud secrets versions add linkedin-auth-state --data-file=auth_state.json`. Cloud Run has no display, so this step can't happen in the cloud — it always requires a local interactive login.
- [x] Cloud Storage — persistent SQLite volume
  - Bucket `gs://likarchive-db` created in `europe-west2`, uniform bucket-level access
  - `likarchive-sa` granted `roles/storage.objectAdmin` scoped to this bucket only
  - `db_sync.py` already implements download-at-start / upload-at-end
  - **Note**: simplest persistence approach; alternative is Cloud SQL (Postgres) but adds cost/complexity for a personal tool

### Phase 6 — Cloud Run deployment + staging (complete)

Live resources (region `europe-west2`, project `<PROJECT_ID>`):
- Image: `<REGION>-docker.pkg.dev/<PROJECT_ID>/likarchive/likarchive:latest`
- Scraper: Cloud Run **Job** `likarchive-scraper` — trigger with `gcloud run jobs execute likarchive-scraper --region europe-west2`
- GUI: Cloud Run **Service** `likarchive-ui` — `https://likarchive-ui-<PROJECT_NUMBER>.<REGION>.run.app`

**Four real bugs surfaced during this deploy, all fixed — worth reading before touching this again:**

1. **Image architecture**: built on Apple Silicon, images default to `arm64`; Cloud Run requires `linux/amd64`. Fails as `exec format error` at container start, not at build or push time. Always build with `docker build --platform linux/amd64 ...` for anything headed to Cloud Run.
2. **Dockerfile `COPY` drift**: the explicit file list (`COPY scraper.py db.py ... ./`) wasn't updated when `db_sync.py`/`cloud_auth.py` were added in Phase 5 — `ModuleNotFoundError` at runtime, invisible at build time since nothing checks the copied set against what the code imports. Fixed; watch for this again if new top-level modules are added.
3. **Cloud Run Service vs. Job**: `scraper.py` is a one-shot script with no HTTP listener. `gcloud run deploy` (Services) requires the container to bind `$PORT` and pass a startup TCP probe — the scraper can never satisfy that, no matter the timeout. It has to be a Cloud Run **Job** (`gcloud run jobs create`/`execute`), which runs to completion and exits normally. The GUI (gunicorn, binds a port) is correctly a Service. Corollary: `K_SERVICE` is a Services-only env var; Jobs set `CLOUD_RUN_JOB` instead — `scraper.py`'s cloud-detection now checks both.
4. **`/data` doesn't exist in Cloud Run**: `DB_PATH`/`STATE_PATH` defaulted to `/data/...` per the Dockerfile, which assumes a bind-mounted volume (`docker run -v host:/data`) — fine locally, but Cloud Run has no such mount, so `/data` is simply a missing directory and `sqlite3.connect()`/file writes fail with `unable to open database file`. Both the Job and the Service now explicitly override `DB_PATH=/tmp/linkedin_likes.db` (Job also overrides `STATE_PATH=/tmp/auth_state.json`) via `--set-env-vars`/`--update-env-vars` — `/tmp` always exists and is writable in Cloud Run. The Dockerfile's own `/data` defaults are left as-is; they're still correct for local `docker run` testing with an explicit volume.

- [x] Push image to Artifact Registry — repo `likarchive` created, image pushed
- [x] Deploy scraper as a Cloud Run **Job** (not a Service — see above): `likarchive-sa`, 2Gi memory, 900s task-timeout, `GCP_PROJECT`/`GCS_BUCKET`/`AUTH_STATE_SECRET`/`DB_PATH`/`STATE_PATH` env vars
- [x] Deploy GUI as a Cloud Run Service: `likarchive-sa`, 512Mi memory, public (`--allow-unauthenticated`), `GCP_PROJECT`/`GCS_BUCKET`/`DB_PATH` env vars, `--command gunicorn --args="--bind","0.0.0.0:8080","app:app"`
  - `--min-instances=1` not yet set — GUI will cold-start on the first request after idling; revisit if that latency matters
- [x] Capped staging test (not the full `MAX_POSTS=0` archive — deliberately small first, per established practice for anything touching the live LinkedIn account): `gcloud run jobs execute likarchive-scraper --update-env-vars=MAX_POSTS=5 --wait` — 5 real posts scraped, uploaded to `gs://likarchive-db`, confirmed served correctly by the GUI after a forced revision refresh
- [x] Full-archive sync (`MAX_POSTS=0`) — plateaued at 483 posts (2026-08-05), root-caused and fixed on `post_mvp` (2026-08-09/12, see below); daily incremental syncs now complete normally. Grew steadily across runs (5 → 285 → 483) via checkpointing, but the next three consecutive full-hour runs all landed on **exactly 0 new posts** each time — confirmed via logs (`[NEW` count = 0, `[SKIPPED` count in the hundreds each run). This is not a resource problem: bumped memory 2Gi→4Gi (fixed an earlier Chromium crash, didn't move this number) and CPU 1→2 vCPU (also no effect) with zero change to the plateau. Most likely a LinkedIn-side soft limit on infinite-scroll depth within one continuous session — `document.body.scrollHeight` apparently still fluctuates enough (ads/sidebar/other page elements) to keep resetting the stale-scroll counter without the post *list* actually advancing, so the loop burns the full hour instead of correctly detecting "nothing new is coming." 483 tagged, real posts is a solid working archive for now.
  - **Root-caused and fixed on `post_mvp` (2026-08-09/12).** This wasn't just wasted compute — it was silently breaking tagging too. `run_sync()` only called `tag_posts()` after `scrape_saves()` returned cleanly, and confirmed via `gcloud run jobs executions list` + log inspection, every scheduled run since Aug 5 was hitting this plateau and getting hard-killed by the task-timeout, which skips straight past that end-of-run call — so newly-scraped posts (e.g. two landed 2026-08-07) were never getting tagged. Fixed with two changes in `scraper.py`: (1) `scrape_saves()` now also stops early once `MAX_CONSECUTIVE_SKIPPED` (default 40) already-known posts show up in a row — since saved posts come back newest-first, a long run of unchanged duplicates means it's reached previously-synced content, which the scrollHeight check alone often missed; (2) tagging now also happens on every `checkpoint()` call (incrementally, as new posts are found), not just at the very end, so a run that's still killed for a legitimate reason no longer loses tagging progress either. **Confirmed in production 2026-08-12**: post-fix runs complete in ~1m15s (vs. the ~1h timeout every time before), with the log line `[scraper] 40 already-known posts in a row — reached previously-synced content. Stopping.`
  - **Second, previously-invisible bug surfaced once tagging actually ran in Cloud Run for the first time**: `401 invalid x-api-key` from the Anthropic API on every checkpoint-tagging attempt. Cause: the `anthropic-api-key` Secret Manager value had been stored with literal surrounding double-quote characters (`"sk-ant-...=="`) — an artifact of `.env` storing the key as `ANTHROPIC_API_KEY="sk-ant-..."` (quotes and all), which `python-dotenv` strips automatically on load, masking the problem for every *local* run (including the Aug 5 one-off catch-up pass that originally tagged the 483-post backlog). Cloud Run's `--set-secrets` mounts the secret's raw bytes directly with no such parsing, so the container's env var literally included the quote characters. Fixed by pushing a corrected secret version (`gcloud secrets versions add anthropic-api-key`) with the quotes stripped; verified via `gcloud secrets versions access` before and after. **Lesson**: any future secret pushed from a `.env`-style value needs the surrounding quotes stripped first — `.env` parsing conventions and Secret Manager's raw-bytes mounting are not the same contract, and this had never been caught because Cloud Run tagging had never previously run for real (see plateau fix above).

**Full-archive backfill surfaced four more real bugs, all fixed — this is the reliability hardening pass, separate from the four deploy bugs above:**

5. **A single run can't necessarily finish the whole backlog.** First attempt hit the 900s task-timeout partway through; bumped to 3600s (1h, Cloud Run Jobs support up to 24h). Even at 1h, a full backfill on a large backlog may take multiple runs — see the checkpointing fix below for why that's fine. Bumped again to 7200s (2h) on 2026-08-07 after a run timed out at 1h; kept modest rather than jumping to the 24h max, since the backfill-plateau runs (see below) already burn a full hour doing nothing useful, and a much bigger ceiling would let a stuck run burn proportionally more compute before failing.
6. **Cloud Run's task-timeout is a hard kill, not a catchable exception** — `finally` blocks never run, so the original design (upload the DB once, at the very end of `run_sync()`) meant a run that timed out lost **100% of its progress**, every time, confirmed when a run that visibly scraped 200+ posts left the bucket completely unchanged. Fixed: `scrape_saves()` now takes an optional `checkpoint` callback (wired to `upload_db()` when in Cloud Run) and calls it after every scroll-batch commit, not just at the end. This also means a full backfill no longer needs one giant successful run — each run, even one that fails partway, permanently banks its progress, so just re-running enough times converges on the full backlog.
7. **Counts silently zeroed out on any mid-scrape exception.** `run_sync()` assigned `counts = scrape_saves(...)`; if the function raised before returning, the outer `counts` was never updated, so `sync_log` recorded `error, posts_seen=0` even when hundreds of posts had genuinely been saved. Fixed: `scrape_saves()` now takes `counts` as a parameter and mutates it in place, so partial progress is visible regardless of how the call ends.
8. **Failures never made the process exit non-zero.** `run_sync()` caught every exception, logged it, and returned normally — Cloud Run saw exit code 0 (success) even on a real failure, which would have silently defeated the Phase 7 Monitoring alert (built on execution failures) before it's even built. Fixed: the exception handler now re-raises after cleanup, so an uncaught exception produces Python's normal non-zero exit in Cloud Run, while `scheduler.py`'s `job()` (which already catches `Exception` around `run_sync()` for its own daily-retry loop) is unaffected.
- Also made per-card extraction resilient: a single stale DOM handle (LinkedIn virtualizes the list on long scrolls) no longer aborts the whole run — one bad card is now skipped and logged, not fatal.
- Observed failure modes while converging on the full backlog, for reference: task-timeout (fixed by raising the limit), a Playwright `ElementHandle` timeout on a stale card (fixed by per-card try/except), a Chromium `Target crashed` (fixed by bumping Job memory 2Gi → 4Gi — classic renderer OOM signature on a very long-lived page), and one Cloud Run platform-level `Internal error` with exit code 0 (transient infra hiccup, not our code — resolved by simply retrying).

### Phase 7 — Cloud Scheduler (complete)

**Plan corrected from the original roadmap**: this assumed the scraper was a Cloud Run Service reachable by a plain HTTP POST to its URL. Since Phase 6 established it has to be a Cloud Run **Job** instead (see Phase 6 notes), there is no service URL to POST to — Cloud Scheduler has to call the Cloud Run Admin API's job-execution endpoint instead.

- [x] Grant `likarchive-sa` `roles/run.invoker` on the `likarchive-scraper` Job specifically (separate from its bucket/secret grants — needed for the Admin API `:run` call)
- [x] Create daily sync job — `likarchive-daily-sync`, `0 7 * * *` UTC, targets `POST https://europe-west2-run.googleapis.com/apis/run.googleapis.com/v1/namespaces/<PROJECT_ID>/jobs/likarchive-scraper:run` via OAuth token (not OIDC — this is a direct Admin API call, not a Cloud Run Service invocation) as `likarchive-sa`
- [x] Test trigger manually: `gcloud scheduler jobs run likarchive-daily-sync --location europe-west2` — confirmed working end-to-end; the resulting execution's `RUN BY` field showed `likarchive-sa@...`, not a personal account, proving the service-account auth chain works
- [x] Cloud Monitoring alert policy on `likarchive-scraper` execution failures
  - Email notification channel created for my personal email (`gcloud beta monitoring channels create`) — note this needed `gcloud components install beta` first (same one-time setup hiccup as the earlier billing beta-component issue)
  - Policy condition: `run.googleapis.com/job/completed_execution_count` metric, filtered to `resource.labels.job_name="likarchive-scraper" AND metric.labels.result="failed"`, threshold > 0 over a 5-minute window. Label values (`result="failed"`) were confirmed against real time-series data before writing the policy, not assumed from docs — `gcloud beta monitoring metrics-descriptors` doesn't exist; had to query the Monitoring API directly (`.../v3/projects/{p}/metricDescriptors` and `.../timeSeries`) via `curl` with a `gcloud auth print-access-token` bearer token
  - Created via `gcloud beta monitoring policies create --policy-from-file=...` (a JSON policy definition — no simple flag-only form for a filter this specific)
- [ ] Verify via Cloud Run logs that a *real scheduled* (not manually forced) run completes and uploads — will naturally confirm at the next 07:00 UTC firing; the alert policy will also get a real-world test the next time a run fails (the ongoing backfill-plateau runs are a likely candidate)

### Phase 8 — BigQuery sink (complete; repurposed from "optional, for Looker" to feeding the RAG layer)

- [x] `bq_sink.py` — reads from SQLite, pushes new/updated rows to BigQuery (`likarchive.liked_posts`, watermarked on `last_updated`, `MERGE`'d via a staging table — upsert-safe, so a vector index built on top never sees a duplicated row)
- [x] `bq_sink.push()` called from `run_sync()` after `db_sync.upload_db()` (gated on `K_SERVICE`/`CLOUD_RUN_JOB` same as the rest of the Cloud Run-only calls)
- [ ] LookML model on top of `likarchive.liked_posts` — dropped; the Looker angle was superseded by the RAG use case (Phase 10) once that became the actual reason to have the data in BigQuery

### Phase 9 — CI/CD (GitHub Actions) + Clerk auth for the GUI (complete)

Two real gaps closed: every deploy had been 100% manual (`docker build`/`push`/`gcloud run update` by hand), and `likarchive-ui` was fully public with real personal LinkedIn data on it — no login of any kind.

- [x] **GitHub Actions CI/CD** — `.github/workflows/deploy.yml`, triggered on push to `main` (plus manual `workflow_dispatch`). Builds the image (`--platform linux/amd64`), pushes both `:latest` and `:<sha>` to Artifact Registry, then deploys only `likarchive-ui`.
  - **Auth via Workload Identity Federation**, not a static service-account key — no long-lived secret stored on either side. GitHub's per-run OIDC token is exchanged for a short-lived GCP access token.
    - Dedicated CI service account `likarchive-ci@<PROJECT_ID>.iam.gserviceaccount.com`, deliberately separate from the runtime identity `likarchive-sa` — least-privilege: the identity that deploys new code isn't the same one with GCS/Secret Manager access to live data. Roles: `artifactregistry.writer`, `run.developer` (both project-scoped), and `iam.serviceAccountUser` scoped *only* to `likarchive-sa` (not project-wide — see bug below).
    - Workload Identity Pool `github-pool` + OIDC provider `github-provider` (issuer `https://token.actions.githubusercontent.com`), with an **attribute condition restricting it to `assertion.repository == '<GITHUB_REPO>'`** — without this, any GitHub repo anywhere could impersonate this identity.
    - Two GitHub repo variables (not secrets, just identifiers): `GCP_WORKLOAD_IDENTITY_PROVIDER`, `GCP_SERVICE_ACCOUNT`.
  - **Scraper Job deliberately excluded from auto-deploy.** The scraper touches the live LinkedIn session on a daily Cloud Scheduler trigger — a bad push auto-changing what code runs against it, with no human in the loop, is a different risk profile than the read-only GUI. `likarchive-scraper` is updated with a manual `gcloud run jobs update --image=...` when ready, same as before.
- [x] **Clerk auth** — `clerk_auth.py` (new module, mirrors the `cloud_auth.py`/`db_sync.py` one-module-per-concern pattern) wraps `clerk_backend_api.Clerk` and exposes a `require_auth` Flask decorator, applied to every `/api/*` route in `app.py`. `templates/index.html` loads ClerkJS from its CDN (resolved from the publishable key's base64-encoded FAPI URL — no separate frontend-API env var needed) and mounts a sign-in screen when signed out; an `authFetch()` helper attaches the session token to all API calls once signed in.
  - **Cloud Run ingress stays public** (`allUsers` keeps `roles/run.invoker`) — Clerk is the actual auth boundary, enforced at the app layer. Locking Cloud Run's own IAM down on top would mean nobody could even reach the sign-in page.
  - Open sign-up model: anyone with the link can create an account. Visibility into who's signed up comes entirely from the Clerk Dashboard (Users list, per-user sessions, Logs audit trail) — no in-app admin UI.
  - Secret split matches `anthropic-api-key`'s pattern: `CLERK_PUBLISHABLE_KEY` is a plain env var (client-visible by design), `CLERK_SECRET_KEY` lives in `.env` locally and in the new Secret Manager secret `clerk-secret-key` in Cloud Run, with `likarchive-sa` granted `secretmanager.secretAccessor` scoped to it specifically.
  - Required rebuilding the local venv on Python 3.10.11 (via the pyenv version already used by `gcloud`) — `clerk-backend-api` requires 3.10+, local had been 3.9.13. Nothing in `scraper.py`/`db.py` actually requires literally 3.9.

**Three real bugs surfaced during this rollout, all fixed:**

1. **Dockerfile `COPY` drift, again** — same bug class as Phase 6 (`db_sync.py`/`cloud_auth.py` were missed the same way): the explicit `COPY` file list wasn't updated when `clerk_auth.py` was added. First deploy crash-looped every worker on boot (`ModuleNotFoundError: No module named 'clerk_auth'`), masked initially by a transient 503 that looked like ordinary traffic-cutover noise rather than a crash loop — caught by actually reading Cloud Run logs filtered to the new revision, not just curling the URL. **Fixed for good in a follow-up pass**: `Dockerfile` now does `COPY . .` instead of an explicit per-file list, with `.dockerignore` hardened into the actual safety boundary (added `.claude/`, `.github/`, `.DS_Store`, `Dockerfile`/`.dockerignore` themselves, `.env.example` to the exclude list, alongside the existing credentials/DB/docs exclusions). A new top-level module is now included by default instead of needing a manual Dockerfile edit — verified by building locally and inspecting the image's `/app` contents directly: every expected `.py` file present, every excluded path (`.env`, `auth_state.json`, `.git`, `.claude`, `venv`, `__pycache__`, `*.db`, docs) confirmed absent, and both entrypoints (`gunicorn app:app`, `python -c "import scraper"`) confirmed booting clean.
2. **Over-broad `iam.serviceAccountUser` grant** — first attempt granted this role to `likarchive-ci` at the *project* level, which would have let it impersonate every service account in the project, including unrelated ones from other work in the same project. Caught before use; re-scoped to a binding on `likarchive-sa` specifically (`gcloud iam service-accounts add-iam-policy-binding`), matching the least-privilege intent the rest of this phase was built around.
3. **Scraper Job silently exposed to new images via the shared `:latest` tag.** The "scraper stays manual" design only holds if the Job's image reference is actually frozen — but `gcloud run jobs describe` showed it stored the tag `likarchive:latest`, not a digest. Since the CI/CD pipeline pushes a new `:latest` on every GUI deploy, the scraper's *next execution* would have silently picked up the Clerk-era image too, defeating the intended isolation even though no one ran `gcloud run jobs update`. Fixed by pinning the Job explicitly to its last known-good pre-Clerk digest (found via `gcloud artifacts docker images list --include-tags`, matching the 2026-08-12 `post_mvp` push): `gcloud run jobs update likarchive-scraper --image=...@sha256:3420426a...`. Going forward, the scraper Job only changes via an explicit digest/tag update, never implicitly.

Verified end-to-end in production: unauthenticated requests to `likarchive-ui` get a Clerk sign-in screen (and a 401 on `/api/*`), real sign-in via Clerk SSO works and shows the actual 485-post archive, and `likarchive-scraper`'s image is confirmed pinned and untouched by the GUI-only deploy.

### Phase 10 — RAG layer: "Ask Archive" (complete)

Hand-written retrieval-augmented Q&A over the archive, surfaced in the GUI as a second sidebar view ("Ask Archive") alongside the existing post browser. Three new modules under `ai_rag/` (see File structure above), fed by `bq_sink.py` (Phase 8, repurposed — see that section).

- [x] `ai_rag/bq_embedding.py` — `CREATE MODEL`s a remote Vertex embedding model (`text-embedding-005`) over the `likarchive_vertex_conn` connection, then materializes `likarchive.liked_posts_embedding` via `ML.GENERATE_EMBEDDING` on `likarchive.liked_posts`. Run manually (`python -m ai_rag.bq_embedding`) — not wired into `run_sync()`, since re-embedding the whole archive on every scrape would be wasteful for a table that only needs rebuilding occasionally.
- [x] `ai_rag/bq_retrieval_query.py` — `vector_search_call(question, top_k=5)` runs `VECTOR_SEARCH` against that table with an inline `ML.GENERATE_EMBEDDING` subquery, so callers pass plain question text with no separate embed step.
- [x] `ai_rag/api_ask.py` — `ui_answer_response(client, question)` retrieves via the above, then asks `claude-opus-5` to synthesize an answer (system prompt: ground in the retrieved posts first, fall back to the `web_search_20260209` server tool only when the archive doesn't have it, always cite sources). Takes the Anthropic client as a parameter rather than constructing its own — same pattern as `tagger.py`'s `tag_posts()`.
- [x] `app.py` — new `/api/ask` route (POST, `@require_auth` like every other `/api/*` route), constructs one `anthropic.Anthropic()` client at module load (or `None` if `ANTHROPIC_API_KEY` is unset, so the route fails fast with a 503 instead of a confusing SDK-internal error on first use).
- [x] `templates/index.html` — new "Ask Archive" sidebar item swaps the post-browser view for a question box + answer panel, calling `/api/ask` through the existing `authFetch()` helper (same auth path as every other API call, no separate auth plumbing needed).
- [x] `ai_rag/__init__.py` added — `ai_rag` is a proper package now (`from ai_rag import api_ask` etc.), not a flat script directory; `bq_embedding.py` is still runnable standalone via `python -m ai_rag.bq_embedding` from the repo root.
- [x] **`Dockerfile.ui`'s explicit `COPY` allowlist updated to add `ai_rag/`.** Caught before this ever reached a real deploy: that Dockerfile deliberately doesn't do `COPY . .` (see the Phase 9 follow-up below — the opposite risk direction from the main Dockerfile), so a new top-level package needs an explicit, considered line, same bug class as the Phase 6/Phase 9 `COPY`-drift bugs if missed.

Verified end-to-end against live GCP (ADC) and the real Anthropic API before this was ever wired into the GUI: `vector_search_call()` returns real matching posts from the already-existing `liked_posts_embedding` table (built in an earlier session — Track 2a), and `ui_answer_response()` returns a grounded answer plus web-search sources for a question the archive only partially covered. `Dockerfile.ui` rebuilt and boot-tested locally too — image contents confirmed `ai_rag/` present, `gunicorn app:app` boots clean (no `ModuleNotFoundError`), `/` returns 200, `/api/ask` correctly 401s unauthenticated — same checks as every past `Dockerfile.ui` change.

**Bug found in production, same day (2026-11-24): `403 bigquery.connections.use` on first real "Ask Archive" attempt.** The local verification above passed because it ran under my own `gcloud` user credentials (broad project-level access), not the actual Cloud Run runtime identity. `likarchive-sa` had never been granted use on either BigQuery connection in the project — confirmed via `bigqueryconnection.googleapis.com`'s `getIamPolicy` that both `likarchive_vertex_conn` (the one `bq_embedding.py`'s `CREATE MODEL` explicitly names) and `__default_cloudresource_connection__` (BigQuery's auto-provisioned default — apparently what gets consulted for the inline `ML.GENERATE_EMBEDDING` call inside `VECTOR_SEARCH` at *query* time, not necessarily the model's own stored connection) had completely empty IAM policies. Fixed by granting `likarchive-sa` `roles/bigquery.connectionUser` on both (via `setIamPolicy` — `gcloud`/`bq` have no first-class subcommand for BQ connection IAM, same reason the Phase 7 Monitoring policy went through raw REST too). Scoped narrowly: this role only lets the grantee *use* the connection in a query — it does not grant the underlying Vertex AI permissions, which already live on the connections' own system-managed service accounts (`bqcx-<PROJECT_NUMBER>-*@gcp-sa-bigquery-condel.iam.gserviceaccount.com`). **Lesson, same shape as the Phase 9 `anthropic-api-key` quoting bug:** testing a GCP-dependent code path under your own broad user credentials instead of the actual runtime service account can hide a real permissions gap that only surfaces once it runs for real in prod — worth impersonating the runtime SA for the test where that's feasible, not just checking the code logic.

**Follow-up (2026-11-24): three more bugs from the first real end-user session, all fixed same day.**

1. **gunicorn's default 30s worker timeout was shorter than a real `/api/ask` round trip.** A non-streaming Claude call with web search measured ~47s locally — the worker was getting SIGKILL'd mid-request, well under Cloud Run's own 300s service timeout. Added `--timeout 170` to the gunicorn `CMD` in `Dockerfile.ui`. Also dropped the Claude call from default (`high`) to `output_config={"effort": "medium"}` — this is chat-style Q&A, not agentic/coding work, and the model's own cost-tuning guidance calls out medium/low as usually sufficient for that shape of task. Measured ~22s vs ~47s for an equivalent query, same grounded quality.
2. **A web-search turn's answer was rendering as 3-5 separate bordered cards instead of one.** `response.content` for a turn that uses the server-side search tool comes back as several interleaved blocks — text, then the search call, then more text continuing the same answer — and the original code turned each block into its own UI bubble. Fixed in `api_ask.py`: all text blocks are now joined into a single answer, and sources from every search result block are merged/deduped into one list, so the UI always gets at most one "text" + one "sources" result.
3. **Claude's Markdown output was rendering as literal `##`/`**`/`-` characters.** The frontend was `esc()`-ing the answer text into a `pre-wrap` div instead of rendering it. Added `marked.js` + `DOMPurify` (pinned versions, cdnjs) and render sanitized HTML, with CSS for the resulting headings/lists/links/code/blockquote elements.

All three verified against the live Anthropic API / a real rendered page before shipping (timed the effort change directly; drove the actual page with Playwright, not just code review).

**Follow-up (2026-11-24), same session: mobile-responsive layout.** The sidebar (fixed 248px, permanently in the flex row) was the one piece of this page that didn't scale down for a phone-width viewport. Added a `@media (max-width: 760px)` block: below that width the sidebar becomes an off-canvas drawer (`position: fixed`, `translateX(-100%)` by default) opened via a hamburger button that now lives in the topbar, with a tap-to-dismiss backdrop and auto-close on navigation/filter changes; `#search`/`#ask-input` get a 16px font floor (iOS Safari auto-zooms the page on a smaller focused input); `#ask-submit` goes full-width. Desktop/tablet above the breakpoint is untouched by design — this is an addition, not a redesign.

Caught one real bug this way that code review alone had missed earlier in the session (the formatting fix above): `showAskPanel()` set `topbar-title.style.display = ''` intending to reveal the "Ask Archive" label, but clearing an inline style only reveals whatever the CSS itself says — which was `display: none` — so the title silently never appeared. Found by mocking Clerk auth and `/api/*` with Playwright and actually driving the rendered page at a 390×844 viewport (not just reading the CSS/JS), fixed by setting `'block'` explicitly, then re-verified the same way: drawer opens/closes, hamburger stays reachable across panel switches, desktop is pixel-identical to before, and a mocked multi-block `/api/ask` response renders as exactly one answer card with real headings/bold/lists.

**Follow-up (2026-11-25): streaming + multi-turn chat.** "Ask Archive" is now a chat, not a one-shot Q&A box.
- **Streaming (SSE):** `api_ask.stream_answer()` is a generator of small events (`status`/`delta`/`sources`/`error`) using `client.beta.messages.stream`; `/api/ask` forwards them as `text/event-stream`, and the frontend reads them with `fetch` + a stream reader (not `EventSource`, which can't send the Clerk `Authorization` header or a POST body). The total answer time is unchanged (~20s), but first words now appear in ~3.5s instead of after a ~22s spinner, measured live through gunicorn.
- **Multi-turn:** the browser holds the conversation and sends `history` (plain-text user/assistant turns) with every question; the server stays stateless (`clean_history()` validates alternation and caps it at 20 messages / 20k chars each). Retrieval runs on the previous question + the new one, so follow-ups like "which of those..." still find the right posts.
- **Text-block joining:** a turn's answer arrives as many text blocks (split around thinking, web searches, and sometimes mid-sentence). Blocks usually carry their own whitespace, but some boundaries drop it (a `**Heading**` glued to the next paragraph), and web-search citation markers aren't populated on these blocks, so they can't be used to tell fragments apart. `_block_separator()` only steps in when two blocks would otherwise glue together. **The old non-streaming code's `"\n\n".join` was subtly wrong too**: it split sentences mid-way around web-search fragments.
- **Server-side refusal fallback** enabled (`fallbacks: "default"`, beta `server-side-fallback-2026-07-01`). `pause_turn` is handled (bounded re-send).
- **gunicorn → `gthread` with 8 threads.** A stream holds its connection open for the whole answer; with the default single sync worker that would block the post list, tags, etc. until it finished. Verified: `/api/posts` answers instantly while a stream is open.
- **Bug found along the way: the `--timeout 170` fix from 2026-11-24 never reached production.** `likarchive-ui` still had a service-level `command`/`args` override from Phase 6 (`gunicorn --bind 0.0.0.0:8080 app:app`), which takes precedence over `Dockerfile.ui`'s `CMD`. Production was still on gunicorn's 30s default. `deploy.yml` now passes `--command="" --args=""` on every deploy, so `Dockerfile.ui` is the single source of truth.
- `requirements-ui.txt`: `anthropic>=1.3.0,<2`. Unpinned, the image had silently started pulling 2.x, an untested major version.
- Verified: live two-turn runs against BigQuery + Anthropic on the exact SDK version the image installs; gunicorn `gthread` boot in the real `Dockerfile.ui` image (200 on `/`, 401 on `/api/ask` unauthenticated); Playwright-driven chat UI at 390×844 and 1280×800 (streaming render, follow-up sends history, touch Return = newline, Stop/New chat). That pass caught two UI bugs, both fixed: the status line never hid (`display:flex` beat the `hidden` attribute), and the Send button's hover color stuck on touch devices after a tap.

**Follow-up (2026-11-25), same day: Opus 5.5 + saved chats.**
- **Model `claude-opus-5` → `claude-opus-5-5`, after a measured side-by-side** (same questions, medium effort, real archive). Archive-only questions: ~40% faster end to end (15.7s vs 25.9s, 19.3s vs 32.1s) and ~30% cheaper, with equal quality and more scannable formatting.
- **Web search tool deliberately set to the basic `web_search_20250305`, not `web_search_20260209`.** With the newer tool (search runs inside a hidden code-execution filtering step), Opus 5.5 failed 3 of 4 runs on a web question. It used every allowed search (raising `max_uses` 3→5 made it worse), then said it "could only run one search" and answered from stale memory, presenting outdated licensing facts as current. With the basic tool it gave correct, current, well-sourced answers in both runs, in ~20s and ~$0.18 (vs Opus 5's 31s and $0.19). Both are now module constants (`MODEL`, `WEB_SEARCH_TOOL`, `WEB_SEARCH_MAX_USES`) with the reasoning in a comment. Re-test before changing them.
- **Saved chats:** stored in the browser's `localStorage` only (key `likarchive.askChats.v1.<clerk user id>`, so two accounts on one browser never see each other's chats), capped at 30 chats, dropping the oldest if storage fills up. Listed under "Ask Archive" in the sidebar (works in the mobile drawer too), with open, two-tap delete, and New chat. Nothing is stored server-side; the server remains stateless. The open chat's history is still sent with each question, exactly as before.
- Verified via Playwright with a mocked stream: persistence across reload (including web sources), continuing a reloaded chat sends its full history, New chat leaves the old one listed, switching chats, two-tap delete, per-user isolation, and the desktop and mobile drawer layouts.

**Follow-up (2026-12-06): composer, dark mode, export.**
- "New chat" is now a button beside Send, same size and color; the input shrinks to make room, and the composer keeps its 640px centered width.
- Settings → Dark mode toggle. Dark theme is a `:root[data-theme="dark"]` override of the same CSS variables (plus new `--blue-fill` for filled buttons/bubbles and `--danger-*` for error states, which had been hardcoded). Choice saved per browser in `localStorage` (`likarchive.theme`); with no saved choice it follows the device setting. An inline script in `<head>` applies it before first paint, so there's no light flash. Clerk's own popups (user menu, sign-in) stay light.
- Export → Ask Archive chats as JSON or CSV (one row per question/answer, sources joined with ` | `). Entirely client-side, since chats only live in the browser. CSV cells starting with `= + - @` are prefixed with `'` so spreadsheets don't run them as formulas, and the file has a UTF-8 BOM for Excel.
- Verified with Playwright (Clerk and `/api/*` mocked, real local posts): theme toggle + persistence across reload, device-dark default, both downloads, composer geometry at 1280×800 and 390×844, no page errors.

**Follow-up (2026-10-10): GUI split onto its own lightweight image.** `likarchive-ui` never touches a browser but had been sharing the scraper's Playwright/Chromium-inclusive image (2.13GB) since Phase 4 — a deferred optimization finally picked up here. New `Dockerfile.ui` (`python:3.11-slim` base) + `requirements-ui.txt` (just `flask`/`gunicorn`/`python-dotenv`/`google-cloud-storage`/`clerk-backend-api`/`httpx` — `db.py` itself is pure stdlib) builds a 224MB image, roughly a 90% reduction. Deliberately an **explicit `COPY` allowlist** (`app.py db.py db_sync.py clerk_auth.py` + `templates/`) rather than the main Dockerfile's `COPY . .` — opposite risk direction: the main Dockerfile's fix was about under-inclusion (a new first-party module silently missing), while this image's risk is over-inclusion, so a new module earning a place in the lean image should be a deliberate choice, not something swept in by default. `deploy.yml` now builds/pushes/deploys only `likarchive-ui:<sha>` from `Dockerfile.ui`, fully decoupled from the scraper's image — CI no longer touches the heavy image at all, not even to build it; it's built/pushed/updated by hand exactly like before CI/CD existed, consistent with the scraper's manual-update design. Verified locally before ever pushing (image contents inspected, both `/` and `/api/*` behavior confirmed identical to the old shared image) and end-to-end in production after deploy (new revision confirmed running `likarchive-ui@sha256:...`, zero errors, scraper Job confirmed still untouched).

### Backlog — ideas not yet built

Candidates for future work, roughly in order of usefulness. Not committed to; pick from here when planning a next phase, and move an item into a real phase section once it's started.

**Export** (the sidebar's Export section already does Ask Archive chats as JSON/CSV, client-side — see Phase 10's 2026-12-06 follow-up):
- [ ] **Posts as CSV/JSON** — the whole archive (author, date, link, text, tags). Needs a small `@require_auth` route in `app.py` that streams the rows; the most broadly useful of these.
- [ ] **Current filtered view** — export exactly what the active search/tag/author/date filters show. Same route, taking the same query params as `/api/posts` minus pagination.
- [ ] **One chat as Markdown** — a "Copy" / "Download .md" action per saved chat, for pasting into notes or docs. Client-side only.
- [ ] **Markdown for Obsidian/Notion** — one `.md` file per post with tags as YAML front-matter, zipped. Server-side (zip of many files).
- [ ] **Tags and authors summary** — counts per tag/author over time as CSV, for spreadsheet charts.
- [ ] **Full backup** — download the SQLite file itself, for keeping or moving elsewhere. Simple, but it's the entire archive in one click, so worth a confirm step.

**UI:**
- [ ] Match Clerk's own popups (user menu, sign-in) to dark mode via Clerk's `appearance` config — they currently stay light.
