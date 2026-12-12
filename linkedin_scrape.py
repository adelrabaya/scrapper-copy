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

Downstream: `node index.js jobs.json` filters, builds the CSV and sends Telegram.

Self-check: python linkedin_scrape.py --self-check
"""

import json
import os
import random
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

SEARCH_TERMS = base.SEARCH_TERMS
HOURS_OLD = base.HOURS_OLD
RESULTS_PER_SEARCH = 12
# ponytail: fixed jitter, no proxies. If runs come back empty or 429, halve
# RESULTS_PER_SEARCH first, then drop countries - proxies last, they are mostly
# pre-blocked anyway.
SLEEP_RANGE = (20, 35)


def scrape_all():
    from jobspy import scrape_jobs

    rows, counts = [], {}
    for _country, location in QUERIES:
        counts[location] = 0
        for term in SEARCH_TERMS:
            try:
                df = scrape_jobs(
                    site_name=["linkedin"],
                    search_term=term,
                    location=location,
                    results_wanted=RESULTS_PER_SEARCH,
                    hours_old=HOURS_OLD,
                    fetch_description=True,
                    description_format="markdown",
                    verbose=1,
                )
            except Exception as e:  # one bad location/term must not kill the run
                print(f"  ! {location}/{term} failed: {e}", file=sys.stderr)
                continue
            print(f"  {location}/{term}: {len(df)} rows")
            counts[location] += len(df)
            rows.extend(base._records(df))
            time.sleep(random.uniform(*SLEEP_RANGE))
    base.log_counts("linkedin", counts)
    return rows


def main():
    print(f"LinkedIn ({TIER}): {len(QUERIES)} locations x {len(SEARCH_TERMS)} terms, last {HOURS_OLD}h")
    base.emit([base.to_repo_shape(r) for r in scrape_all()])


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
    SEEN_FILE.unlink()
    print("self-check ok")


if __name__ == "__main__":
    self_check() if "--self-check" in sys.argv else main()
