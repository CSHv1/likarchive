# Likarchive

Scrapes your LinkedIn saved posts and archives them in a local SQLite database.
Extracts: post text, author name, author profile URL, direct post URL, and timestamp.
Includes full-text search, CLI browsing, and Claude-powered auto-tagging.

---

## Setup

### 1. Install dependencies

```bash
pip install -r requirements.txt
playwright install chromium
```

### 2. Configure credentials

```bash
cp .env.example .env
```

Edit `.env` and fill in:

| Variable            | Description                                                         |
| ------------------- | ------------------------------------------------------------------- |
| `LINKEDIN_EMAIL`    | Your LinkedIn login email                                           |
| `LINKEDIN_PASSWORD` | Your LinkedIn password                                              |
| `ANTHROPIC_API_KEY` | Claude API key — only needed for `tagger.py`                        |
| `DB_PATH`           | SQLite file path (default: `linkedin_likes.db`)                     |
| `HEADLESS`          | `false` while getting started; `true` once confirmed working        |
| `SCROLL_PAUSE_MS`   | Pause between scrolls in ms (increase to 3000–4000 if rate-limited) |
| `MAX_POSTS`         | Posts to fetch per sync run — `0` for unlimited                     |

### 3. Save your browser session

Run this once to log in interactively and save the browser session:

```bash
python save_session.py
```

A browser window opens. Log in to LinkedIn manually (handle any CAPTCHA).
Close the window when done — the session is saved to `browser_profile/`.

### 4. Run your first sync

```bash
python scraper.py
```

Output looks like:

```
[scraper] Navigating to saved posts...
  [NEW    ] Jane Smith — https://www.linkedin.com/feed/update/urn:li:activity:...
  [NEW    ] John Doe   — https://www.linkedin.com/feed/update/urn:li:activity:...
...
[sync] Done — seen=100 new=100 updated=0 skipped=0
```

---

## Daily auto-sync

Run the scheduler to sync once immediately, then again every day at 08:00:

```bash
python scheduler.py
```

To run it in the background and keep a log:

```bash
nohup python scheduler.py >> sync.log 2>&1 &
```

---

## Browse and search posts

`query.py` is a terminal UI for reading your archive.

```bash
# 20 most recently scraped posts
python query.py

# Full-text search across post text and author name
python query.py --search "machine learning"

# Filter by author (partial match, case-insensitive)
python query.py --author "Jane"

# Change result limit (default 20)
python query.py --search "startup" --limit 50
```

Each result shows:

```
------------------------------------------------------------------------
Author : Jane Smith
URL    : https://www.linkedin.com/feed/update/urn:li:activity:...
When   : 3w
Text   : Here's what I've learned after 5 years building ML infra at scale…
```

---

## Web UI

`app.py` is a Flask web interface for browsing your archive.

```bash
python app.py
```

Opens at `http://localhost:5000`: browse, filter and search your posts, and ask questions about them in the "Ask Archive" chat. Sign-in uses [Clerk](https://clerk.com/), so set `CLERK_PUBLISHABLE_KEY` and `CLERK_SECRET_KEY` in `.env` first. "Ask Archive" also needs the BigQuery setup from step 5 of the deploy guide below.

---

## Auto-tagging with Claude

`tagger.py` calls the Claude API to generate 3–5 topic tags per post. Haiku is used as it's a relatively simple task we need the LLM to perform, so, minimises costs when extrapolated over multiple tasks of auto-tagging, and, has low latency.

```bash
# Tag all posts that don't have tags yet
python tagger.py

# Retag every post (overwrite existing tags)
python tagger.py --rerun

# Process at most 20 posts
python tagger.py --limit 20
```

Tags are stored in the `tags` and `post_tags` tables and can be queried directly (see below).

Requires `ANTHROPIC_API_KEY` in `.env`.

---

## Investigating the database

Open the database with the SQLite CLI:

```bash
sqlite3 linkedin_likes.db
```

Or run one-off queries inline:

```bash
sqlite3 -column -header linkedin_likes.db "SELECT ..."
```

### liked_posts — your saved posts

```sql
-- Count total posts
SELECT COUNT(*) FROM liked_posts;

-- 10 most recently scraped
SELECT author_name, post_timestamp, substr(post_text, 1, 100)
FROM liked_posts
ORDER BY scraped_at DESC
LIMIT 10;

-- Posts by a specific author
SELECT post_url, post_timestamp, substr(post_text, 1, 120)
FROM liked_posts
WHERE author_name LIKE '%Jane%';

-- Full text of a single post
SELECT post_text FROM liked_posts WHERE post_url LIKE '%urn:li:activity:12345%';

-- Posts that have been updated since first scrape (post text changed)
SELECT author_name, scraped_at, last_updated, substr(post_text, 1, 80)
FROM liked_posts
WHERE last_updated != scraped_at;

-- Posts with no text extracted
SELECT post_url, author_name FROM liked_posts WHERE post_text = '' OR post_text IS NULL;
```

### posts_fts — full-text search index

```sql
-- Search for posts mentioning a topic (ranks by relevance)
SELECT lp.author_name, lp.post_timestamp, snippet(posts_fts, 2, '[', ']', '...', 20)
FROM posts_fts
JOIN liked_posts lp ON posts_fts.rowid = lp.id
WHERE posts_fts MATCH 'artificial intelligence'
ORDER BY rank
LIMIT 20;

-- Phrase search
SELECT lp.author_name, substr(lp.post_text, 1, 120)
FROM posts_fts
JOIN liked_posts lp ON posts_fts.rowid = lp.id
WHERE posts_fts MATCH '"product market fit"';

-- Boolean search (AND is implicit; use OR / NOT explicitly)
SELECT lp.author_name, substr(lp.post_text, 1, 120)
FROM posts_fts
JOIN liked_posts lp ON posts_fts.rowid = lp.id
WHERE posts_fts MATCH 'startup NOT funding';
```

### tags / post_tags — auto-generated topic tags

```sql
-- All tags and how many posts each has
SELECT t.name, COUNT(pt.post_url) AS post_count
FROM tags t
JOIN post_tags pt ON t.id = pt.tag_id
GROUP BY t.name
ORDER BY post_count DESC;

-- Tags applied to a specific post
SELECT t.name
FROM post_tags pt
JOIN tags t ON pt.tag_id = t.id
WHERE pt.post_url = 'https://www.linkedin.com/feed/update/urn:li:activity:...';

-- All posts with a given tag, with author and preview
SELECT lp.author_name, lp.post_timestamp, substr(lp.post_text, 1, 100)
FROM post_tags pt
JOIN tags t ON pt.tag_id = t.id
JOIN liked_posts lp ON pt.post_url = lp.post_url
WHERE t.name = 'leadership'
ORDER BY lp.scraped_at DESC;

-- Posts and all their tags in one row (comma-separated)
SELECT lp.author_name,
       substr(lp.post_text, 1, 80) AS preview,
       GROUP_CONCAT(t.name, ', ') AS tags
FROM liked_posts lp
JOIN post_tags pt ON lp.post_url = pt.post_url
JOIN tags t ON pt.tag_id = t.id
GROUP BY lp.post_url
ORDER BY lp.scraped_at DESC
LIMIT 20;

-- Posts that haven't been tagged yet
SELECT post_url, author_name
FROM liked_posts
WHERE post_url NOT IN (SELECT DISTINCT post_url FROM post_tags);
```

### sync_log — sync history

```sql
-- Last 10 sync runs
SELECT id, started_at, status, posts_seen, posts_new, posts_updated, posts_skipped
FROM sync_log
ORDER BY id DESC
LIMIT 10;

-- Any syncs that errored
SELECT started_at, error FROM sync_log WHERE status = 'error';

-- Total posts collected across all syncs
SELECT SUM(posts_new) AS total_new FROM sync_log WHERE status = 'success';
```

### Handy one-liners (shell)

```bash
# Total posts in the archive
sqlite3 linkedin_likes.db "SELECT COUNT(*) FROM liked_posts;"

# Top 10 most-saved authors
sqlite3 -column -header linkedin_likes.db \
  "SELECT author_name, COUNT(*) n FROM liked_posts GROUP BY author_name ORDER BY n DESC LIMIT 10;"

# All unique tags, alphabetically
sqlite3 linkedin_likes.db "SELECT name FROM tags ORDER BY name;"

# Last sync summary
sqlite3 -column -header linkedin_likes.db \
  "SELECT started_at, status, posts_seen, posts_new FROM sync_log ORDER BY id DESC LIMIT 1;"
```

---

## Troubleshooting

| Symptom                                  | Fix                                                                                       |
| ---------------------------------------- | ----------------------------------------------------------------------------------------- |
| `seen=0 new=0` on every run              | LinkedIn DOM may have changed — selectors need updating in `scraper.py`                   |
| Login fails / `login_failed.png` created | Open browser headfully and solve CAPTCHA manually, then re-run `save_session.py`          |
| Rate limited (scroll stops early)        | Increase `SCROLL_PAUSE_MS` to 3000–5000 in `.env`                                         |
| `ANTHROPIC_API_KEY not set`              | Add your key to `.env` before running `tagger.py`                                         |
| FTS returns no results                   | Run `INSERT INTO posts_fts(posts_fts) VALUES('rebuild');` in sqlite3 to rebuild the index |

---

## Architecture & Design Decisions

### Why SQLite?

SQLite was chosen for Phase 1 as a deliberate local-first decision, not a shortcut. As a serverless, file-based database it requires zero infrastructure overhead — no database server to run, no connection pooling to configure, and the entire archive is a single portable file that can be inspected, copied, or backed up trivially.

The relational model is the right fit for this problem: posts, authors, tags and sync history are distinct entities with clear relationships, and SQL gives us filtering, counts, and full-text search without reinventing that logic in application code. Flat files or CSV would have been structurally insufficient for the querying capability we need.

SQLite's limitation is **concurrent writes** — it uses file-level locking, so multiple processes writing simultaneously will block or error. For a single-user local tool this is irrelevant. The migration trigger to Cloud SQL or Postgres is not a user count threshold but the move to a **multi-user hosted deployment** where concurrent writes become a genuine possibility. That's a Phase 3 consideration.

---

### Why MD5 for change detection?

Deduplication and change detection are handled by two separate mechanisms:

- **Identity**: each post is uniquely identified by its `post_url`. The upsert lookup is `WHERE post_url = ?` — one row per URL, always.
- **Change detection**: the MD5 hash of `post_text` is stored as `text_hash`. On each sync, the incoming post's text is hashed and compared against the stored hash. If they differ, the post has been edited and the record is updated.

MD5 was chosen because it is deterministic — the same input string always produces the same 128-bit hash output — which makes it well suited to detecting whether content has changed between scrape runs. Cryptographic strength is not a requirement here; collision resistance at this scale is not a meaningful concern.

A known limitation: if LinkedIn restructures a post's URL (e.g. changing `urn:li:activity:` to a different scheme), the existing record will not be found by the URL lookup and the post will be inserted as a new row, producing a duplicate. In practice LinkedIn's URL format has been stable, and for a personal archive this is an acceptable edge case.

---

### Why the FTS delete-then-reinsert pattern?

The `posts_fts` full-text search index is a SQLite FTS5 virtual table. Unlike the main `liked_posts` table, it has no upsert capability — writes are append-only. If an updated post's new text were inserted without first removing the old entry, both versions would exist in the index under the same `rowid`, and searches could match against content that no longer exists in the source record.

The delete-then-reinsert pattern on update is a manual upsert for the FTS index: remove the stale entry by `rowid`, then insert the fresh text. This keeps the FTS index in sync with `liked_posts`.

---

### Why Playwright instead of the LinkedIn API?

LinkedIn's API does not expose a usable saved posts endpoint for personal or unofficial applications. Access to member data (including saved posts) requires OAuth app approval and specific product permissions — notably `r_memberdata` — which LinkedIn does not grant outside formal partnership agreements. This is not simply a matter of developer verification; the relevant scopes are not available to third-party applications regardless of approval status.

Playwright is used as a workaround: it renders the saved posts page in a real Chromium browser using a persisted session, then extracts post data from the rendered HTML. The data model is designed to align with what an official API would return, making a future migration straightforward if LinkedIn ever opens access.

**Tradeoffs:**

- **Reliability**: dependent on LinkedIn's DOM structure remaining stable. Any change to element selectors requires code updates. Authentication and CAPTCHA handling add further fragility, as does LinkedIn's bot detection — scroll timing, session patterns, and request frequency are all fingerprinted, which is why `SCROLL_PAUSE_MS` is configurable.
- **Maintenance**: unlike a stable first-party API, issues are only discoverable when something breaks upstream. This is manageable for a personal tool but problematic at product scale.
- **Risk**: scraping violates LinkedIn's User Agreement. Personal use sits in a widely tolerated grey area. Any multi-user hosted deployment would almost certainly attract a cease and desist. Likarchive is explicitly scoped as a personal tool for this reason.

---

## Deploy your own copy on Google Cloud

The live setup runs the scraper as a daily Cloud Run **Job** and the GUI as a Cloud Run **Service**, with the SQLite file kept in Cloud Storage and secrets in Secret Manager. `CLAUDE.md` explains why each piece is the way it is. Nothing in the code is tied to a particular project: everything below is set through the variables in step 1.

These steps are the ones used for the original deployment, collected in order. They have not been replayed from scratch in a brand-new project, so expect to adjust the odd command.

**Before you start:** get the local setup above working first (including `python save_session.py`, which creates `auth_state.json`). You also need the `gcloud` CLI, Docker, a GCP project with billing enabled, an [Anthropic API key](https://console.anthropic.com/), and a [Clerk](https://clerk.com/) application (for its publishable and secret keys).

### 1. Set your values

Every later command reads these, so run them in the same shell:

```bash
export PROJECT_ID=your-gcp-project-id
export REGION=europe-west2                  # any Cloud Run region
export BUCKET=your-unique-bucket-name       # bucket names are global
export GITHUB_REPO=your-github-user/likarchive   # only needed for CI (step 9)

export PROJECT_NUMBER=$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')
export SA=likarchive-sa@$PROJECT_ID.iam.gserviceaccount.com
export AR=$REGION-docker.pkg.dev/$PROJECT_ID/likarchive
gcloud config set project "$PROJECT_ID"
```

### 2. Enable APIs and create the runtime service account

```bash
gcloud services enable run.googleapis.com cloudscheduler.googleapis.com \
  secretmanager.googleapis.com artifactregistry.googleapis.com storage.googleapis.com \
  bigquery.googleapis.com bigqueryconnection.googleapis.com aiplatform.googleapis.com \
  iam.googleapis.com iamcredentials.googleapis.com sts.googleapis.com

gcloud iam service-accounts create likarchive-sa --display-name="Likarchive runtime"
```

### 3. Storage bucket for the database

```bash
gcloud storage buckets create "gs://$BUCKET" --location="$REGION" --uniform-bucket-level-access
gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" \
  --member="serviceAccount:$SA" --role=roles/storage.objectAdmin
```

### 4. Secrets

Pipe secret values in with `printf '%s'`, not by copying a line from `.env`: a value saved with its surrounding quotes will be rejected by the API.

```bash
gcloud secrets create linkedin-auth-state --data-file=auth_state.json
printf '%s' 'sk-ant-...' | gcloud secrets create anthropic-api-key --data-file=-
printf '%s' 'sk_test_...' | gcloud secrets create clerk-secret-key --data-file=-

for s in linkedin-auth-state anthropic-api-key clerk-secret-key; do
  gcloud secrets add-iam-policy-binding "$s" \
    --member="serviceAccount:$SA" --role=roles/secretmanager.secretAccessor
done
```

When your LinkedIn session expires, run `python save_session.py` locally again, then
`gcloud secrets versions add linkedin-auth-state --data-file=auth_state.json`.

### 5. BigQuery (for "Ask Archive")

```bash
bq mk --location="$REGION" --dataset "$PROJECT_ID:likarchive"
bq mk --connection --location="$REGION" --project_id="$PROJECT_ID" \
  --connection_type=CLOUD_RESOURCE likarchive_vertex_conn

# The connection has its own service account, which calls Vertex AI for embeddings
CONN_SA=$(bq show --connection --format=json "$PROJECT_ID.$REGION.likarchive_vertex_conn" \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["cloudResource"]["serviceAccountId"])')
gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:$CONN_SA" --role=roles/aiplatform.user

# Let the runtime account run queries, write the mirror table, and use the connection
for r in roles/bigquery.jobUser roles/bigquery.dataEditor roles/bigquery.connectionUser; do
  gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:$SA" --role="$r"
done
```

If the project is shared with other work, grant `dataEditor` on the `likarchive` dataset and `connectionUser` on the connection instead of on the whole project.

### 6. Build and push the images

Build for `linux/amd64` even on an Apple Silicon Mac: Cloud Run won't start an arm64 image.

```bash
gcloud artifacts repositories create likarchive --repository-format=docker --location="$REGION"
gcloud auth configure-docker "$REGION-docker.pkg.dev"

docker build --platform linux/amd64 -t "$AR/likarchive:v1" .                    # scraper
docker build --platform linux/amd64 -f Dockerfile.ui -t "$AR/likarchive-ui:v1" . # GUI
docker push "$AR/likarchive:v1"
docker push "$AR/likarchive-ui:v1"
```

### 7. Scraper job, then a small first run

```bash
gcloud run jobs create likarchive-scraper --image="$AR/likarchive:v1" --region="$REGION" \
  --service-account="$SA" --memory=4Gi --cpu=2 --task-timeout=7200 \
  --set-env-vars="GCP_PROJECT=$PROJECT_ID,GCS_BUCKET=$BUCKET,AUTH_STATE_SECRET=linkedin-auth-state,DB_PATH=/tmp/linkedin_likes.db,STATE_PATH=/tmp/auth_state.json,BQ_DATASET=likarchive,BQ_LOCATION=$REGION" \
  --set-secrets="ANTHROPIC_API_KEY=anthropic-api-key:latest"

# Capped test first: 5 posts
gcloud run jobs execute likarchive-scraper --region="$REGION" --update-env-vars=MAX_POSTS=5 --wait
```

Once that works, run it without the cap to fetch your backlog. A long backlog can take several runs; each run saves its progress. Then build the embedding table "Ask Archive" searches (re-run this occasionally as the archive grows):

```bash
GCP_PROJECT=$PROJECT_ID BQ_LOCATION=$REGION python -m ai_rag.bq_embedding
```

### 8. GUI service and daily schedule

```bash
gcloud run deploy likarchive-ui --image="$AR/likarchive-ui:v1" --region="$REGION" \
  --service-account="$SA" --memory=512Mi --allow-unauthenticated \
  --set-env-vars="GCP_PROJECT=$PROJECT_ID,GCS_BUCKET=$BUCKET,DB_PATH=/tmp/linkedin_likes.db,BQ_DATASET=likarchive,BQ_LOCATION=$REGION,CLERK_PUBLISHABLE_KEY=pk_test_...,CLERK_AUTHORIZED_PARTIES=https://likarchive-ui-$PROJECT_NUMBER.$REGION.run.app" \
  --set-secrets="CLERK_SECRET_KEY=clerk-secret-key:latest,ANTHROPIC_API_KEY=anthropic-api-key:latest"
```

Check that the URL `gcloud` prints matches the one in `CLERK_AUTHORIZED_PARTIES`. If it doesn't, update the variable with `gcloud run services update likarchive-ui --region="$REGION" --update-env-vars=CLERK_AUTHORIZED_PARTIES=<printed URL>`. Sign-in is rejected from any origin not on that list. "Allow unauthenticated" only lets people reach the page: Clerk sign-in still guards all the data.

```bash
gcloud run jobs add-iam-policy-binding likarchive-scraper --region="$REGION" \
  --member="serviceAccount:$SA" --role=roles/run.invoker

gcloud scheduler jobs create http likarchive-daily-sync --location="$REGION" \
  --schedule="0 7 * * *" --time-zone=UTC --http-method=POST \
  --uri="https://$REGION-run.googleapis.com/apis/run.googleapis.com/v1/namespaces/$PROJECT_ID/jobs/likarchive-scraper:run" \
  --oauth-service-account-email="$SA"
```

### 9. Optional: deploy the GUI from GitHub on every push

`.github/workflows/deploy.yml` rebuilds and deploys the GUI (never the scraper) on each push to `main`. It signs in to GCP with Workload Identity Federation, so no key is stored in GitHub.

```bash
gcloud iam service-accounts create likarchive-ci --display-name="Likarchive CI"
export CI_SA=likarchive-ci@$PROJECT_ID.iam.gserviceaccount.com
gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:$CI_SA" --role=roles/artifactregistry.writer
gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:$CI_SA" --role=roles/run.developer
gcloud iam service-accounts add-iam-policy-binding "$SA" \
  --member="serviceAccount:$CI_SA" --role=roles/iam.serviceAccountUser   # only on the runtime account

gcloud iam workload-identity-pools create github-pool --location=global
gcloud iam workload-identity-pools providers create-oidc github-provider \
  --location=global --workload-identity-pool=github-pool \
  --issuer-uri=https://token.actions.githubusercontent.com \
  --attribute-mapping="google.subject=assertion.sub,attribute.repository=assertion.repository" \
  --attribute-condition="assertion.repository == '$GITHUB_REPO'"
gcloud iam service-accounts add-iam-policy-binding "$CI_SA" --role=roles/iam.workloadIdentityUser \
  --member="principalSet://iam.googleapis.com/projects/$PROJECT_NUMBER/locations/global/workloadIdentityPools/github-pool/attribute.repository/$GITHUB_REPO"
```

The attribute condition matters: without it, any GitHub repository could deploy as this account.

Then, in your GitHub repo, go to **Settings → Secrets and variables → Actions → Variables** and add:

| Variable | Value |
| --- | --- |
| `GCP_PROJECT_ID` | your project ID |
| `GCP_REGION` | your region |
| `GCP_WORKLOAD_IDENTITY_PROVIDER` | `projects/<PROJECT_NUMBER>/locations/global/workloadIdentityPools/github-pool/providers/github-provider` |
| `GCP_SERVICE_ACCOUNT` | `likarchive-ci@<PROJECT_ID>.iam.gserviceaccount.com` |

If any are missing, the workflow stops at its first step and names them. If you don't want CI, disable Actions for the repo.

To update the scraper later, do it by hand (deliberately, since it runs against your live LinkedIn session): build and push a new tag as in step 6, then `gcloud run jobs update likarchive-scraper --region="$REGION" --image="$AR/likarchive:<tag>"`.
