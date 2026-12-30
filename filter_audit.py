"""filter_audit.py - list roles a title exclude rule hides that look like core finance fits, so a bad rule gets caught.

Reads data/filtered.json (written by job_scout.py run). Prints a Markdown report: flagged roles new since the last
audit, then rule counts. Run every few days; fix a bad rule in data/config.json (title_exclude_unless for a narrow exception).
"""
import argparse
import json
from pathlib import Path

from keyword_matching import contains_any

# ---- config ----
DATA = Path(__file__).resolve().parent / "data"
FILTERED_FILE = DATA / "filtered.json"
HANDSHAKE_FILE = DATA / "handshake_filtered.json"
CONFIG_FILE = DATA / "config.json"
WATCH_ROWS = 60  # per rule, newest first
FLAG_TERMS = [
    "treasury", "liquidity", "quant", "quantitative", "alm", "asset liability", "market risk", "model risk",
    "model validation", "xva", "cva", "counterparty", "irrbb", "interest rate", "stress test", "stress testing",
    "ccar", "balance sheet", "capital planning", "fixed income", "credit risk", "funding", "structured credit",
    "clo", "derivatives", "portfolio analytics", "risk analyst", "regulatory reporting", "fp&a", "valuation",
]
TOP_RULES = 25
# Rules that hide on purpose (level, internships, sales, legal, tax); still counted below, never flagged.
INTENTIONAL_RULES = {
    "intern", "internship", "summer", "co-op", "spring", "university associate", "head of", "chief", "director",
    "senior director", "managing director", "executive director", "svp", "senior vice president", "counsel", "tax",
    "sales", "sales officer", "sales associate", "treasury sales", "treasury management sales", "client services",
    "associate banker", "relationship banker", "software", "developer", "engineer", "scientist", "attorney",
    "marketing", "latam", "latin america", "sales specialist", "sales executive", "service representative",
    "derivatives sales", "fixed income sales", "private banker", "java developer", "java engineer",
}
# Level and function rules that also hide core finance titles; reported apart so the main list stays short.
MIXED_RULES = {"director", "senior director", "managing director", "executive director", "head of", "scientist", "tax", "sales"}
# ---- end config ----

ID, ROLE, LOC, LINK, KIND, TERM = range(6)  # row layout written by job_scout._filtered_rows


def audit(data, seen_ids):
    flagged, counts = [], {}
    for company, v in sorted(data.get("companies", {}).items()):
        for r in v["rows"]:
            counts[r[TERM]] = counts.get(r[TERM], 0) + 1
            key = f"{company}:{r[ID]}"
            if (r[TERM] not in INTENTIONAL_RULES or r[TERM] in MIXED_RULES) and contains_any(r[ROLE], FLAG_TERMS):
                flagged.append((company, r, key, key not in seen_ids))
    return flagged, counts


def watched_rows(data, handshake, watch):
    """rule -> [(hidden_on, company, title, location, link)] for the rules under watch, from boards and Handshake."""
    out, watch = {}, {t.lower() for t in watch}
    for company, v in data.get("companies", {}).items():
        for r in v["rows"]:
            if r[TERM] in watch:
                out.setdefault(f"exclude: {r[TERM]}", []).append(("", company, r[ROLE], r[LOC], r[LINK]))
    for r in handshake:
        out.setdefault(r["rule"], []).append((r["hidden_on"], r["company"], r["title"], r["location"], r["link"]))
    return out


def render_watch(rows):
    total = [x for v in rows.values() for x in v]
    look = [x for x in total if contains_any(x[2], FLAG_TERMS)]
    line = lambda x: f"- {x[1]}: [{x[2]}]({x[4]}) ({x[3]})" + (f", hidden {x[0]}" if x[0] else "")
    out = ["", f"## Rules under watch: {len(total)} hidden, {len(look)} worth a look", ""]
    out += [line(x) for x in look]
    for rule, v in sorted(rows.items(), key=lambda kv: -len(kv[1])):
        out += ["", f"### {rule}: {len(v)}"] + [line(x) for x in sorted(v, reverse=True)[:WATCH_ROWS]]
    return "\n".join(out) + "\n"


def render(data, flagged, counts):
    total = sum(v["n"] for v in data.get("companies", {}).values())
    mixed = [f for f in flagged if f[1][TERM] in MIXED_RULES]
    flagged = [f for f in flagged if f[1][TERM] not in MIXED_RULES]
    new = [f for f in flagged if f[3]]
    out = [f"# Filter audit ({data.get('updated', '?')})", "",
           f"{total} roles hidden by title rules across {len(data.get('companies', {}))} companies; "
           f"{len(flagged)} look like core fits, {len(new)} new since the last audit.", ""]
    out.append("## New flagged roles (check each rule)")
    out += [f"- {c}: [{r[ROLE]}]({r[LINK]}) ({r[LOC]}) hidden by {r[KIND]}: **{r[TERM]}**" for c, r, _, _ in new] or ["- none"]
    out += ["", "## Intentional rules that also hid a core term (new)"]
    out += [f"- {c}: [{r[ROLE]}]({r[LINK]}) hidden by **{r[TERM]}**" for c, r, _, is_new in mixed if is_new] or ["- none"]
    out += ["", "## Top rules by roles hidden"]
    out += [f"- {t}: {n}" for t, n in sorted(counts.items(), key=lambda kv: -kv[1])[:TOP_RULES]]
    return "\n".join(out) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", help="write the report here instead of stdout")
    ap.add_argument("--state", default=str(DATA / "audit_seen.json"), help="ids already reported (local, not committed)")
    args = ap.parse_args()
    data = json.loads(FILTERED_FILE.read_text(encoding="utf-8")) if FILTERED_FILE.exists() else {}
    state = Path(args.state)
    seen = set(json.loads(state.read_text(encoding="utf-8"))) if state.exists() else set()
    flagged, counts = audit(data, seen)
    handshake = json.loads(HANDSHAKE_FILE.read_text(encoding="utf-8")) if HANDSHAKE_FILE.exists() else []
    watch = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))["filters"].get("title_watch", [])
    report = render(data, flagged, counts) + render_watch(watched_rows(data, handshake, watch))
    if args.out:
        Path(args.out).write_text(report, encoding="utf-8")
    else:
        print(report)
    state.write_text(json.dumps(sorted(seen | {f[2] for f in flagged})), encoding="utf-8")


if __name__ == "__main__":
    main()
