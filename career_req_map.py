"""Map a career-site posting with no Workday link to its exact Workday id, or to nothing.

A Workday id here is the whole externalPath, for example /job/CHARLOTTE-NC/Senior-Analyst_R-584229-1. Its location
and title parts are frozen when the posting is first made, and a trailing -N repost counter can be added. A career
page shows today's title and its own location text, and never the counter, so the path cannot be rebuilt from it:
on the 1,038 queue rows of the 11 employers below, a perfect rebuild from Workday's own title and location text
matched only 100 ids (see docs/career_req_mapping.md).

What a career page does carry is the requisition id (in its URL for some sites, in its text for others). This module
joins that req id to ids already known for the company (data/state.json): exactly one match gives the exact id,
anything else gives None. A req with no known id is new and has to be resolved by one Workday search for that req
(as _workday_still_listed in job_scout.py does); this module never invents a path.

Standalone on purpose: nothing in job_scout.py imports it yet.
    python career_req_map.py --check                       # prove the join on state.json and queue.json
    python career_req_map.py --company "Wells Fargo" --url https://www.wellsfargojobs.com/en/jobs/r-584229/x/
"""
import argparse
import json
import re
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data"

# Requisition id formats, read from every id in data/state.json on 2026-12-04. fullmatch, case-insensitive.
REQ_FORMATS = {
    "Fidelity Investments": r"\d{7}",
    "Wells Fargo": r"R-\d{6}",
    "Cushman & Wakefield": r"R\d{6}|R-[A-Z]+-?\d{3,5}",
    "Home Depot": r"Req\d{6}|ReqPF\d{6}",
    "Colliers": r"JR\d{4,5}",
    "PwC": r"\d{4,6}(?:WD)?|SFDC\d+",
    "Humana": r"R-\d{6}",
    "DaVita": r"R\d{7}",
    "Chewy": r"R\d{5}",
    "Applied Materials": r"R\d{7}",
    "Protiviti": r"JR-\d{6}",
}

# Career-site URLs whose path carries the Workday req id itself. Only patterns seen in search results for this
# employer are listed; everything else needs the page text (req_from_text) and a live check before use.
URL_REQ = {
    "Wells Fargo": r"^https://www\.wellsfargojobs\.com/[a-z]{2}(?:-[a-z]{2})?/jobs/(r-\d{6})(?:/|$)",
    "Cushman & Wakefield": r"^https://careers\.cushmanwakefield\.com/[a-z]{2}(?:-[a-z]{2})?/(?:jobs|emplois)/(r\d{6})(?:/|$)",
    "Protiviti": r"^https://careers\.roberthalf\.com/[a-z]+/[a-z]{2}/job/(JR-\d{6})(?:/|$)",
}

# Labels a job page may put before its req id. Unverified for these sites: a probe must confirm one per employer.
TEXT_LABELS = r"(?:Requisition(?:\s+(?:ID|Number|#))?|Req(?:uisition)?\.?\s*(?:ID|#|Number)|Job\s+(?:ID|Number|Req(?:uisition)?(?:\s+ID)?))"

_PATH = re.compile(r"^/job/(?:(?P<loc>[^/]*)/)?(?P<title>.*)_(?P<req>[^_/]*?\d[^_/]*?)(?:-(?P<n>\d{1,2}))?$")


def parse_path(path):
    """(location, title, req, repost counter or None) from a Workday externalPath; None if it is not one."""
    m = _PATH.match(path or "")
    if not m:
        return None
    return m["loc"], m["title"], m["req"], int(m["n"]) if m["n"] else None


def norm_req(company, req):
    """The req in its Workday form (case as Workday writes it), or None when it is not this company's format."""
    fmt = REQ_FORMATS.get(company)
    req = (req or "").strip()
    if not fmt or not re.fullmatch(fmt, req, re.I):
        return None
    return req.upper().replace("REQPF", "ReqPF").replace("REQ", "Req")


def _raw_ids(value):
    """A company's raw ids from state.json; a packed hash string (seen_state.HASH_TAG) has none to give."""
    return value if isinstance(value, (list, dict)) else []  # iterating a packed string would yield characters


def build_index(ids):
    """{req: [paths]} over one company's known Workday ids."""
    out = {}
    for path in ids:
        parsed = parse_path(path)
        if parsed:
            out.setdefault(parsed[2].upper(), []).append(path)
    return out


def resolve(company, req, index):
    """The exact known Workday id for this req, or None when the req is unknown, malformed or ambiguous."""
    req = norm_req(company, req)
    paths = index.get(req.upper(), []) if req else []
    return paths[0] if len(paths) == 1 else None


def req_from_url(company, url):
    pat = URL_REQ.get(company)
    m = re.match(pat, (url or "").strip(), re.I) if pat else None
    return norm_req(company, m.group(1)) if m else None


def req_from_text(company, text):
    """The one req id the page text labels, in this company's format; None when there is none or more than one."""
    fmt = REQ_FORMATS.get(company)
    if not fmt:
        return None
    found = {norm_req(company, m) for m in re.findall(TEXT_LABELS + r"\s*[:#]?\s*(" + fmt + r")\b", text or "", re.I)}
    found.discard(None)
    return found.pop() if len(found) == 1 else None


def check(state, queue, companies=REQ_FORMATS):
    """Resolve every known id and every queue row of each company back from its req alone.
    Returns {company: counts}; 'wrong' must be 0, 'ambiguous' and 'unknown' rows simply get no mirror row."""
    out = {}
    for company in companies:
        ids = _raw_ids(state.get(company))
        index = build_index(ids)
        c = dict(ids=len(ids), exact=0, ambiguous=0, unknown=0, wrong=0, bad_format=0, queue_rows=0, queue_exact=0)
        for path in ids:
            req = parse_path(path)[2] if parse_path(path) else None
            if not norm_req(company, req):
                c["bad_format"] += 1
                continue
            got = resolve(company, req, index)
            if got is None:
                c["ambiguous"] += 1
            elif got == path:
                c["exact"] += 1
            else:
                c["wrong"] += 1
        for row in queue:
            if row.get("company") != company or not str(row.get("id", "")).startswith(company + ":/job/"):
                continue
            path = row["id"].split(":", 1)[1]
            c["queue_rows"] += 1
            got = resolve(company, (parse_path(path) or (None, None, None))[2], index)
            if got is None:
                c["unknown"] += 1
            elif got == path:
                c["queue_exact"] += 1
            else:
                c["wrong"] += 1
        out[company] = c
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true", help="prove the req join on data/state.json and data/queue.json")
    ap.add_argument("--company")
    ap.add_argument("--url")
    ap.add_argument("--req")
    a = ap.parse_args()
    state = json.loads((DATA / "state.json").read_text(encoding="utf-8"))
    if a.check:
        queue = json.loads((DATA / "queue.json").read_text(encoding="utf-8"))
        res = check(state, queue)
        for company, c in res.items():
            print(f"{company:22} " + " ".join(f"{k}={v}" for k, v in c.items()))
        return 1 if any(c["wrong"] for c in res.values()) else 0
    req = a.req or req_from_url(a.company, a.url)
    print(resolve(a.company, req, build_index(_raw_ids(state.get(a.company)))) if req else None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
