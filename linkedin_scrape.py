"""Scrape EU frontend roles from LinkedIn with JobSpy, emit jobs.json.

Same terms, countries, freshness window and downstream handling as
jobspy_scrape.py (which does Indeed + Glassdoor) - this one only changes the
source. Mapping and seen-file helpers are imported from that script rather than
copied; only the seen-file path and the request budget differ.

LinkedIn specifics:
  - descriptions are NOT in the search response, so fetch_description
    costs one extra HTTP request per job. index.js filters on descriptionText,
    so without it every row would be dropped.
  - that request volume is what 429s on GitHub's shared IPs, hence the smaller
    results_wanted and the longer sleep between searches.
  - since the move to GitHub-hosted runners (2026-12), JobSpy's own description
    fetch got 429 on almost every job: it requests the full /jobs/view/ page for
    EVERY card, already-seen ones included, back to back. So searches run with
    fetch_description=False, already-seen jobs are dropped first, and only the
    new ones get a description, from the lighter guest endpoint, paced, with
    backoff on 429 (fetch_descriptions below). A search that 429s is retried.

Downstream: `node index.js jobs.json` filters, builds the CSV and sends Telegram.

Self-check: python linkedin_scrape.py --self-check
"""

import json
import logging
import os
import random
import re
import sys
import time
from pathlib import Path

import jobspy_scrape as base
from markets import city_queries, country_queries, queries

# Own seen-file: the two pipelines must not fight over one dedup ledger.
SEEN_FILE = Path("data/seen-jobs-linkedin.json")
base.SEEN_FILE = SEEN_FILE
base.COUNTS_FILE = Path("data/counts-linkedin.csv")

# Default (unset / "all") runs every query serially. The split schedule sets
# LINKEDIN_TIER via linkedin.yml's `tier` input - "cities" (Tier 1, per-city)
# and "countries" (Tier 2, country-wide) dispatched >=3h apart - so one
# GitHub IP is not hit for ~45 min straight. The split is an optimization:
# a plain dispatch still scrapes everything.
TIER = os.environ.get("LINKEDIN_TIER", "all")
QUERIES = {"all": queries, "cities": city_queries, "countries": country_queries}[TIER]()

# Sharding (linkedin.yml's matrix): LinkedIn rate-limits per IP, and one GitHub
# runner gets roughly 45 description requests before it is blocked for the rest
# of the run (2026-12-15). Every matrix job is a fresh runner with its own IP,
# so each shard takes every SHARDS-th query, scrapes it and fetches its own new
# jobs' descriptions, then hands a shard file to one combine job (--combine)
# that applies the seen ledger, logs counts and writes jobs.json once.
SHARD = int(os.environ.get("LINKEDIN_SHARD", "0"))
SHARDS = int(os.environ.get("LINKEDIN_SHARDS", "1"))
QUERIES = QUERIES[SHARD::SHARDS]

SEARCH_TERMS = base.SEARCH_TERMS
HOURS_OLD = base.HOURS_OLD
RESULTS_PER_SEARCH = 12
# ponytail: fixed jitter, no proxies. If runs come back empty or 429, halve
# RESULTS_PER_SEARCH first, then drop countries - proxies last, they are mostly
# pre-blocked anyway.
SLEEP_RANGE = (20, 35)

# Description fetch (new jobs only). Guest endpoint: same description markup as
# /jobs/view/, a fraction of the page weight, and what LinkedIn's own public
# job cards load. Paced per request; on 429 wait BACKOFF[i] and retry. After
# GIVE_UP_AFTER jobs in a row fail outright, stop fetching for this run: the
# IP is blocked and more requests only lengthen the run. Jobs without a
# description are still emitted (index.js decides what to do with them).
DETAIL_URL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{}"
DETAIL_SLEEP = (4, 8)
BACKOFF = (30, 90)
GIVE_UP_AFTER = 5
# A search JobSpy logged as 429 is retried once after this pause.
SEARCH_RETRY_SLEEP = 90
HEADERS = {
    "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "accept-language": "en-US,en;q=0.9",
    "user-agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
}


class _BlockWatch(logging.Handler):
    """Notices JobSpy logging a 429 on a search page (it logs, returns 0 rows)."""

    def __init__(self):
        super().__init__(logging.WARNING)
        self.blocked = False

    def emit(self, record):
        if "429" in record.getMessage():
            self.blocked = True


def scrape_all():
    from jobspy import scrape_jobs

    watch = _BlockWatch()
    logging.getLogger("jobspy").addHandler(watch)
    rows, counts = [], {}
    for _country, location in QUERIES:
        counts[location] = 0
        for term in SEARCH_TERMS:
            df = None
            for attempt in (1, 2):
                watch.blocked = False
                try:
                    df = scrape_jobs(
                        site_name=["linkedin"],
                        search_term=term,
                        location=location,
                        results_wanted=RESULTS_PER_SEARCH,
                        hours_old=HOURS_OLD,
                        fetch_description=False,  # done later, new jobs only
                        verbose=1,
                    )
                except Exception as e:  # one bad location/term must not kill the run
                    print(f"  ! {location}/{term} failed: {e}", file=sys.stderr)
                    df = None
                if not (watch.blocked and (df is None or len(df) == 0)) or attempt == 2:
                    break
                print(f"  ~ {location}/{term}: 429 on search, retrying in {SEARCH_RETRY_SLEEP}s")
                time.sleep(SEARCH_RETRY_SLEEP)
            if df is None:
                continue
            print(f"  {location}/{term}: {len(df)} rows")
            counts[location] += len(df)
            rows.extend(base._records(df))
            time.sleep(random.uniform(*SLEEP_RANGE))
    return rows, counts


def _job_id(link):
    m = re.search(r"(\d{6,})", link or "")
    return m.group(1) if m else None


def parse_detail(html):
    """Guest jobPosting HTML -> the fields index.js uses. Empty dict if absent."""
    from bs4 import BeautifulSoup
    from markdownify import markdownify

    soup = BeautifulSoup(html, "html.parser")
    out = {}
    div = soup.find("div", class_="show-more-less-html__markup")
    if div:
        out["descriptionText"] = markdownify(str(div)).strip()
    for heading, key in (("Employment type", "employmentType"), ("Seniority level", "seniorityLevel")):
        h3 = soup.find("h3", class_="description__job-criteria-subheader",
                       string=lambda t, h=heading: t is not None and h in t)
        span = h3.find_next_sibling("span", class_="description__job-criteria-text") if h3 else None
        if span:
            out[key] = span.get_text(strip=True)
    return out


def fetch_descriptions(jobs, get=None, sleep=time.sleep):
    """Fill descriptionText (and criteria) in place for jobs that lack it."""
    if get is None:
        import requests
        session = requests.Session()
        session.headers.update(HEADERS)
        get = lambda url: session.get(url, timeout=30)
    todo = [j for j in jobs if not j.get("descriptionText") and _job_id(j["link"])]
    got = failed_in_row = 0
    for n, job in enumerate(todo, 1):
        if failed_in_row >= GIVE_UP_AFTER:
            print(f"  ! descriptions: {GIVE_UP_AFTER} jobs in a row blocked, "
                  f"skipping the last {len(todo) - n + 1}", file=sys.stderr)
            break
        detail, blocked = None, False
        for wait in (*BACKOFF, None):
            try:
                r = get(DETAIL_URL.format(_job_id(job["link"])))
                status = r.status_code
            except Exception as e:
                status = f"error {e}"
            if status == 200:
                detail = parse_detail(r.text)
                break
            blocked = status == 429
            if not blocked or wait is None:
                break
            print(f"  ~ description {n}/{len(todo)}: 429, backing off {wait}s")
            sleep(wait)
        if detail and detail.get("descriptionText"):
            job.update(detail)
            got += 1
        # Only consecutive *blocked* jobs mean the IP is burned; a page that
        # loads without a description does not.
        failed_in_row = failed_in_row + 1 if blocked else 0
        sleep(random.uniform(*DETAIL_SLEEP))
    print(f"Descriptions: {got}/{len(todo)} fetched")


def scrape_shard():
    """Search this shard's queries and fetch descriptions for its new jobs."""
    print(f"LinkedIn ({TIER}, shard {SHARD + 1}/{SHARDS}): {len(QUERIES)} locations "
          f"x {len(SEARCH_TERMS)} terms, last {HOURS_OLD}h")
    rows, counts = scrape_all() if QUERIES else ([], {})
    jobs = [base.to_repo_shape(r) for r in rows]
    # Only new jobs are worth a description request; emit() re-applies the same
    # seen filter, so this changes the request count, not the output set.
    seen = base.load_seen()
    fetch_descriptions([j for j in jobs if j["link"] and j["link"] not in seen])
    return jobs, counts


def combine(paths):
    """Merge shard files (a missing or broken shard is skipped), then the
    shared tail: count log, seen filter, jobs.json, ledger."""
    jobs, counts = [], {}
    for path in paths:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            print(f"  ! shard {path} unreadable, skipping: {e}", file=sys.stderr)
            continue
        jobs.extend(data["jobs"])
        counts.update(data["counts"])
    # Two shards can both find one job (a city and its country overlap);
    # keep the copy that has a description.
    by_link = {}
    for j in jobs:
        if j["link"] not in by_link or (j["descriptionText"] and not by_link[j["link"]]["descriptionText"]):
            by_link[j["link"]] = j
    jobs = list(by_link.values())
    have = sum(1 for j in jobs if j["descriptionText"])
    print(f"Combined {len(paths)} shard file(s): {len(jobs)} jobs, {have} with a description")
    base.log_counts("linkedin", counts)
    base.emit(jobs)


def main():
    if "--shard-out" in sys.argv:
        out = Path(sys.argv[sys.argv.index("--shard-out") + 1])
        jobs, counts = scrape_shard()
        out.write_text(json.dumps({"jobs": jobs, "counts": counts}, ensure_ascii=False, allow_nan=False),
                       encoding="utf-8")
        print(f"Wrote {out}: {len(jobs)} jobs")
    elif "--combine" in sys.argv:
        combine(sys.argv[sys.argv.index("--combine") + 1:])
    else:  # unsharded, e.g. a local run: everything in one process
        jobs, counts = scrape_shard()
        base.log_counts("linkedin", counts)
        base.emit(jobs)


def self_check():
    # The mapping itself is covered by jobspy_scrape's self-check; what matters
    # here is that this script reads and writes its OWN ledger.
    global SEEN_FILE
    SEEN_FILE = base.SEEN_FILE = Path("_selfcheck-seen-linkedin.json")
    SEEN_FILE.write_text(json.dumps({"https://li/1": "2999-01-01"}))
    seen = base.load_seen()
    jobs = [base.to_repo_shape({"job_url": u}) for u in ("https://li/1", "https://li/2")]
    fresh = [j for j in jobs if j["link"] and j["link"] not in seen]
    assert [j["link"] for j in fresh] == ["https://li/2"], "already-seen jobs must be dropped"
    base.save_seen(seen, ["https://li/2"])
    assert "https://li/2" in json.loads(SEEN_FILE.read_text())
    assert base.SEEN_FILE.name != "seen-jobs.json", "must not touch the jobspy ledger"
    assert base.COUNTS_FILE.name == "counts-linkedin.csv", "own count log, same reason"
    assert len(QUERIES) == {"all": 25, "cities": 19, "countries": 6}[TIER], "tier picks the right query set"

    # Description fetch: parses the guest markup, backs off on 429, gives up
    # after GIVE_UP_AFTER blocked jobs in a row, never sleeps for real here.
    html = ('<div class="show-more-less-html__markup"><p>We use <b>React</b></p></div>'
            '<h3 class="description__job-criteria-subheader">Seniority level</h3>'
            '<span class="description__job-criteria-text">Mid-Senior level</span>')
    d = parse_detail(html)
    assert "React" in d["descriptionText"] and d["seniorityLevel"] == "Mid-Senior level", d

    class R:
        def __init__(self, code, text=""):
            self.status_code, self.text = code, text
    calls = []
    replies = iter([R(429), R(200, html), R(200, "<p>no markup</p>")] + [R(429)] * 100)
    def get(url):
        calls.append(url)
        return next(replies)
    jobs = [{"link": f"https://www.linkedin.com/jobs/view/{i}", "descriptionText": ""}
            for i in range(1000001, 1000010)]
    jobs.append({"link": "https://www.linkedin.com/jobs/view/1000099", "descriptionText": "have it"})
    fetch_descriptions(jobs, get=get, sleep=lambda s: None)
    assert "React" in jobs[0]["descriptionText"], "429 then 200 must retry and fill"
    assert jobs[1]["descriptionText"] == "", "page without markup stays empty"
    assert not any("1000099" in c for c in calls), "jobs with a description are not re-fetched"
    blocked = len(calls) - 3  # after the first two jobs, every reply is 429
    assert blocked == GIVE_UP_AFTER * (len(BACKOFF) + 1), f"give-up budget, got {blocked}"

    # Sharding covers every query exactly once.
    allq = {"all": queries, "cities": city_queries, "countries": country_queries}[TIER]()
    parts = [allq[i::6] for i in range(6)]
    assert sorted(q for part in parts for q in part) == sorted(allq), "shards must partition the queries"

    # Combine: merges shards, prefers the copy with a description, skips a
    # missing shard, applies the seen ledger, writes jobs.json.
    a = Path("_selfcheck-shard-a.json"); b = Path("_selfcheck-shard-b.json")
    mk = lambda link, d="": {**base.to_repo_shape({"job_url": link}), "descriptionText": d}
    a.write_text(json.dumps({"jobs": [mk("https://li/1"), mk("https://li/3")], "counts": {"X": 2}}))
    b.write_text(json.dumps({"jobs": [mk("https://li/3", "react"), mk("https://li/4")], "counts": {"Y": 2}}))
    counts_file, out_file = base.COUNTS_FILE, base.OUT_FILE
    base.COUNTS_FILE, base.OUT_FILE = Path("_selfcheck-counts.csv"), Path("_selfcheck-jobs.json")
    try:
        combine([str(a), str(b), "_selfcheck-missing.json"])
        out = {j["link"]: j for j in json.loads(base.OUT_FILE.read_text())}
        assert set(out) == {"https://li/3", "https://li/4"}, f"seen https://li/1 dropped, dupes merged: {set(out)}"
        assert out["https://li/3"]["descriptionText"] == "react", "keep the copy with a description"
        assert "X,2" in base.COUNTS_FILE.read_text() and "Y,2" in base.COUNTS_FILE.read_text()
    finally:
        for f in (a, b, base.COUNTS_FILE, base.OUT_FILE):
            f.unlink(missing_ok=True)
        base.COUNTS_FILE, base.OUT_FILE = counts_file, out_file
    SEEN_FILE.unlink()
    print("self-check ok")


if __name__ == "__main__":
    self_check() if "--self-check" in sys.argv else main()
