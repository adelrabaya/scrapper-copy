"""Fuzzy-dedupe fresh jobs across sources before they go to the Claude ranking
project. Reads N jobs.json-shaped files (one per source, e.g. the daily
data/fresh-jobspy.json / fresh-linkedin-{all,cities,countries}.json / fresh-google.json snapshots)
and writes one merged jobs.json-shaped file. Output feeds `node index.js` for
CSV building + Telegram send (see .github/workflows/dedupe-jobs.yml) - this
script does not format or send anything itself, on purpose.

jobspy_scrape.py, linkedin_scrape.py, serpapi_scrape.py, their seen-jobs-*.json
ledgers, and their own Telegram sends are untouched by this.

Matching is deliberately conservative: company must match exactly after
normalization, location must resolve to the same bucket, and only the title
tolerates fuzz. A missed duplicate costs a little ranking credit; a wrong
merge silently drops a real job, which is worse.

Usage: python dedupe_sources.py file1.json file2.json ...  (writes merged.json)
Self-check: python dedupe_sources.py --self-check
"""

import json
import re
import sys
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import urlparse

# Title similarity floor (difflib ratio, 0-1). Below this, two postings at the
# same company/location are treated as different roles, not a rephrasing.
TITLE_SIMILARITY_THRESHOLD = 0.85

COMPANY_SUFFIXES = {"inc", "llc", "ltd", "limited", "group", "corp", "corporation", "co", "gmbh", "plc"}
REMOTE_WORDS = {"remote", "anywhere", "wfh"}
LOCATION_STOP_WORDS = {"in", "the", "for", "from", "home", "work", "fully", "100"}
# Boards that aggregate/redirect rather than host the application themselves.
# Anything else (greenhouse, lever, workday, ashby, ...) counts as "direct".
AGGREGATOR_DOMAINS = {"linkedin.com", "indeed.com", "glassdoor.com", "google.com"}


def normalize_company(name):
    tokens = re.sub(r"[^a-z0-9\s]", " ", (name or "").lower()).split()
    while tokens and tokens[-1] in COMPANY_SUFFIXES:  # only trailing legal suffixes
        tokens.pop()
    return " ".join(tokens)


def normalize_title(title):
    return re.sub(r"\s+", " ", (title or "").strip().lower())


def normalize_location(loc):
    raw = (loc or "").lower()
    tokens = [t for t in re.sub(r"[^a-z0-9\s]", " ", raw).split() if t]
    if any(t in REMOTE_WORDS for t in tokens):
        scope = [t for t in tokens if t not in REMOTE_WORDS and t not in LOCATION_STOP_WORDS]
        return "remote:" + " ".join(sorted(scope)) if scope else "remote:any"
    # non-remote: match on city only - first comma-separated segment, so
    # "Berlin" and "Berlin, Germany" land in the same bucket.
    city = raw.split(",", 1)[0]
    return " ".join(re.sub(r"[^a-z0-9\s]", " ", city).split())


def is_direct_link(url):
    if not url:
        return False
    host = urlparse(url).netloc.lower()
    host = host[4:] if host.startswith("www.") else host
    return not any(host == d or host.endswith("." + d) for d in AGGREGATOR_DOMAINS)


def is_duplicate(a, b):
    company = normalize_company(a.get("companyName"))
    if not company or company != normalize_company(b.get("companyName")):
        return False
    if normalize_location(a.get("location")) != normalize_location(b.get("location")):
        return False
    ratio = SequenceMatcher(None, normalize_title(a.get("title")), normalize_title(b.get("title"))).ratio()
    return ratio >= TITLE_SIMILARITY_THRESHOLD


def pick_link(a, b):
    """Keep whichever record points at a direct ATS link over an aggregator URL."""
    a_direct = is_direct_link(a.get("applyUrl") or a.get("link"))
    b_direct = is_direct_link(b.get("applyUrl") or b.get("link"))
    return b if (b_direct and not a_direct) else a


def dedupe(jobs):
    # ponytail: O(n^2) scan against each group's first member. Fine at the
    # tens-to-low-hundreds/day this pipeline runs at; bucket by
    # normalize_company() first if daily volume grows enough to matter.
    groups = []
    for job in jobs:
        for group in groups:
            if is_duplicate(group[0], job):
                group.append(job)
                break
        else:
            groups.append([job])

    merged = []
    for group in groups:
        primary = group[0]
        for other in group[1:]:
            primary = pick_link(primary, other)
        merged.append(primary)
    return merged


def load(paths):
    jobs = []
    for p in paths:
        path = Path(p)
        if not path.exists():
            print(f"  ! {p} not found, skipping", file=sys.stderr)
            continue
        rows = json.loads(path.read_text(encoding="utf-8"))
        print(f"  {p}: {len(rows)} rows")
        jobs.extend(rows)
    return jobs


def main():
    if len(sys.argv) < 2:
        print("usage: python dedupe_sources.py file1.json [file2.json ...]", file=sys.stderr)
        sys.exit(1)

    # one flat list from all sources together, so the dedupe pass below
    # compares every source against every other source, not pairwise.
    jobs = load(sys.argv[1:])
    merged = dedupe(jobs)
    print(f"{len(jobs)} total -> {len(merged)} after cross-source dedup")
    Path("merged.json").write_text(json.dumps(merged, ensure_ascii=False), encoding="utf-8")
    print("Wrote merged.json")


def self_check():
    linkedin_job = {"companyName": "Acme Group LLC", "location": "Remote - US",
                     "title": "Senior Frontend Developer", "link": "https://linkedin.com/jobs/view/1",
                     "applyUrl": "https://linkedin.com/jobs/view/1"}
    google_job = {"companyName": "Acme, Inc.", "location": "Anywhere in the US",
                  "title": "Senior Frontend Developer", "link": "https://google.com/jobs/xyz",
                  "applyUrl": "https://boards.greenhouse.io/acme/jobs/1"}
    different_office = {"companyName": "Acme Inc", "location": "Berlin, Germany",
                        "title": "Senior Frontend Developer", "link": "https://indeed.com/x",
                        "applyUrl": "https://indeed.com/x"}
    different_role = {"companyName": "Acme Inc", "location": "Remote - US",
                       "title": "Product Manager", "link": "https://indeed.com/y",
                       "applyUrl": "https://indeed.com/y"}
    berlin_no_country = {"companyName": "Acme Inc", "location": "Berlin",
                          "title": "Senior Frontend Developer", "link": "https://indeed.com/z",
                          "applyUrl": "https://indeed.com/z"}
    amsterdam_office = {"companyName": "Acme Inc", "location": "Amsterdam, Netherlands",
                         "title": "Senior Frontend Developer", "link": "https://indeed.com/w",
                         "applyUrl": "https://indeed.com/w"}

    assert normalize_company("Acme Group LLC") == normalize_company("Acme, Inc.") == "acme"
    assert normalize_location("Remote - US") == normalize_location("Anywhere in the US") == "remote:us"
    assert normalize_location("Berlin") == normalize_location("Berlin, Germany") == "berlin"

    assert is_duplicate(linkedin_job, google_job), "same company/location, fuzzed title must match"
    assert not is_duplicate(linkedin_job, different_office), "same company, different location must not match"
    assert not is_duplicate(linkedin_job, different_role), "same company/location, different role must not match"
    assert is_duplicate(different_office, berlin_no_country), "'Berlin' and 'Berlin, Germany' must now match"
    assert not is_duplicate(different_office, amsterdam_office), \
        "same company/title, different real city (Berlin vs Amsterdam) must still not match"

    merged = dedupe([linkedin_job, google_job, different_office, different_role])
    assert len(merged) == 3, "linkedin_job and google_job must collapse into one"
    winner = next(j for j in merged if normalize_company(j["companyName"]) == "acme"
                  and normalize_location(j["location"]) == "remote:us")
    assert winner["applyUrl"] == "https://boards.greenhouse.io/acme/jobs/1", \
        "must keep the direct ATS link over the LinkedIn aggregator URL"

    assert is_direct_link("https://boards.greenhouse.io/acme/jobs/1")
    assert not is_direct_link("https://www.linkedin.com/jobs/view/1")
    assert not is_direct_link("")

    print("self-check ok")


if __name__ == "__main__":
    self_check() if "--self-check" in sys.argv else main()
