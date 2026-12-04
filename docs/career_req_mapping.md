# Career pages without a Workday link: mapping to the exact Workday id

Research of 2026-12-04 for Fidelity, Wells Fargo, Cushman & Wakefield, Home Depot, Colliers, PwC, Humana, DaVita,
Chewy, Applied Materials and Protiviti. Code: `career_req_map.py`, tests: `test_career_req_map.py`.

## Finding 1: the id cannot be rebuilt from a career page

A Workday id in `data/state.json` is the whole externalPath, `/job/<location>/<title>_<req>[-N]`:

- the location part is Workday's internal location name at first posting (`985072-AL-Mobile---Thompson`,
  `STORE-SUPPORT-CENTER-ATLANTA---9090`, `AMD-India-Private-Limited`), not the text a career page shows;
- the title part is frozen at first posting and keeps its old wording after a retitle (Fidelity
  `Credit Risk Analyst` lives at `Analyst--Risk_...`, Wells Fargo `Associate, Investment Banking - Corporate Finance`
  at `Investment-Banking-Program-Associate---Corporate-Finance_...`);
- a repost counter `-N` is appended on many postings and appears nowhere on a career page.

Measured on the 1,038 queue rows of these 11 employers, using Workday's own title and location text (better input
than any career page): title slug matched 951, location slug matched 121, no repost counter on 830, and the whole id
matched only **100 (10%)**. Share of known ids that carry a repost counter: Fidelity 31%, PwC 33%, Chewy 31%,
Home Depot 16%, Wells Fargo 16%, Humana 14%, DaVita 12%, Applied Materials 11%, Cushman 10%, Colliers 8%,
Protiviti 20%.

So a rebuilt path would be wrong or a duplicate for most rows. It is not done anywhere.

## Finding 2: the req id joins exactly to known ids

The requisition id is the part of the path a career page can carry. `career_req_map.resolve` maps a req to the one
known id with that req, and returns None when there is no known id, more than one, or the req is not in the
employer's format. `python career_req_map.py --check` on the data of 2026-12-04:

| Employer | Known ids | Exact | Ambiguous (no row) | Wrong | Queue rows exact |
|---|---|---|---|---|---|
| Fidelity Investments | 1919 | 1827 | 92 | 0 | 199 of 208 |
| Wells Fargo | 7772 | 7722 | 50 | 0 | 248 of 249 |
| Cushman & Wakefield | 4652 | 4541 | 84 | 0 | 61 of 63 |
| Home Depot | 2090 | 2035 | 55 | 0 | 68 of 68 |
| Colliers | 425 | 413 | 12 | 0 | 71 of 71 |
| PwC | 7092 | 6773 | 319 | 0 | 231 of 243 |
| Humana | 1297 | 1251 | 46 | 0 | 45 of 48 |
| DaVita | 7957 | 7709 | 248 | 0 | 22 of 22 |
| Chewy | 519 | 508 | 11 | 0 | 19 of 19 |
| Applied Materials | 4093 | 3973 | 120 | 0 | 16 of 16 |
| Protiviti | 197 | 197 | 0 | 0 | 31 of 31 |

27 Cushman ids have one-off req codes outside the format and get no row.

A req with no known id is a new posting. Its exact id needs one Workday search for that req, the same call
`_workday_still_listed` in `job_scout.py` already makes (`searchText` = base req, match on `externalPath`). That is
one request per new relevant posting instead of a whole-board read, but it is still a Workday request: from the
runner it meets the same challenge. Wiring it into `workday_local.py` or the scout is left for after the sitemap work
merges, since it touches locked files.

Limit: while Workday cannot be read, closures are not seen, so a req whose old posting closed and came back as
`-1` joins to the old path until the next Workday read. Same req, no duplicate row, but the stored link is stale.

## Finding 3: where each career site carries the req

From search-engine results only (the sandbox cannot reach these hosts, so robots.txt and page bodies are unchecked
here). A probe on the laptop has to confirm each "page text" row before use.

| Employer | Career site and job URL shape | Req in URL? | Status |
|---|---|---|---|
| Wells Fargo | `www.wellsfargojobs.com/<lang>/jobs/r-584229/<slug>/` | Yes, `R-\d{6}` | Proven: R-584229 from a search result maps to its exact known id |
| Cushman & Wakefield | `careers.cushmanwakefield.com/<lang>/jobs/r333034/<slug>/` (`/fr/emplois/`) | Yes, `R\d{6}` | Proven: R333034, R331995, R334090 map to exact known ids |
| Protiviti | `careers.roberthalf.com/global/en/job/JR-255992/<slug>` (Phenom, shared with Robert Half) | Yes, `JR-\d{6}` | Partial: the one URL found was a Robert Half role, not on ProtivitiNA; the join returns None for it, as it should |
| Chewy | `careers.chewy.com/us/en/...` (Phenom) | No job URL seen | Partial: Phenom job JSON usually has a req field; probe must confirm it holds `R\d{5}` |
| PwC | `jobs.us.pwc.com/job/<city>/<slug>/932/<11 digits>` (TalentBrew) | No | Page text needed; careers.pwc.com job pages did not show in results |
| Applied Materials | `jobs.appliedmaterials.com/job/<city>/<slug>/95/<11 digits>` (TalentBrew) | No | Page text needed |
| Fidelity Investments | `jobs.fidelity.com/job-details/<8 digits>/<slug>` | No, the 8 digits are the site's own id (Workday reqs are 7 digits) | Page text needed |
| Home Depot | `careers.homedepot.com/job/<8 digits>/<slug>` | No, site id | Page text needed (`Req\d{6}`) |
| Humana | `careers.humana.com/job/<8 digits>/<slug>/` and `associatecareers.humana.com` | No, site id | Page text needed (`R-\d{6}`) |
| DaVita | `careers.davita.com` | No job page found | Unknown platform |
| Colliers | `careers.colliers.com/jobs` | No job page found | Unknown platform |

## Rule for the laptop probe

For each job page: take the req from the URL (`career_req_map.req_from_url`) or else from the page, accepting a value
only when it fully matches `career_req_map.REQ_FORMATS[employer]` and exactly one such value is labelled on the page
(`req_from_text`, or a JSON-LD `identifier` / Phenom `reqId` field). Never use the site's own job number. Then call
`resolve`; None means no mirror row. Record which label or field carried the req for each employer, and check a few
results against known ids before an employer is marked proven.
