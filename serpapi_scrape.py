"""Scrape EU frontend roles from Google Jobs via SerpApi, emit jobs.json.

Third source alongside jobspy_scrape.py (Indeed/Glassdoor) and linkedin_scrape.py.
Independent pipeline, own workflow, own seen-file ledger - same pattern as
LinkedIn. The reason for this source: apply_options often carries the direct
ATS link (Greenhouse/Lever/Workday) instead of a board redirect.

Free tier is 250 searches/month. 8 locations x 1 search term x 1 call each =
8 calls/run, once daily = <=248/month (31-day month) - fits, but tight: no
headroom left for a 2nd search term, retries, or many manual workflow_dispatch
runs in the same month. No pagination, no retries, and no call to the
google_jobs_listing follow-up engine (apply_options already comes back on the
main call). One bad location logs and is skipped, not a run-ending failure.

Self-check: python serpapi_scrape.py --self-check
"""

import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path

import jobspy_scrape as base
from markets import GOOGLE_JOBS_COUNTRIES as LOCATIONS

# Own seen-file: this pipeline must not fight jobspy/linkedin over one ledger.
SEEN_FILE = Path("data/seen-jobs-google.json")
base.SEEN_FILE = SEEN_FILE
base.COUNTS_FILE = Path("data/counts-google.csv")

SEARCH_TERM = os.environ.get("GOOGLE_JOBS_SEARCH_TERM", "frontend developer")
# 8 country-level locations, not the per-city queries JobSpy/LinkedIn run:
# one call per location is the whole monthly cap (see module doc + markets.py).
SERPAPI_URL = "https://serpapi.com/search"


def _apply_url(job):
    opts = job.get("apply_options") or []
    return opts[0].get("link", "") if opts else ""


def to_repo_shape(job):
    """SerpApi google_jobs fields -> the field names index.js filters and CSVs on."""
    ext = job.get("detected_extensions") or {}
    link = job.get("share_link") or job.get("job_id") or ""
    return {
        "id": link,
        "title": job.get("title") or "",
        "companyName": job.get("company_name") or "",
        "location": job.get("location") or "",
        "employmentType": ext.get("schedule_type") or "",
        "seniorityLevel": "",
        "postedAt": ext.get("posted_at") or "",
        "salary": ext.get("salary") or "",
        "descriptionText": job.get("description") or "",
        "link": link,
        # apply_options is the point of this source: the direct ATS link.
        # Fall back to the Google-hosted link if a run ever lacks it.
        "applyUrl": _apply_url(job) or link,
        "companyLinkedinUrl": "",
        "applicantsCount": "",
        "site": "google_jobs",
    }


def scrape_all():
    # strip(): a key pasted on a phone often carries a trailing space/newline,
    # which SerpApi answers with 401 Unauthorized on every call.
    api_key = (os.environ.get("SERPAPI_KEY") or "").strip()
    if not api_key:
        print("  ! SERPAPI_KEY not set, skipping Google Jobs", file=sys.stderr)
        return []
    rows, counts = [], {}
    for location in LOCATIONS:
        counts[location] = 0
        params = {
            "engine": "google_jobs",
            "q": SEARCH_TERM,
            "location": location,
            "api_key": api_key,
        }
        url = f"{SERPAPI_URL}?{urllib.parse.urlencode(params)}"
        try:
            with urllib.request.urlopen(url, timeout=30) as resp:
                data = json.loads(resp.read())
        except Exception as e:  # one bad location must not kill the run
            print(f"  ! {SEARCH_TERM}/{location} failed: {e}", file=sys.stderr)
            continue
        results = data.get("jobs_results") or []
        # SerpApi reports "no results" as a successful search with an error field.
        # Since ~2026-09-18 every location here comes back "Fully empty": Google's
        # own Jobs tab shows no matches (gl/hl/google.de tested 2026-10-04, no change).
        err = f" ({data['error']})" if data.get("error") else ""
        print(f"  {SEARCH_TERM}/{location}: {len(results)} rows{err}")
        counts[location] = len(results)
        rows.extend(results)
    base.log_counts("google_jobs", counts)
    return rows


def main():
    print(f"Google Jobs (SerpApi): {len(LOCATIONS)} locations x 1 term")
    base.emit([to_repo_shape(r) for r in scrape_all()])


def self_check():
    row = {
        "job_id": "abc123",
        "title": "Frontend Developer",
        "company_name": "Acme Group LLC",
        "location": "Berlin, Germany",
        "description": "react and typescript",
        "share_link": "https://google.com/jobs/xyz",
        "detected_extensions": {"posted_at": "2 days ago", "schedule_type": "Full-time"},
        "apply_options": [{"title": "Acme Careers", "link": "https://boards.greenhouse.io/acme/jobs/1"}],
    }
    m = to_repo_shape(row)
    assert m["id"] == m["link"] == "https://google.com/jobs/xyz"
    assert m["applyUrl"] == "https://boards.greenhouse.io/acme/jobs/1"
    assert m["companyName"] == "Acme Group LLC"
    assert m["employmentType"] == "Full-time" and m["postedAt"] == "2 days ago"

    no_apply = to_repo_shape({"job_id": "x", "share_link": "https://g/1"})
    assert no_apply["applyUrl"] == "https://g/1", "must fall back to link when apply_options is missing"
    assert to_repo_shape({"job_id": "y"})["link"] == "y", "falls back to job_id with no share_link"

    # unseen-only filtering, and this pipeline must use its own ledger
    global SEEN_FILE
    SEEN_FILE = base.SEEN_FILE = Path("_selfcheck-seen-google.json")
    SEEN_FILE.write_text(json.dumps({"https://google.com/jobs/xyz": "2999-01-01"}))
    seen = base.load_seen()
    jobs = [m, to_repo_shape({"job_id": "z", "share_link": "https://google.com/jobs/2"})]
    fresh = [j for j in jobs if j["link"] and j["link"] not in seen]
    assert [j["link"] for j in fresh] == ["https://google.com/jobs/2"]
    base.save_seen(seen, ["https://google.com/jobs/2"])
    assert "https://google.com/jobs/2" in json.loads(SEEN_FILE.read_text())
    assert base.SEEN_FILE.name not in ("seen-jobs.json", "seen-jobs-linkedin.json")
    assert base.COUNTS_FILE.name == "counts-google.csv"
    SEEN_FILE.unlink()
    print("self-check ok")


if __name__ == "__main__":
    self_check() if "--self-check" in sys.argv else main()
