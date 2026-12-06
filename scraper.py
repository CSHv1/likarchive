import os
import traceback
from datetime import datetime, timezone
from typing import Optional, Tuple

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

from db import get_connection, init_db, upsert_post, start_sync_log, finish_sync_log

load_dotenv()

DB_PATH           = os.getenv("DB_PATH", "linkedin_likes.db")
HEADLESS          = os.getenv("HEADLESS", "false").lower() == "true"
SCROLL_PAUSE_MS   = int(os.getenv("SCROLL_PAUSE_MS", "2000"))
MAX_POSTS         = int(os.getenv("MAX_POSTS", "0"))
STATE_PATH        = os.getenv("STATE_PATH", "auth_state.json")
MAX_CONSECUTIVE_SKIPPED = int(os.getenv("MAX_CONSECUTIVE_SKIPPED", "40"))

SAVES_URL = "https://www.linkedin.com/my-items/saved-posts/?savedPostType=ALL"


# ---------------------------------------------------------------------------
# Extraction helpers
# ---------------------------------------------------------------------------

def extract_post_url(card) -> Optional[str]:
    anchor = card.query_selector('a[href*="/feed/update/"][data-test-app-aware-link]')
    if anchor:
        return (anchor.get_attribute("href") or "").split("?")[0]
    return None


def extract_author(card) -> Tuple[str, str]:
    """Returns (author_name, author_profile_url)."""
    name = ""
    profile_url = ""
    profile_el = card.query_selector(
        '.entity-result__content-actor a[href*="/in/"],'
        '.entity-result__content-actor a[href*="/company/"]'
    )
    if profile_el:
        profile_url = (profile_el.get_attribute("href") or "").split("?")[0]
        # Name is in <span dir="ltr"> inside the anchor (no aria-hidden attribute).
        name_span = profile_el.query_selector('span[dir="ltr"]')
        if name_span:
            name = name_span.inner_text().strip()
    return name, profile_url


def extract_post_text(card) -> str:
    el = card.query_selector("p.entity-result__content-summary--3-lines")
    return el.inner_text().strip() if el else ""


def extract_timestamp(card) -> str:
    # Timestamp span is a plain direct child of p.t-black--light.t-12 (no aria attribute).
    for sel in ('p.t-black--light.t-12 > span', 'p.t-black--light > span'):
        el = card.query_selector(sel)
        if el:
            text = el.inner_text().strip()
            if text:
                return text.split("•")[0].strip()
    return ""


def parse_card(card) -> Optional[dict]:
    post_url = extract_post_url(card)
    if not post_url:
        return None  # Can't identify post — skip

    author_name, author_profile = extract_author(card)
    post_text    = extract_post_text(card)
    post_ts      = extract_timestamp(card)

    return {
        "post_url":       post_url,
        "author_name":    author_name,
        "author_profile": author_profile,
        "post_text":      post_text,
        "post_timestamp": post_ts,
    }


# ---------------------------------------------------------------------------
# Scroll + scrape
# ---------------------------------------------------------------------------

AUTH_FAILURE_MARKERS = ("/login", "/authwall", "/checkpoint")


def scrape_saves(page, conn, log_id: int, counts: dict, checkpoint=None) -> dict:
    # counts is mutated in place (not reassigned) so partial progress is
    # still visible to the caller if an exception aborts the scrape midway —
    # see run_sync()'s exception handling.
    #
    # checkpoint(), if given, is called after every scroll batch commit to
    # upload the DB to GCS immediately rather than waiting for the whole
    # scrape to finish. Cloud Run's task-timeout is a hard kill, not a
    # catchable Python exception — the normal end-of-run upload in
    # run_sync()'s finally block never executes if that fires, so on a long
    # scrape (confirmed: a full-archive run can exceed even a 1-hour
    # timeout) every bit of progress would otherwise be lost, every time.
    seen_urls: set[str] = set()

    print(f"[scraper] Navigating to saved posts: {SAVES_URL}")
    page.goto(SAVES_URL, wait_until="domcontentloaded")
    page.wait_for_timeout(3000)

    if any(marker in page.url for marker in AUTH_FAILURE_MARKERS):
        raise RuntimeError(
            f"LinkedIn session expired or was rejected (redirected to '{page.url}' "
            "instead of saved posts). Run `python save_session.py` to log in again "
            "and refresh auth_state.json. If this is running in Cloud Run, also push "
            "the new file as a Secret Manager version: `gcloud secrets versions add "
            f"{os.getenv('AUTH_STATE_SECRET', 'linkedin-auth-state')} --data-file=auth_state.json`."
        )

    last_height = 0
    stale_scrolls = 0
    MAX_STALE = 4  # Stop after N scrolls with no new content
    consecutive_skipped = 0  # Stop after N already-known posts in a row — see below

    while True:
        # Collect all post cards currently in the DOM
        cards = page.query_selector_all('[data-chameleon-result-urn*="urn:li:activity"]')

        for card in cards:
            try:
                post = parse_card(card)
            except Exception as e:
                # LinkedIn virtualizes the DOM on long lists — a card can go
                # stale mid-extraction (e.g. ElementHandle.get_attribute
                # timeout) as you scroll past it. Skip this one card rather
                # than aborting a run that may have hundreds of good posts
                # left to go.
                print(f"  [SKIP-ERR] Failed to parse a card: {e}")
                continue

            if not post or post["post_url"] in seen_urls:
                continue

            seen_urls.add(post["post_url"])
            counts["seen"] += 1

            result = upsert_post(conn, post)
            counts[result] += 1
            consecutive_skipped = consecutive_skipped + 1 if result == "skipped" else 0

            print(
                f"  [{result.upper():7s}] {post['author_name'] or '(unknown)'} — "
                f"{post['post_url']}"
            )

            if MAX_POSTS and counts["seen"] >= MAX_POSTS:
                print(f"[scraper] MAX_POSTS={MAX_POSTS} reached. Stopping.")
                conn.commit()
                return counts

        conn.commit()  # Commit after each scroll batch
        if checkpoint:
            checkpoint()

        # Saved posts come back newest-first, so a long run of already-known,
        # unchanged posts means we've reached previously-synced territory —
        # no need to keep scrolling. This catches what the scrollHeight check
        # above often misses: ads/sidebar content can keep the page height
        # changing indefinitely even once the post list itself has stopped
        # advancing, which used to burn the full task-timeout on every run.
        if MAX_CONSECUTIVE_SKIPPED and consecutive_skipped >= MAX_CONSECUTIVE_SKIPPED:
            print(
                f"[scraper] {consecutive_skipped} already-known posts in a row — "
                "reached previously-synced content. Stopping."
            )
            break

        # Scroll down
        new_height = page.evaluate("document.body.scrollHeight")
        if new_height == last_height:
            stale_scrolls += 1
            if stale_scrolls >= MAX_STALE:
                print("[scraper] No new content after scrolling. Reached end of feed.")
                break
        else:
            stale_scrolls = 0

        last_height = new_height
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        page.wait_for_timeout(SCROLL_PAUSE_MS)

    return counts


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def run_sync() -> None:
    print(f"\n{'='*60}")
    print(f"[sync] Starting at {datetime.now(timezone.utc).isoformat()}")
    print(f"{'='*60}")

    # K_SERVICE is set for Cloud Run Services; scraper.py runs as a Cloud Run
    # Job (it's a one-shot script, not an HTTP server), which sets
    # CLOUD_RUN_JOB instead. Check both so this works regardless of which
    # Cloud Run product actually ends up running it.
    in_cloud_run = bool(os.getenv("K_SERVICE") or os.getenv("CLOUD_RUN_JOB"))
    if in_cloud_run:
        from cloud_auth import fetch_auth_state
        from db_sync import download_db
        fetch_auth_state(STATE_PATH)
        download_db(DB_PATH)

    init_db(DB_PATH)
    conn = get_connection(DB_PATH)
    log_id = start_sync_log(conn)

    checkpoint_fn = None
    if in_cloud_run:
        from db_sync import upload_db
        from tagger import tag_posts

        def checkpoint_fn():
            # Tag whatever's new before uploading, so a run that later gets
            # hard-killed by the task-timeout has still tagged everything it
            # found so far — tag_posts() only ever selects untagged rows, so
            # this is a cheap no-op query on every checkpoint except the ones
            # right after a new post actually landed.
            tag_posts(conn)
            conn.commit()
            upload_db(DB_PATH)

    error_msg = None
    counts = {"seen": 0, "new": 0, "updated": 0, "skipped": 0}

    try:
        with sync_playwright() as p:
            if not os.path.isfile(STATE_PATH):
                raise RuntimeError(
                    f"No auth state found at '{STATE_PATH}'. "
                    "Run `python save_session.py` first to log in and save your session."
                )

            print(f"[auth] Loading auth state from '{STATE_PATH}'")
            browser = p.chromium.launch(
                headless=HEADLESS,
                args=["--disable-blink-features=AutomationControlled"],
            )
            context = browser.new_context(
                storage_state=STATE_PATH,
                user_agent=(
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/124.0.0.0 Safari/537.36"
                ),
                viewport={"width": 1280, "height": 900},
            )
            page = context.new_page()

            scrape_saves(page, conn, log_id, counts, checkpoint=checkpoint_fn)

            context.close()
            browser.close()

            # Final catch-all — in_cloud_run already tags incrementally on
            # every checkpoint (see checkpoint_fn above), but local runs have
            # no checkpoint, and this also covers anything created between
            # the last checkpoint and a clean finish.
            from tagger import tag_posts
            tag_posts(conn)
            conn.commit()
            if checkpoint_fn:
                checkpoint_fn()

    except Exception as e:
        error_msg = traceback.format_exc()
        print(f"[sync] ERROR: {e}")
        raise  # re-raise after cleanup below, so this isn't silently a "success":
               # scraper.py run directly (or via Cloud Run) exits non-zero on an
               # uncaught exception by default, which is what lets Cloud Run (and
               # any Phase 7 Monitoring alert built on execution failures) see
               # this as failed. scheduler.py's job() catches Exception around
               # run_sync() for its own daily-loop retry logic, so that use case
               # is unaffected.

    finally:
        finish_sync_log(conn, log_id, counts, error=error_msg)
        conn.close()
        if in_cloud_run:
            from db_sync import upload_db
            upload_db(DB_PATH)
            from bq_sink import push
            push(DB_PATH)

    print(f"\n[sync] Done — seen={counts['seen']} new={counts['new']} "
          f"updated={counts['updated']} skipped={counts['skipped']}")


if __name__ == "__main__":
    run_sync()
