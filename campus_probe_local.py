#!/usr/bin/env python3
"""Finds campus and early-careers boards that finance employers host on Workday, from this machine (2026-12-19).

GitHub runners are challenged by Cloudflare on Workday, so a campus site can only be tested from a home IP. For every
Workday employer in config.json that looks like finance (or every one, with --all), this tries the usual campus site
names on the employer's own Workday tenant (Campus, EarlyCareers, University, Students, <tenant>_Campus, ...). A site
that answers with jobs and is not already in config.json is a hit. Hits are written to campus_probe_report.json and
campus_probe_report.md (send either back, or use --apply).

  py -3 -X utf8 campus_probe_local.py                 probe, write the report, change nothing else
  py -3 -X utf8 campus_probe_local.py --apply         also add each hit with matching titles as "<Company> Campus" on a
                                                      new branch campus-boards-<date> and push it (a PR is opened there)
  py -3 -X utf8 campus_probe_local.py --max 20        only the first 20 employers not probed in the last 14 days
  py -3 -X utf8 campus_probe_local.py --names "TD Bank" "Fannie Mae"

It reads at --rate requests a second (default 1, the laptop loop's pace) and remembers which employers it tried in
campus_probe_state.json, so a stopped run picks up where it left off. Failures (errors, bot checks) go to the report's
"failed" list and are tried again next run. Running it beside workday_local.py is fine at the default rate.
"""
import argparse
import json
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import date, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO))
import job_scout as js  # noqa: E402
import add_board  # noqa: E402

CONFIG = REPO / "data" / "config.json"
STATE = REPO / "campus_probe_state.json"
REPORT_JSON, REPORT_MD = REPO / "campus_probe_report.json", REPO / "campus_probe_report.md"
RETRY_DAYS = 14  # an employer probed with no failure is tried again after this many days
SAMPLE_TITLES = 12

# Site names campus boards use on Workday tenants already in config.json (Campus, Students, MUFG-EarlyCareers,
# RBCEARLYTALENT1, abcampuscareers, Blackstone_Campus_Careers) and their common variants.
SITE_NAMES = [
    "Campus", "Campus_Careers", "CampusCareers", "Campus-Careers", "Campus_Recruiting", "CampusRecruiting",
    "Early_Careers", "EarlyCareers", "Early-Careers", "Early_Career", "EarlyCareer", "Early_Talent", "EarlyTalent",
    "University", "University_Careers", "UniversityCareers", "University_Recruiting", "Students", "Student",
    "Students_and_Graduates", "Graduates", "Graduate", "Graduate_Programs", "College", "Internships", "Interns",
]
TENANT_PATTERNS = ["{t}_Campus", "{t}Campus", "{t}-Campus", "{t}_Campus_Careers", "{t}campuscareers", "{t}_EarlyCareers",
                   "{t}-EarlyCareers", "{t}EarlyCareers", "{t}_Early_Careers", "{T}EARLYTALENT", "{t}_University"]
FINANCE_RE = re.compile(
    r"bank|banc|capital|financ|insur|asset|invest|mutual|\blife\b|trust|securit|credit|fund|market|reserve|mortgage|"
    r"fannie|freddie|fhlb|morgan|citi\b|barclays|mizuho|santander|pnc|truist|state street|northern|fidelity|prudential|"
    r"\baig\b|guardian|nationwide|travelers|hartford|allstate|tiaa|blackrock|blackstone|kkr|apollo|carlyle|wellington|"
    r"pimco|invesco|franklin|nuveen|voya|lincoln|principal|ameriprise|raymond james|schwab|jefferies|lazard|houlihan|"
    r"stifel|nasdaq|\bcme\b|cboe|s&p|moody|morningstar|msci|factset|deloitte|accenture|protiviti|\brsm\b|crowe|"
    r"\bfti\b|\baon\b|marsh|gallagher|willis|chubb|zurich|swiss re|munich|\baxa\b|allianz|liberty|usaa|discover|"
    r"synchrony|\bally\b|keybank|regions|huntington|m&t|fifth third|citizens|\btd\b|rbc|mufg|nomura|smbc|natixis|"
    r"bnp|hsbc|ubs|deutsche|guidehouse|sallie|federal", re.I)


def site_candidates(c):
    """Campus site names to try on this employer's tenant, minus the sites config.json already reads there."""
    t = c["tenant"]
    names = SITE_NAMES + [p.format(t=t, T=t.upper()) for p in TENANT_PATTERNS]
    have = {s.lower() for s in (c["site"] if isinstance(c["site"], list) else [c["site"]])}
    out, seen = [], set()
    for n in names:
        if n.lower() not in have and n.lower() not in seen:
            seen.add(n.lower())
            out.append(n)
    return out


def configured_sites(companies):
    """(host, tenant, site) lowercased for every Workday board in config.json, so a hit already read is skipped."""
    out = set()
    for c in companies:
        if c.get("ats") == "workday":
            for s in c["site"] if isinstance(c["site"], list) else [c["site"]]:
                out.add((c["host"].lower(), c["tenant"].lower(), s.lower()))
    return out


def targets(companies, names=None, everything=False):
    wd = [c for c in companies if c.get("ats") == "workday" and c.get("host") and c.get("tenant")]
    if names:
        wanted = {n.lower() for n in names}
        return [c for c in wd if c["name"].lower() in wanted]
    seen, out = set(), []
    for c in wd:
        key = (c["host"].lower(), c["tenant"].lower())
        if key in seen or (not everything and not FINANCE_RE.search(c["name"])):
            continue
        seen.add(key)
        out.append(c)
    return out


class BotCheck(Exception):
    pass


MISSING_CODES = (400, 404, 405, 410, 422, 500)  # what a tenant answers for a site name it does not have


def post(url, body, opener=None):
    """One paced POST with no gateway bookkeeping (a missing site is normal here, not a failing host): None for a
    site that does not exist, BotCheck on a Cloudflare challenge, one wait-and-retry on 429."""
    data = json.dumps(body).encode()
    headers = dict(js.UA, **{"Content-Type": "application/json", "Accept": "application/json", "Accept-Language": "en-US"})
    for attempt in range(2):
        js._WORKDAY_GATE.wait()
        try:
            with (opener or urllib.request.urlopen)(urllib.request.Request(url, data=data, headers=headers), timeout=30) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.headers and e.headers.get("cf-mitigated") == "challenge":
                raise BotCheck(f"HTTP {e.code} bot check") from e
            if e.code in MISSING_CODES:
                return None
            if e.code == 429 and attempt == 0:
                time.sleep(min(float(e.headers.get("Retry-After") or 10) if e.headers else 10, js.MAX_RETRY_AFTER))
                continue
            raise
    return None


def probe_site(c, site, filters, opener=None):
    """One request: the site's first page. Returns a hit dict, None when the site does not exist or is empty."""
    d = post(f"https://{c['host']}/wday/cxs/{c['tenant']}/{site}/jobs",
             {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""}, opener)
    rows = (d or {}).get("jobPostings") or []
    if not rows:
        return None
    total = d.get("total") if isinstance(d.get("total"), int) else len(rows)
    passing = [r.get("title") or "" for r in rows
               if js.matches(dict(title=r.get("title") or "", location=r.get("locationsText") or ""), filters)]
    return dict(company=c["name"], host=c["host"], tenant=c["tenant"], site=site, total=total,
                titles=[r.get("title") or "" for r in rows][:SAMPLE_TITLES], passing=passing[:SAMPLE_TITLES],
                passing_count=len(passing), url=f"https://{c['host']}/{site}")


def probe(companies, filters, state, today, max_employers=None, retry_days=RETRY_DAYS, opener=None, save=None):
    """Probes every target not tried in the last retry_days. Returns (hits, failed, probed_names) and updates state."""
    have = configured_sites(companies)
    hits, failed, probed = [], [], []
    cutoff = (date.fromisoformat(today) - timedelta(days=retry_days)).isoformat()
    for c in companies:
        if max_employers is not None and len(probed) >= max_employers:
            break
        prev = state.get(c["name"]) or {}
        if prev.get("ok_on", "") > cutoff:
            hits.extend(prev.get("hits", []))  # still in the report until it is re-probed
            continue
        probed.append(c["name"])
        found, error = [], None
        for site in site_candidates(c):
            if (c["host"].lower(), c["tenant"].lower(), site.lower()) in have:
                continue
            try:
                h = probe_site(c, site, filters, opener)
            except Exception as exc:  # noqa: BLE001  bot check or network error on this host: try it again next run
                error = f"{site}: {exc}"
                break
            if h:
                found.append(h)
        if error:
            failed.append(dict(company=c["name"], host=c["host"], error=error[:200]))
            state[c["name"]] = dict(prev, failed_on=today, error=error[:200])
        else:
            state[c["name"]] = dict(ok_on=today, hits=found)
        if save:
            save(state)  # after each employer, so a killed run loses one at most
        hits.extend(found)
        print(f"{c['name']}: {len(found)} campus site(s){'; FAILED ' + error if error else ''}", flush=True)
    return hits, failed, probed


def save_state(state, path=None):
    path = path or STATE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
    tmp.replace(path)  # atomic: a kill mid-write keeps the previous file


def write_report(hits, failed, probed, today):
    REPORT_JSON.write_text(json.dumps(dict(date=today, probed=probed, hits=hits, failed=failed), indent=1), encoding="utf-8")
    lines = [f"# Workday campus boards found {today}", "", f"Employers probed this run: {len(probed)}.", "",
             "## Hits (site answers with jobs and is not in config.json)", ""]
    for h in sorted(hits, key=lambda h: (-h["passing_count"], h["company"])):
        lines.append(f"- {h['company']}: site `{h['site']}`, {h['total']} jobs, {h['passing_count']} of the first 20 pass "
                     f"the title filters. {h['url']}")
        for t in h["passing"][:5]:
            lines.append(f"  - {t}")
    lines += ["", "## Failed (tried again next run)", ""] + [f"- {f['company']}: {f['error']}" for f in failed]
    REPORT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")


def campus_name(company, existing):
    base = f"{company} Campus"
    names = {add_board.norm(n) for n in existing}
    if add_board.norm(base) not in names:
        return base
    return f"{company} Campus ({len([n for n in existing if n.startswith(base)]) + 1})"


def apply_hits(hits, config_path, log_path, today, fetch=None):
    """Adds each hit with at least one passing title as "<Company> Campus" through add_board (which re-reads the whole
    site and refuses an empty one or a duplicate). Returns the messages."""
    fetch = fetch or js.FETCH["workday"]
    msgs = []
    for h in hits:
        if not h["passing_count"]:
            msgs.append(f"skipped {h['company']} {h['site']}: no title passes the filters")
            continue
        existing = [c["name"] for c in json.loads(Path(config_path).read_text(encoding="utf-8"))["companies"]]
        ok, msg, _ = add_board.add_board(config_path, log_path, campus_name(h["company"], existing), "workday",
                                         {"host": h["host"], "tenant": h["tenant"], "site": h["site"]}, fetch, today,
                                         note=f"campus site found by campus_probe_local.py {today}")
        msgs.append(msg)
    return msgs


def git(*args, cwd=REPO):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def apply_on_branch(hits, today):
    """New worktree on origin/main, so the working copy (and the laptop loop using it) is never touched."""
    branch = f"campus-boards-{today}"
    git("fetch", "origin", "main")
    tmp = Path(tempfile.mkdtemp(prefix="campus-boards-"))
    git("worktree", "add", "-b", branch, str(tmp), "origin/main")
    try:
        msgs = apply_hits(hits, tmp / "data" / "config.json", tmp / "data" / "board_discovery_log.json", today)
        for m in msgs:
            print("  " + m)
        if not any(m.startswith("added") for m in msgs):
            print("nothing added; no branch pushed")
            return
        subprocess.run([sys.executable, "validate_config.py"], cwd=tmp, check=True)
        git("add", "data/config.json", "data/board_discovery_log.json", cwd=tmp)
        git("commit", "-m", f"Campus boards found by campus_probe_local.py ({today})", cwd=tmp)
        git("push", "-u", "origin", branch, cwd=tmp)
        print(f"pushed {branch}: open a PR from it, or ask Claude to")
    finally:
        git("worktree", "remove", "--force", str(tmp))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--names", nargs="+", help="only these employers (config names)")
    ap.add_argument("--all", action="store_true", help="every Workday employer, not only finance-looking names")
    ap.add_argument("--max", type=int, default=None, help="probe at most this many employers this run")
    ap.add_argument("--rate", type=float, default=1.0, help="Workday requests a second (default 1)")
    ap.add_argument("--apply", action="store_true", help="add hits with passing titles on a new pushed branch")
    ap.add_argument("--fresh", action="store_true", help="ignore campus_probe_state.json and probe every target")
    args = ap.parse_args()

    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    js._load_title_terms(cfg)
    js._WORKDAY_GATE.set_rate(args.rate)
    today = date.today().isoformat()
    state = {} if args.fresh or not STATE.exists() else json.loads(STATE.read_text(encoding="utf-8"))
    tgt = targets(cfg["companies"], args.names, args.all)
    print(f"{len(tgt)} employers to check", flush=True)
    hits, failed, probed = probe(tgt, cfg["filters"], state, today, args.max,
                                 retry_days=0 if args.names else RETRY_DAYS, save=save_state)
    write_report(hits, failed, probed, today)
    print(f"{len(hits)} campus site(s) found, {len(failed)} employer(s) failed: see {REPORT_MD.name}")
    if args.apply and hits:
        apply_on_branch(hits, today)


if __name__ == "__main__":
    main()
