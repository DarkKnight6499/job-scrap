# n8n mail flow: job emails to a private tracker

This folder holds an n8n workflow that reads application mail from your Gmail every 30 minutes, records each application and its outcome in a **private Google Sheet**, and sends job-scrap only two things:

- **applied queue ids** (nothing about outcomes) to `applied.json` on the `applied-ids` branch, which the scout reads so those queue rows show as applied;
- **pull requests** that add companies to `data/low_odds.json` when their rejection mail cites visa sponsorship.

Nothing is written to `main` directly. Rejections, interviews, dates and mail links stay in the Sheet.

## Files

| File | What it is |
|---|---|
| `job_mail_tracker.json` | The workflow to import into n8n. Generated: do not edit by hand. |
| `job_mail_tracker_errors.json` | Optional error workflow that pushes a failure to an ntfy topic. |
| `lib/mailtracker.js` | The rules: classify a mail, find the company and role, match a queue row, fold events into applications. |
| `build_workflow.py` | Builds both JSON files, inlining `lib/mailtracker.js` into the Code nodes. Run it after editing the library. |
| `tests/*.test.js` | `node --test n8n/tests/*.test.js`. `test_n8n_mail_tracker.py` runs them and checks the JSON is up to date. |

job-scrap side: `match_index.py` writes `docs/match_index.json` (about 5 MB) with each queue row's id, company, title, Workday tenant and requisition numbers, published with the queue page. `applied_overlay.py` applies `applied.json` in every scout run.

## How a mail is handled

1. **Search:** the Gmail query in the Config node (ATS senders plus subjects about applications or interviews), last 3 days. Mail already in the Events tab is skipped, so overlapping runs and a laptop that slept are both fine.
2. **Classify by rules, in order:** sponsorship rejection, rejection, assessment, interview, confirmation. A person writing about a role that no rule places, or an ATS "application update" that says nothing clear, goes to **Needs review**. Newsletters, job alerts, "your application was viewed" and interview feedback surveys are ignored. There is no AI step and no paid API.
3. **Match:** requisition number in the subject or body first (`R-0004521`, `JR108822`, `26969288`), then the Workday sender's tenant or the company name plus the closest job title (0.75 or better). LinkedIn mail uses the company LinkedIn names.
4. **Write:** every mail to **Events**; one row per application to **Applications** (status only moves forward: applied, assessment, interview, offer; a rejection closes it; an interview after a rejection reopens it with a note); companies that are in neither the queue nor `config.json` to **Untracked**.
5. **job-scrap:** new applied queue ids are added to `applied.json` (ids are never removed). A company is proposed for `low_odds.json` after one rejection with company-wide sponsorship wording, or two with wording tied to one role, and only while no other low-odds PR is open.

## Setup

1. **Google Sheet.** Create a private Sheet with four tabs and these header rows (row 1, exact names):
   - `Events`: `msg_id, thread_id, date, type, company, role, req_id, queue_id, match, in_index, sponsor_scope, from, subject, mail_link`
   - `Applications`: `app_key, company, role, req_id, queue_id, status, applied_on, last_update, last_type, sponsorship, match, mail_link, note`
   - `Needs review`: `msg_id, date, type, company, role, reason, subject, mail_link`
   - `Untracked`: `company, last_seen, example_role, example_subject, mail_link`

   Copy its id (the long part of the Sheet's address between `/d/` and `/edit`).
2. **The `applied-ids` branch.** Create it once from `main` on GitHub (branch menu, type `applied-ids`, "Create branch from main"). The flow refuses to write until it exists.
3. **Import.** In n8n: Workflows, Import from file, `n8n/job_mail_tracker.json`. Optionally import `job_mail_tracker_errors.json` too.
4. **Credentials** (picked in n8n, never stored in this repo):
   - Gmail node: a Gmail OAuth2 credential for your job inbox. Reading needs only the read-only scope.
   - The four Google Sheets nodes: a Google Sheets OAuth2 credential.
   - Every `GitHub:` node: a GitHub credential with a fine-grained token limited to this repo, with Contents and Pull requests set to read and write.
   - If you make your own Google OAuth client, publish it ("In production") so the sign-in does not expire after 7 days.
5. **Config node.** Paste the Sheet id into `sheet_id`. Check `index_url` opens in a browser (it is the queue page's address plus `match_index.json`; it appears after the first scout run that includes this change).
6. **First run by hand.** Set `lookback_days` to 30 for a backfill, click "Run once by hand", look at the Sheet, then set it back to 3.
7. **Errors (optional).** In the errors workflow, replace `PASTE_YOUR_NTFY_TOPIC`, then in the main workflow's settings choose it as the Error workflow.
8. **Activate** the main workflow. It runs every 30 minutes, about 1,440 runs a month.

## Where to run n8n

The flow talks only to Gmail, Google Sheets, GitHub and GitHub Pages, never to Workday, so the Cloudflare block on GitHub runners does not affect it. Self-hosting the free Community edition on the laptop works: n8n 2.x needs Node.js 24 (`npx n8n` or Docker), and the 3-day lookback covers time the laptop was off. n8n Cloud also works if you'd rather not keep it running.

## Changing the rules

Edit `lib/mailtracker.js`, add a case to `tests/mailtracker.test.js`, run `node --test n8n/tests/*.test.js`, then `python n8n/build_workflow.py` and re-import the JSON (or paste the new Code node contents). Test fixtures use made-up companies and people; never paste real mail into them.
