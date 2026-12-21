#!/usr/bin/env python3
"""Small match index for the n8n mail flow (n8n/README.md).

The flow matches an application mail to a queue row without loading the full data/queue.json. This writes a compact
JSON file next to the queue page (docs/match_index.json, published with GitHub Pages):

  {"version": 1, "generated": "2026-12-21",
   "companies": ["BlackRock", ...],          # every configured board name plus every queue company
   "tenants": {"blackrock": ["BlackRock"]},  # Workday tenant (the sender name of tenant@myworkday.com) -> companies
   "rows": [[id, company, role, tenant, [req tokens], state], ...]}

Requisition tokens are the ID-shaped parts of a row's id and links (R_1525179, JR106885, 2026-0037139, 26969288),
upper-cased with separators removed, plus the bare digits when there are five or more. The mail side normalises the
same way (n8n/lib/match.js), so "R_1525179" in a mail and "R-1525179" in a link meet.

Usage: python match_index.py [--queue data/queue.json] [--config data/config.json] [--out docs/match_index.json]
"""
import argparse
import json
import re
from datetime import date
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent
WORKDAY_HOST = re.compile(r"https?://([a-z0-9-]+)\.wd\d+\.myworkdayjobs\.com", re.I)
TOKEN = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{0,4}[-_]?\d[\d-]{3,}\d)(?![A-Za-z0-9])")
DIGITS_MIN = 5


def norm_token(t):
    return re.sub(r"[^A-Z0-9]", "", t.upper())


def req_tokens(*texts):
    """ID-shaped tokens from ids and links: normalised token, plus its digits when there are DIGITS_MIN or more."""
    out = set()
    for text in texts:
        if not text:
            continue
        for m in TOKEN.finditer(text):
            raw = m.group(1)
            # Workday repost suffixes (R-0000180224-1, R94687-2) are not in the mail's requisition number
            for variant in {raw, re.sub(r"-\d{1,2}$", "", raw)}:
                tok = norm_token(variant)
                digits = re.sub(r"\D", "", tok)
                if len(digits) < DIGITS_MIN:
                    continue
                out.add(tok)
                out.add(digits)
    return sorted(out)


def workday_tenant(*links):
    for link in links:
        m = WORKDAY_HOST.match(link or "")
        if m:
            return m.group(1).lower()
    return ""


def build(queue, cfg):
    tenants = {}
    for c in cfg.get("companies", []):
        t = (c.get("tenant") or "").lower() or workday_tenant("https://" + c["host"] if c.get("host") else "")
        if t:
            tenants.setdefault(t, set()).add(c["name"])
    rows = []
    for e in queue:
        link, career = e.get("link") or "", e.get("career_link") or ""
        tenant = workday_tenant(link, career)
        if tenant:
            tenants.setdefault(tenant, set()).add(e["company"])
        local_id = e["id"].split(":", 1)[1] if ":" in e["id"] else e["id"]
        rows.append([e["id"], e["company"], e.get("role") or "", tenant,
                     req_tokens(local_id, link, career), e.get("state") or ""])
    companies = sorted({c["name"] for c in cfg.get("companies", [])} | {e["company"] for e in queue})
    return {"version": 1, "generated": date.today().isoformat(), "companies": companies,
            "tenants": {t: sorted(v) for t, v in sorted(tenants.items())}, "rows": rows}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--queue", default=str(REPO_DIR / "data" / "queue.json"))
    ap.add_argument("--config", default=str(REPO_DIR / "data" / "config.json"))
    ap.add_argument("--out", default=str(REPO_DIR / "docs" / "match_index.json"))
    args = ap.parse_args(argv)
    queue = json.loads(Path(args.queue).read_text(encoding="utf-8"))
    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    index = build(queue, cfg)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(index, separators=(",", ":")), encoding="utf-8")
    print(f"match index: {len(index['rows'])} rows, {len(index['tenants'])} Workday tenants, "
          f"{out.stat().st_size // 1024} KB -> {out}")


if __name__ == "__main__":
    main()
