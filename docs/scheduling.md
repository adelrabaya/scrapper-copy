# Pipeline scheduling

## Current setup (2026-12): GitHub-hosted runners + Claude routines

The self-hosted runner (the Debian laptop) is gone, so every workflow runs on
GitHub's own `ubuntu-latest` runners. This repo is public, so Actions minutes
on standard runners are free.

Two Claude cloud routines, separate from the original repo's two, start the
day. They run in Anthropic's cloud, not on any machine you own:

| UTC (Asia/Hebron) | Routine | Dispatches |
|---|---|---|
| 05:20 (08:20) | `Job scrapers - LinkedIn cities (05:20) - copy` | `linkedin.yml` tier `cities` |
| 08:20 (11:20) | `Job scrapers - daily dispatch - copy` | `jobspy.yml`, `linkedin.yml` tier `countries`, `google-jobs.yml` |
| when the last source finishes | (no routine) `dedupe-jobs.yml` via `workflow_run` | merged CSV |

Each routine dispatches, confirms each run started, and stops. It doesn't
wait: the rest of the chain needs no scheduler. Every source sends its own
Telegram CSV when it finishes, and the merge fires itself after the last one.

**Why not GitHub cron (tried 2026-12-12).** The schedules were added
with this move and did not fire at all on their first day (05:23 to 08:37 UTC,
nothing by 13:48). That matches the August history below. The crons were
removed again, so the routines are the only scheduler.

**One scheduler only.** Never add a `schedule:` back while these routines are
on, and never point the original repo's routines here too: `google-jobs.yml`
would run twice a day and blow the SerpApi free tier (budget below). The
original routines still target `adelrabaya/scrapper-automation`; if that repo's
runs come back with the same `SERPAPI_KEY`, the two repos together spend
16 calls/day.

**Dispatch mechanism in the routine sandbox.** `gh api -X POST
repos/adelrabaya/scrapper-copy/actions/workflows/<file>/dispatches -f ref=main`
works from a cloud session (verified 2026-12-12). The GitHub MCP tools
described below are the fallback.

**LinkedIn on hosted IPs.** LinkedIn rate-limits per IP. One GitHub runner
gets about 45 description requests before it is blocked for the rest of the run,
and a single-runner cities run then retried until its 3h timeout (lost
2026-12-19/20/22). So `linkedin.yml` fans out: 8 matrix jobs, each a fresh
runner with its own IP, take every 8th query and fetch descriptions only for
their own new jobs (paced, 429 backoff). One `combine` job merges the shard
files and does the once-only work: seen ledger, count log, filter, Telegram,
push. A failed shard costs only its own locations. Jobs whose description
still could not be fetched are judged on the title alone in `index.js`, and the
CSV's `flags` column marks them *no description*. Glassdoor (Germany,
Netherlands, Austria only) 403s every request from hosted IPs; Indeed carries
those countries.

**Manual run, without a laptop:** GitHub web or mobile app → Actions → pick
the workflow → *Run workflow* (choose the tier for LinkedIn). Or fire a
routine from <https://claude.ai/code/routines>. With `gh` anywhere:

```bash
gh workflow run jobspy.yml -R adelrabaya/scrapper-copy
```

`dedupe-jobs.yml` still fires itself when the last source finishes.

**Required repo secrets** (Settings → Secrets and variables → Actions):
`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` (keep the leading `-` of a group
ID), `SERPAPI_KEY`.

---

*Everything below is the history of the August–December setup (Claude routines
dispatching to a self-hosted runner), kept for the reasoning.*

How the four job-scraper workflows get triggered, why they no longer use GitHub's
`schedule:` cron, and what to do when something looks wrong.

## Why this changed

GitHub never ran these pipelines on time. Measured start delay for `jobspy.yml`
against its `17 5 * * *` cron:

| Date | Run created (UTC) | Delay |
|---|---|---|
| 2026-07-27 | 08:48 | 3h31m |
| 2026-08-03 | 08:43 | 3h26m |
| 2026-08-14 | 06:45 | 1h28m |
| 2026-08-22 | 05:45 | 0h28m |
| 2026-08-26 | 05:51 | 0h34m |
| **2026-08-27** | **16:33** | **11h16m** |
| 2026-08-28 | never fired | — |

On 2026-08-27 all four workflows shifted together (16:33 / 16:44 / 16:54 / 17:41
UTC), which is what produced the 7–8 PM local runs. On 2026-08-28 the cron had
still not fired 4h35m past its time.

Two facts rule out anything in this repo as the cause:

- The crons were never touched. `17 5 * * *` was set on 2026-07-25 (`ab73370`)
  and no workflow file was edited after 2026-08-01.
- On every run, `createdAt == startedAt` exactly. The run record did not exist
  until the moment it started, so the delay is entirely in GitHub *dispatching
  the schedule event* — not in waiting for a runner. That rules out runner
  availability, the Actions minutes quota, and the workflow YAML.

This is a known, worsening platform issue, not an account problem: community
discussions [#156282](https://github.com/orgs/community/discussions/156282)
(delays escalating since Feb 2026) and
[#201738](https://github.com/orgs/community/discussions/201738) ("delayed 8–14
hours, one day dropped entirely"). GitHub documents `schedule` as best-effort
and says runs may be dropped under load. Changing the cron minute does not
help — both threads report trying it.

## The decision: one scheduler, not two

The crons were removed rather than kept as a backup. Running both a cron and an
external trigger would fire each pipeline twice a day, and **`google-jobs.yml`
cannot afford that**:

```
8 locations x 1 search term x 1 call = 8 SerpApi calls per run
8 x 31 days                          = 248 calls/month
SerpApi free tier                    = 250 calls/month
```

That is the entire budget with 2 calls to spare. One duplicate run in a month
goes over. (`google-jobs.yml`'s header used to claim one call per run — stale
since the 8-location expansion in `bbf1bd1`, and now corrected.)

Secondary reason: this is a private repo, so Actions minutes are metered.
Current usage is ~38.5 min/day (LinkedIn ~30, JobSpy ~6, Google ~2, dedupe ~0.5)
≈ 1,150 min/month. Double-triggering would put it near 2,300 and past the
2,000-minute tier.

**The tradeoff, stated plainly:** the external scheduler is now a single point
of failure. If it stops, scraping stops silently. What blunts it: `HOURS_OLD=48`
in `jobspy_scrape.py` means one missed day loses no listings, and a missed day
can be recovered with three manual commands (below).

## How it works now

All four workflows are `workflow_dispatch:` only. Two **Claude cloud routines**
run in Anthropic's cloud — not on your machine, so they run with the laptop off:

| UTC (Asia/Hebron) | Routine dispatches | Takes |
|---|---|---|
| 05:20 (08:20) | `linkedin.yml` with `tier=cities` (19 per-city queries) | ~50 min |
| 08:20 (11:20) | `jobspy.yml`, `linkedin.yml` with `tier=countries` (6 queries), `google-jobs.yml` | ~12, ~16, ~1 min |

Each routine reports one line per workflow with its run URL, then stops.

LinkedIn is split so its ~65 minutes of requests do not come from one GitHub IP
in one go - the pattern LinkedIn soft-blocks. Tier 1 runs 3 hours *earlier*,
rather than Tier 2 later, so the day's single merge still lands at ~08:40 UTC.

`dedupe-jobs.yml` is not dispatched by either routine. A `workflow_run` trigger
fires it whenever any source completes, and it merges only when no other source
is still running, so whichever finishes last triggers the one merge. It skips
the cities tier outright (`linkedin.yml`'s `run-name` ends `(cities)`), since
that finishes ~06:10 with the rest of the day still to come; its snapshot rides
along in the ~08:40 merge. A "not my turn" run ends with the `merge` job
skipped, and the merge only counts runs whose `merge` job succeeded as "last
merge", so skipped runs never hide a snapshot.

**Why not the routine (until 2026-10-04 it polled, then dispatched the merge).**
The cloud sandbox blocks a foreground `sleep`, so the routine backgrounded its
sleeps, then polled again immediately and counted each poll as five minutes.
On 2026-10-04 it decided its 90-minute cap had passed about 3 minutes after the
dispatches went out, and skipped the merge while all three sources went on to
succeed. A workflow trigger has no clock to get wrong.

**Unsplit run.** `tier=all` (the default) still runs all 25 queries in one go,
~65 min. Its completion merges like any other source.

`dedupe-jobs.yml` merges only snapshots that changed since the last successful
merge, so firing it early leaves the late sources for the next merge instead of
this one. The old design guessed a fixed 30-minute offset behind the last
source's cron; that assumption broke on 2026-07-30 and again on 2026-08-27.
Triggering on actual completion removes the guess.

The routine is told to dispatch each workflow exactly once and never to retry a
failure, because a retry of `google-jobs.yml` costs 8 SerpApi calls. It also has
no `Write`/`Edit` tools — it can trigger the pipelines but not modify the repo.

### Concurrent pushes

The old cron times were staggered 20 minutes apart specifically so the pipelines
would not push to `main` at the same instant. Dispatching all three together
removes that stagger, and on the first run under the new scheme (2026-08-28)
`jobspy.yml` failed exactly there: it was the only workflow whose persist step
was a bare `git push` with no rebase, so Google Jobs' push beat it and its own
was rejected. The scrape itself had succeeded, only the ledger commit was lost.

All three source pipelines now share the same persist tail: rebase, push, retry
up to three times with a backoff. A content conflict is not possible because
each pipeline writes its own disjoint ledger files (`seen-jobs.json`,
`seen-jobs-linkedin.json`, `seen-jobs-google.json`); the only thing that races
is the branch tip, which a rebase clears.

Note the ordering inside each workflow: Telegram is notified *before* the ledger
is persisted. A failed push therefore means those jobs were already sent but not
recorded, so the next run re-sends them once. Annoying, not lossy.


## How dispatch actually works from the sandbox

This took three probe runs to establish, so it is written down rather than
rediscovered later. Inside a Claude cloud session:

- **`gh` is not installed.** Every `gh` command returns `command not found`
  (exit 127). The first version of this routine was built on `gh workflow run`
  and would have failed silently at its first scheduled fire.
- **`curl` to `api.github.com/repos/...` is blocked.** Not by GitHub - by the
  sandbox's own proxy, which injects `GitHub access is not enabled for this
  session. An org admin must connect the Claude GitHub App for this
  organization.` The `GH_TOKEN` in the environment is real and healthy
  (`X-Oauth-Scopes: admin:public_key, gist, read:org, repo`, and
  `GET /user` returns 200) - only the repo endpoints are intercepted. Do not
  chase this as a permissions problem; it is not one, and no org admin action
  is needed.
- **The GitHub MCP tools work.** They are deferred, so they must be loaded
  first with a single `ToolSearch` call. `mcp__github__actions_run_trigger`
  takes `method='run_workflow'`, `owner`, `repo`, `workflow_id` (the workflow's
  *filename*, e.g. `jobspy.yml`), and `ref`.

The routine's `allowed_tools` must therefore list `ToolSearch` and the
`mcp__github__*` tools. Without them the tools exist but cannot be called.

## The dispatch probe

`ping.yml` is a dispatch-only workflow that echoes a few lines and exits. It
spends no SerpApi quota and sends no Telegram messages, which makes it the only
safe way to answer "can the scheduler start a run at all?" - every other
workflow here has real side effects.

Fire it whenever the scheduler changes or stops working:

```bash
gh workflow run ping.yml          # locally
```

or from a cloud routine via `mcp__github__actions_run_trigger` with
`workflow_id='ping.yml'`.

## Setup status: done and verified

**Workflows** (commits `3b923d1`, `14192e1`, `11e2989`):

- `schedule:` removed from all four pipelines; `workflow_dispatch:` kept.
- All three source pipelines given a rebase-and-retry persist step, so losing
  the 20-minute cron stagger cannot cost a ledger update.
- `google-jobs.yml`'s stale SerpApi budget comment corrected.
- `ping.yml` added as the no-op dispatch probe.

**Routine**: `Job scrapers - daily dispatch`, id `trig_01McS8r8wUuekisixkvABro4`,
cron `20 8 * * *` UTC, model `claude-sonnet-5`, no MCP connectors attached
(they default to *all* of them; they were cleared, since Claude can call any
tool from an attached connector without asking during a run).

<https://claude.ai/code/routines/trig_01McS8r8wUuekisixkvABro4>

**Routine 2** (added 2026-10-04 for the LinkedIn split): `Job scrapers - LinkedIn
cities (05:20)`, id `trig_01HSfjYsPcRbMpfjTmihEFS9`, cron `20 5 * * *` UTC,
dispatches only `linkedin.yml` with `tier=cities`. Routine 1 now dispatches
`linkedin.yml` with `tier=countries`. Neither dispatches `dedupe-jobs.yml`.

<https://claude.ai/code/routines/trig_01HSfjYsPcRbMpfjTmihEFS9>

**Verified end to end on 2026-08-28.** A cloud run fired at 11:14:54Z
dispatched `ping.yml`; the run was created at 11:15:11Z, 17 seconds later, with
`event=workflow_dispatch`, `actor=adelrabaya`, `ref=refs/heads/main`,
conclusion `success`. Exactly one run, no side effects.

What is *not* yet proven: a full four-workflow run through the real pipelines
on the routine's own schedule. The first of those is 2026-08-29 05:20 UTC.
Check it that morning.

Getting here needed one manual step, for the record: `/web-setup` in the CLI,
which syncs the local `gh` token to the claude.ai account. Before that, routine
creation failed with `403 You don't have access to a repository this routine
uses`. Installing the Claude GitHub App is *not* the fix - per the docs, app
installation drives PR webhooks and "is not a session-level access control".

## Day-to-day

**Where to look:** routine runs at <https://claude.ai/code/routines>; workflow
runs in the repo's Actions tab or `gh run list --limit 8`. To test only whether
dispatch works, fire `ping.yml` rather than a real pipeline.
runs in the repo's Actions tab or `gh run list --limit 8`.

**Manual run** (the fallback for any missed day):

```bash
gh workflow run jobspy.yml
gh workflow run linkedin.yml          # or -f tier=cities, then -f tier=countries >=3h later
gh workflow run google-jobs.yml
# dedupe-jobs.yml fires itself once the last of these completes (~65 min)
```

Dispatch is immediate — on 2026-08-28 these three were created at 09:52:13,
09:52:15 and 09:52:17 UTC and started within seconds, against a cron that was
by then 4h35m late and never fired. That gap is the whole point of this change.

**Missing a day is survivable.** `HOURS_OLD=48` overlaps the window, so the next
run picks up what the missed one would have found. Do not "catch up" by running
`google-jobs.yml` twice — that is 16 SerpApi calls and there is no room for it.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Routine create/run → `403 ... access to a repository` | Claude GitHub App lacks this private repo | Setup step 1 |
| Routine runs but dispatch fails | Sandbox token lacks `actions: write` | Add a fine-grained PAT with Actions: read/write as a routine secret |
| Pipelines ran, no Telegram message | Normal — nothing new passed the filter | Check `data/fresh-*.json` for that day |
| A pipeline fails on "Persist seen jobs" | Push race with a sibling pipeline | Should self-heal via the retry; if it still fails, re-run that one workflow |
| Routine run says `gh: command not found` | `gh` is absent from the sandbox | Use the `mcp__github__*` tools; see the dispatch section above |
| Routine sees `GitHub access is not enabled for this session` | Sandbox proxy blocks curl to `/repos/...` | Not a permissions problem. Use the MCP tools, not curl |
| Routine creation returns `403 ... access to a repository` | claude.ai has no GitHub token for this repo | Run `/web-setup` in the CLI |
| Nothing ran and the routine log is empty | Routine paused, or a daily run cap | Check the routine page; `RemoteTrigger get` shows `enabled` and `next_run_at` |
| Same jobs sent to Telegram twice | A previous run sent but failed to persist its ledger | Expected once, self-corrects on the next successful run |
| Dedupe merged only some sources | It only merges snapshots changed since the last successful merge | Dispatch it again once the missing source has pushed; nothing is re-sent |
| SerpApi returning quota errors | Over 250/month — a duplicate run happened | Wait for reset; check for a stray `schedule:` or a second scheduler |

## Reverting

If the routine turns out worse than the delayed crons:

```bash
git revert 3b923d1 && git push
```

That restores all four `schedule:` blocks at their original times. Disable the
Claude routine first, or you are back to double runs and over SerpApi budget.
