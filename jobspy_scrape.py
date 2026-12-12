"""Scrape EU frontend roles with JobSpy, emit jobs.json in this repo's field shape.

Downstream: `node index.js jobs.json` does the filtering, CSV and Telegram send.
This script only scrapes, maps field names, and drops jobs already seen in an
earlier run (data/seen-jobs.json, committed back by the workflow).

Self-check: python jobspy_scrape.py --self-check
"""

import csv
import json
import random
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from markets import COUNTRIES, queries

OUT_FILE = Path("jobs.json")
SEEN_FILE = Path("data/seen-jobs.json")
# One row per location per run. Per-source file, not one shared CSV: the
# three pipelines push concurrently and a shared append-only file would
# conflict on rebase where disjoint ledgers cannot.
COUNTS_FILE = Path("data/counts-jobspy.csv")
SEEN_TTL_DAYS = 60

# Indeed carries the search; Glassdoor adds coverage but JobSpy only has a
# Glassdoor domain for these three of our countries (see jobspy.model.Country).
# LinkedIn is absent on purpose - see the note in .github/workflows/jobspy.yml.
GLASSDOOR_COUNTRIES = {"germany", "netherlands", "austria"}

# "headless cms", not "cms developer": the latter mostly returned WordPress/PHP
# roles that the stack reject in index.js drops anyway.
SEARCH_TERMS = ["frontend developer", "react developer", "typescript developer", "headless cms"]
RESULTS_PER_SEARCH = 25
HOURS_OLD = 48


def _records(df):
    """DataFrame -> dicts with every missing value as None, not NaN.

    `.where(notna(), None)` alone is not enough: it cannot store None in a
    non-object column, so a column JobSpy filled by reindex/concat (float64
    or str dtype, e.g. `company` when a site omits it) keeps its NaN. NaN is
    truthy, so `x or ""` downstream passes it through, and json.dumps writes
    it as bare `NaN` - which Node's JSON.parse rejects, failing the whole
    pipeline after the scrape is already paid for. astype(object) first.
    """
    return df.astype(object).where(df.notna(), None).to_dict("records")


def _salary(job):
    lo, hi, cur = job.get("min_amount"), job.get("max_amount"), job.get("currency") or ""
    # v == v is False for NaN: _records() clears it, this is the direct-call guard.
    vals = [v for v in (lo, hi) if v and v == v]
    if not vals:
        return ""
    span = "-".join(str(int(v)) for v in vals)
    return f"{span} {cur} / {job.get('interval') or ''}".strip()


def to_repo_shape(job):
    """JobSpy column names -> the field names index.js filters and CSVs on."""
    posted = job.get("date_posted")
    return {
        # index.js dedupes within a run on `id`; job_url is JobSpy's stable key.
        "id": job.get("job_url"),
        "title": job.get("title") or "",
        "companyName": job.get("company") or "",
        "location": job.get("location") or "",
        "employmentType": job.get("job_type") or "",
        "seniorityLevel": job.get("job_level") or "",
        "postedAt": str(posted) if posted else "",
        "salary": _salary(job),
        "descriptionText": job.get("description") or "",
        "link": job.get("job_url") or "",
        "applyUrl": job.get("job_url_direct") or job.get("job_url") or "",
        "companyLinkedinUrl": job.get("company_url") or "",
        "applicantsCount": "",
        "site": job.get("site") or "",
    }


def load_seen():
    if not SEEN_FILE.exists():
        return {}
    seen = json.loads(SEEN_FILE.read_text(encoding="utf-8"))
    cutoff = (date.today() - timedelta(days=SEEN_TTL_DAYS)).isoformat()
    return {url: first_seen for url, first_seen in seen.items() if first_seen >= cutoff}


def save_seen(seen, new_urls):
    today = date.today().isoformat()
    seen.update({url: today for url in new_urls})
    SEEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    SEEN_FILE.write_text(json.dumps(seen, indent=0, sort_keys=True), encoding="utf-8")


def log_counts(source, counts):
    """Append date,source,location,count rows - the history behind two calls:
    which country-level market earns a per-city split in markets.py, and
    whether a run of zeros is a soft block or a genuinely quiet market."""
    new = not COUNTS_FILE.exists()
    COUNTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with COUNTS_FILE.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["date", "source", "location", "count"])
        today = date.today().isoformat()
        w.writerows([today, source, loc, n] for loc, n in counts.items())


def scrape_all():
    from jobspy import scrape_jobs

    rows, counts = [], {}
    for country, location in queries():
        counts[location] = 0  # a row even if every term fails: 0 is the signal
        sites = ["indeed"] + (["glassdoor"] if country in GLASSDOOR_COUNTRIES else [])
        for term in SEARCH_TERMS:
            try:
                df = scrape_jobs(
                    site_name=sites,
                    search_term=term,
                    location=location,
                    country_indeed=country,
                    results_wanted=RESULTS_PER_SEARCH,
                    hours_old=HOURS_OLD,
                    description_format="markdown",
                    verbose=1,
                )
            except Exception as e:  # one bad location/term must not kill the run
                print(f"  ! {location}/{term} failed: {e}", file=sys.stderr)
                continue
            print(f"  {location}/{term}: {len(df)} rows")
            counts[location] += len(df)
            rows.extend(_records(df))
            # ponytail: fixed jitter between requests is enough at this volume.
            # If Indeed starts 429ing, raise the floor before reaching for proxies.
            time.sleep(random.uniform(4, 9))
    log_counts("jobspy", counts)
    return rows


def emit(jobs):
    """Shared tail of every scraper: drop already-seen, write jobs.json, save ledger.

    linkedin_scrape / serpapi_scrape point base.SEEN_FILE at their own ledger
    before calling this."""
    seen = load_seen()
    fresh = [j for j in jobs if j["link"] and j["link"] not in seen]
    print(f"Scraped {len(jobs)} -> {len(fresh)} not seen in a previous run")
    # allow_nan=False: jobs.json is parsed by node index.js, and Python's
    # default emits bare NaN/Infinity that JSON.parse rejects. Fail here, with
    # a traceback pointing at the bad field, rather than one step later.
    OUT_FILE.write_text(json.dumps(fresh, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    save_seen(seen, [j["link"] for j in fresh])


def main():
    print(f"JobSpy: {len(queries())} locations ({len(COUNTRIES)} countries) x {len(SEARCH_TERMS)} terms, last {HOURS_OLD}h")
    emit([to_repo_shape(r) for r in scrape_all()])


def self_check():
    row = {
        "job_url": "https://x/1", "title": "React Dev", "company": "ACME",
        "date_posted": datetime(2026, 7, 1).date(), "min_amount": 60000.0,
        "max_amount": 80000.0, "currency": "EUR", "interval": "yearly",
        "description": "react and typescript", "job_url_direct": None,
    }
    m = to_repo_shape(row)
    assert m["id"] == m["link"] == "https://x/1"
    assert m["companyName"] == "ACME" and m["descriptionText"] == "react and typescript"
    assert m["postedAt"] == "2026-07-01"
    assert m["salary"] == "60000-80000 EUR / yearly"
    assert m["applyUrl"] == "https://x/1", "must fall back to job_url"
    assert to_repo_shape({"job_url": "u"})["salary"] == "", "no salary -> empty"
    nan_row = {"job_url": "u", "min_amount": float("nan"), "max_amount": float("nan")}
    assert to_repo_shape(nan_row)["salary"] == "", "NaN salary must not crash"

    # The 2026-10-02 failure: a reindexed column is float64, so plain
    # .where(notna(), None) left NaN in `company` and node's JSON.parse died on
    # `"companyName": NaN`. _records must null it; json.dumps must refuse it.
    import pandas as pd
    df = pd.DataFrame({"job_url": ["https://x/9"]}).reindex(
        columns=["job_url", "company", "title"])
    assert df["company"].dtype == "float64", "precondition: reindex gives float64"
    rec = _records(df)[0]
    assert rec["company"] is None, f"NaN must become None, got {rec['company']!r}"
    assert to_repo_shape(rec)["companyName"] == "", "missing company -> empty string"
    json.dumps([to_repo_shape(rec)], allow_nan=False)  # raises if any NaN slips through
    try:
        json.dumps({"x": float("nan")}, allow_nan=False)
        raise AssertionError("allow_nan=False must reject NaN")
    except ValueError:
        pass

    # unseen-only filtering + TTL pruning
    global SEEN_FILE
    SEEN_FILE = Path("_selfcheck-seen.json")
    old = (date.today() - timedelta(days=SEEN_TTL_DAYS + 1)).isoformat()
    SEEN_FILE.write_text(json.dumps({"https://x/1": date.today().isoformat(),
                                     "https://x/stale": old}))
    seen = load_seen()
    assert "https://x/stale" not in seen, "entries past TTL must be pruned"
    jobs = [m, to_repo_shape({"job_url": "https://x/2"})]
    fresh = [j for j in jobs if j["link"] and j["link"] not in seen]
    assert [j["link"] for j in fresh] == ["https://x/2"]
    save_seen(seen, ["https://x/2"])
    assert "https://x/2" in json.loads(SEEN_FILE.read_text())
    SEEN_FILE.unlink()

    # count log: header once, one row per location, appends across runs
    global COUNTS_FILE
    COUNTS_FILE = Path("_selfcheck-counts.csv")
    log_counts("jobspy", {"Berlin, Germany": 3, "austria": 0})
    log_counts("jobspy", {"Berlin, Germany": 5})
    lines = COUNTS_FILE.read_text().splitlines()
    assert lines[0] == "date,source,location,count" and len(lines) == 4
    assert lines[2].endswith(",jobspy,austria,0")
    assert lines[3].endswith(',jobspy,"Berlin, Germany",5'), "location with a comma must be quoted"
    COUNTS_FILE.unlink()
    print("self-check ok")


if __name__ == "__main__":
    self_check() if "--self-check" in sys.argv else main()
