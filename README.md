# scrapper-automation

Three scrapers, one shared filter/CSV/Telegram tail, plus a daily cross-source merge.
Everything runs on GitHub-hosted runners, dispatched daily by two Claude cloud routines,
with a manual *Run workflow* button on each. No server needed; see [docs/scheduling.md](docs/scheduling.md).

| Workflow | Source | Scraper | Ledger |
|---|---|---|---|
| `jobspy.yml` (08:20 UTC) | Indeed + Glassdoor, 12 EU countries, deep markets per city | python-jobspy | `data/seen-jobs.json` |
| `linkedin.yml` (05:20 UTC cities, 08:20 UTC countries) | LinkedIn, same locations; scheduled as `tier=cities` + `tier=countries` ~3h apart, `tier=all` for manual runs | python-jobspy | `data/seen-jobs-linkedin.json` |
| `google-jobs.yml` (08:20 UTC) | Google Jobs, 8 of those countries, country-level (no NO/LT/LV/PL: SerpApi cap) | SerpApi (stdlib only) | `data/seen-jobs-google.json` |
| `dedupe-jobs.yml` (auto, when the last source completes) | merges snapshots changed since the last merge; safe to re-dispatch | `dedupe_sources.py` | — |

## Flow

Scrape → drop already-seen (per-source ledger, committed back) → write `jobs.json`
→ `node index.js jobs.json`: collapse same title+company across cities of one country (locations joined
with ` | `) → stack reject (Salesforce/SAP/Magento/Dynamics/Sitecore/AEM, or WordPress/PHP with no
React/Next/TS; each logged as `REJECT stack [...]` in the run log; Angular/Vue/Svelte-led
roles are kept and only flagged as a mild negative) → language reject: descriptions written mostly in German/Dutch/Polish/Czech
(stopword ratio vs English), plus required-language phrases (DE/NL/SV/NO/DA/PL/CS) that sit
in a requirements section or read as a requirement; nice-to-have/benefits sections and
"... is a plus" wording pass; logged as `REJECT lang [...]`) → pre-filter (frontend keywords, language check) → CSV
(13 columns; `flags` marks hard start-date / fixed-term / must-reside-in wording and
Angular/Vue/Svelte-led roles,
informative only, never an exclusion) → summary + CSV to Telegram. The merge workflow fuzzy-dedupes
every snapshot changed since the last merge and sends one combined CSV.

Every scraper appends one `date,source,location,count` row per location to
`data/counts-<source>.csv` (committed back). Read those to decide which
country-level market earns a per-city split, and to tell a soft block
(zeros where there used to be rows) from a quiet market.

Countries, per-city splits and the Google Jobs subset live in `markets.py`;
search terms and `HOURS_OLD` in the constants at the top of each scraper.
Every script has a fast offline check: `python <script>.py --self-check`,
`python markets.py` and `node index.js --self-check`.

## Manual step

Upload CSV to Claude Project for AI scoring and filtering.

## Env vars (GitHub Actions secrets)

- TELEGRAM_BOT_TOKEN — Telegram bot token
- TELEGRAM_CHAT_ID — Target chat ID
- SERPAPI_KEY — SerpApi key (Google Jobs pipeline)
