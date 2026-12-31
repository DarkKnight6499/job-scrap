# job-scrap

Free job discovery: polls public ATS job-board APIs (Greenhouse, Lever, Ashby,
SmartRecruiters, Workday, Oracle Recruiting Cloud, Personio, SuccessFactors RSS, iCIMS, Eightfold, Goldman Sachs's own site) for a curated
list of companies, filters by title/location keywords, flags explicit no-sponsorship
language in the description, and pushes a phone alert (ntfy) for anything
new. No paid scraping API, no LLM tokens.

Runs on a schedule via GitHub Actions (`.github/workflows/scout.yml`, every 30 min)
- no server or laptop required. State (`data/state.json`, `data/queue.json`)
is committed back to the repo after each run so the next run picks up where
the last one left off.

Every run also diffs each company's live listing against its queued entries:
a posting missing for two consecutive complete (unpaginated-cap) runs is
marked closed, a same-id reappearance is reopened, and a new id matching a
closed entry's (title, location) is recorded as a repost of it - alerting
again only if the prior posting had been auto-blocked and the new one isn't.

**No application-tracker integration.** Unlike a private companion version,
this build doesn't know what you've already applied to.

## Setup

1. Add a repo secret `NTFY_TOPIC` (Settings -> Secrets and variables ->
   Actions) with your own [ntfy.sh](https://ntfy.sh) topic string. Subscribe
   to that topic in the ntfy phone app to receive alerts. The topic is
   deliberately not committed to `data/config.json` since this repo is
   public - anyone who saw it in the repo could subscribe to your alerts.
   Each alert's main tap opens that job's own posting; a secondary
   "Open Jobs Tracker" button (`notify.tracker_url` in `data/config.json`)
   opens the full shared queue page instead.
2. Edit `data/config.json` - `companies` (each needs `ats` +
   the fields that ATS needs: `slug` for greenhouse/ashby/smartrecruiters/
   personio (the company subdomain in `https://<slug>.jobs.personio.de`),
   `host`/`tenant`/`site`/`search` for workday, `host`/`site`/`search` for
   oracle) and `filters` (`title_include`/`title_exclude`/`locations_include`).
3. Trigger a manual run from the Actions tab (`workflow_dispatch`) to confirm
   it works before waiting for the schedule.

## Sharing the queue (GitHub Pages)

Every scheduled run also regenerates `docs/index.html` and commits it, so the
same queue can be shared with someone else via a stable URL instead of
sending them a file. One-time setup: repo Settings -> Pages -> Source:
"Deploy from a branch" -> branch `main`, folder `/docs`. The page includes a
live client-side search box (comma = OR, space = AND) so different people
can filter the same shared data down to their own interests - nothing is
sent anywhere and each browser remembers only its own last search.

## Not covered list

The **Not covered** button on the shared page opens `not_covered.html`: every employer the scout cannot read yet,
with search, filters (NYC area, state, link type, reason, minimum H-1B filings, entry-level and green card filings),
sortable columns and a CSV download. Each name opens the employer's careers page (green tag), its home page when no
careers page was found (amber), or a web search for "<name> careers" when no website is on file (grey). Links live
in `data/not_covered_links.json`; refresh them with the careers-links workflow (change
`data/careers_links_trigger.txt` on a `claude/careers-links*` branch, or run it by hand). Locally:
`python not_covered_page.py docs/not_covered.html`.

`scan_not_covered.py scan` sweeps those links for job boards (including embed scripts) and records why each employer
still cannot be read; `scan_not_covered.py report` counts the reasons. Check a found board belongs to the employer
(venture firms link portfolio companies' boards) before adding it with `add_board.py`.

## Sponsor boards (`sponsor_boards.py`)

`data/sponsor_boards_found.jsonl` holds one row per H-1B sponsor job-scrap cannot read yet: every Not covered employer
(part 1) and the sponsors in `lca_candidates.json` that match neither list (part 2). Each row gives the website,
careers page, job system, board address and config fields, and the proof that the board belongs to the employer
(`proof_url` is the page on the firm's own site that links to it, or the board itself when it names the firm).
`status` is one of board_found, no_reader, own_page, email_only, linkedin_only, parent_board, already_polled,
closed_or_merged, not_found, blocked, unsure. Boards are not added to `config.json` from this file without a check.

The sandbox cannot open job sites, so the website reads run on GitHub (`sponsor-boards.yml`: change
`data/sponsor_boards_trigger.txt` on a `claude/sponsor-boards*` branch; a `names: A|B` line limits the run).
Hand research rows live in `data/sponsor_research/`, websites found by search in `data/sponsor_research_sites.json`,
and the raw scans in `data/sponsor_scan/`. Rebuild the file with

```
python sponsor_boards.py merge data/sponsor_scan/scan_run1.jsonl data/sponsor_scan/scan_run2.jsonl \
    --research data/sponsor_research/[ABRH]*.jsonl --proved data/sponsor_scan/proved_run*.jsonl \
    --sites data/sponsor_research_sites.json --hints data/sponsor_research/S*.sites.jsonl
python sponsor_boards.py report
```

`scan --status unsure --recheck` rereads the unsure rows with their About and Contact pages and accepts looser identity
evidence: the firm's distinctive word in the domain and page title of a finance site that shows an H-1B worksite city, or
the domain of the firm's own H-1B contact email with that word or city. Pass the result to `merge --upgrade`; it only
replaces an unsure or blocked row with a better proven one. Rows judged by hand go in `data/sponsor_research/H*.jsonl`.

Own-page employers (status own_page) are read with job_scout's generic `careers_page` reader: `careers_watch.py probe
--sponsor data/sponsor_boards_found.jsonl` prints what the reader sees on each careers page, and `careers_watch.py
candidates <logs>` writes `data/sponsor_careers_page_candidates.json`, the config entries for pages it can read. Nothing
goes into `config.json` until a person checks the list. Workflow `sponsor-followups.yml` runs the probe and the recheck
(change `data/sponsor_followups_trigger.txt` on a `claude/sponsor-boards*` branch).

`data/sponsor_blocked.json` lists the sponsors whose sites still refuse automated reads, with what blocked each one and
the laptop commands to read them once more with plain requests (2 at a time, stopping on a bot check or HTTP 429).

## Employer-wide sponsorship policies

Some employers publish a sponsorship policy that their postings never repeat. EY's
[early careers guidance](https://www.ey.com/en_us/careers/early-careers-application-timelines-and-guidance)
says most campus roles need US work authorization now and later without sponsorship,
and lists the groups that may sponsor (Quantitative Advisory Services,
EY-Parthenon Quantitative Finance and Economics, and others).

`data/sponsor_policies.json` holds each such policy per board: the default for postings
that say nothing (`default_status`), and per exception group the title words that place
a posting in it. Exception titles become **Unclear** with a green **H1B group exception**
tag (hover for the group); other silent postings take the default. A posting's own
wording always wins, and every run re-checks open rows, so editing the file updates rows
already in the queue. Only public policy text goes in this file: the repo is public.

## Campus boards on Workday (laptop)

Many banks and insurers post campus and early-careers roles on a second Workday site
under the same tenant (`Campus`, `EarlyCareers`, `MUFG-EarlyCareers`, ...). GitHub
runners can't test Workday (Cloudflare), so `campus_probe_local.py` runs on the laptop:
for each finance employer on Workday in `config.json` it tries the usual campus site
names, at 1 request a second, and writes `campus_probe_report.md` (sites that answer
with jobs, and how many of their titles pass the filters).

```
py -3 -X utf8 campus_probe_local.py            # report only (about 2 hours; stop and rerun to resume)
py -3 -X utf8 campus_probe_local.py --apply    # also add hits as "<Company> Campus" on a pushed branch
```

`--apply` works in a separate git worktree on `origin/main`, so the working copy and the
Workday loop are untouched; it adds only sites with at least one matching title,
validates the config and pushes `campus-boards-<date>` for a PR. `--names "TD Bank"`
probes named employers, `--all` every Workday employer, `--max N` a batch.

## Laptop Workday loop (`workday_local.py`)

Workday refuses about one hourly run in three on GitHub, so a home machine reads what those runs missed and pushes
it to the `workday-local` branch. Rules, all in the config block at the top of the file:

- A board GitHub read in full in the last 12 hours (`last_success` in `health.json`) is skipped. A `health.json` older
  than 3 hours skips nothing.
- On a skipped board only missing descriptions are read, at most twice a day. A row with its description and an exact
  date is finished.
- A board tried here waits 4 hours. Citi and PNC are read every 3 hours.
- Two refused boards in a row: rest 10 minutes, then 30 if refusals come straight back. Passes start at least 10
  minutes apart.

### Career-site fallback boards (Barclays and others)

About 90 Workday employers in `config.json` carry a `mirror` (their own career site: TalentBrew, Phenom or a sitemap).
GitHub reads the mirror first because Workday often refuses the runner.

- **Counts are after filtering.** A TalentBrew mirror opens only the postings that already pass your title and
  location filters, so a run reports about 15 Barclays rows while boards read in full (Goldman Sachs, Morgan Stanley,
  Citi, Deutsche Bank) report 780 to 1,080 before filtering. The numbers are not comparable; a small mirror count
  does not mean missed roles.
- **Closed roles drop off only on a Workday read.** A mirror read is always marked incomplete, so it adds postings but
  never closes one. Closed roles for these employers leave the queue when this laptop loop reads the Workday board
  itself (`last_success` in `health.json` shows when that last happened).

## Low-odds companies

`data/low_odds.json` lists companies where an application is unlikely to go
anywhere. Their jobs stay in the queue but
get an amber **Low odds** tag, sort to the bottom of their table, say
`| low odds` in alerts, and can be hidden with the **Hide low odds** chip.

To add a company, copy one entry in that file and edit it:

```
{"name": "Acme Bank", "aliases": ["Acme Financial"]}
```

`name` and `aliases` are matched against the queue's company names ignoring
case, so add an alias for each spelling the queue uses. Delete an entry to
remove the tag. The change shows on the next scheduled run, or locally with
`python job_scout.py --queue --all --html queue.html`.

## Local use

```
python job_scout.py --check      # per-company job/match counts, no state change
python job_scout.py --dry-run    # show what would queue/alert, no state change
python job_scout.py              # normal run
python job_scout.py --queue      # show the triage queue
python job_scout.py --queue --all --html queue.html   # write the same page written to docs/index.html
```

## Laptop checks

Checks the GitHub runner cannot make (it is refused by Workday, iCIMS, Jibe and some career sites) run from the laptop in one
command. It writes `laptop_report/REPORT.md`; a stopped run resumes at the next unfinished step the same day.

```
py -3 -X utf8 laptop_checks.py           # every step, report in laptop_report/REPORT.md
py -3 -X utf8 laptop_checks.py --push    # also push the report to branch laptop-report-<date>
py -3 -X utf8 laptop_checks.py --fix --push   # also apply the results on branch laptop-fixes-<date> and push it
```

`--fix` takes the campus boards with passing titles (`campus_probe_report.json`) and the proven career-site mirrors
(`laptop_report/career_*_proposals.json`), writes them into `data/config.json` on a new branch built from `origin/main`
in a temporary worktree, runs `validate_config.py` and the tests there, and commits only if both pass. The checkout the
laptop loop runs from is not switched. A company that already has a different mirror is listed in the report, not
changed. Without `--push` the branch stays local; the last line of `laptop_report/fixes.log` gives the push command.

## Dedup against your own application tracker (optional, local only)

The scheduled scraper itself has no application-tracker integration (see above) - it doesn't
know what you've applied to, on purpose, since this repo is public. `dedup_applied.py` +
`identity_lib.py` are an optional add-on that runs entirely on your own machine: point it at
your own tracker (a `.csv` or `.xlsx`, one row per application) and it writes a local HTML copy
of `data/queue.json` with anything you've already applied to filtered out. Nothing from your
tracker is ever written back into `data/`, committed, or sent anywhere.

**Setup:**

1. Clone or fork this repo and make sure you can already run `python job_scout.py` locally
   (see Local use above) - `dedup_applied.py` reads `data/queue.json` that produces.
2. Open `dedup_applied.py` and edit the `CONFIG` block at the top:
   - `APPLICATIONS_FILE` - path to your tracker (`.csv` needs no extra dependency; `.xlsx`
     needs `pip install openpyxl`).
   - `COMPANY_COL`, `ROLE_COL`, `LOCATION_COL`, `LINK_COL` - your tracker's actual column
     headers (set `LINK_COL = None` if you don't track a link per row).
   - `STATUS_COL` and `APPLIED_STATUSES` - which column holds a status, and which values in
     it mean "I've applied" (set `STATUS_COL = None` to treat every row in the file as applied).
   - `OUTPUT_HTML` - where to write the result (defaults to `job_scrap_dedup.html` next to
     this script; already covered by `.gitignore` so it's never committed by accident).
3. Run it:
   ```
   python dedup_applied.py
   ```
   It prints how many tracker rows it loaded and how many queue entries were kept vs. dropped,
   then writes `OUTPUT_HTML` - open that file directly in a browser.
4. Re-run it any time after `job_scout.py` updates `data/queue.json` (for example, on the same
   30-min schedule as the scraper via your OS's task scheduler / cron) to keep the view current.

Matching logic (`identity_lib.py`): a queue entry counts as "already applied" if its Link
matches one of your rows' Link, or - when either side has no Link - if Company + Role Title +
Location match. This is the same fallback the private companion version uses, so results are
identical to it when pointed at the same tracker.
