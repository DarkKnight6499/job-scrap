"""Guesses a website for Not covered employers that have none on file.

For each employer with no known website, tries a few .com domains built from its name (for example Varadero Capital
-> varaderocapital.com, varadero.com) and keeps a domain only when its home page names the firm: the page's text must
contain the employer's whole name (legal suffixes like LLC dropped), and a one-word name must also be in the page
title. Parked and for-sale domains are rejected. Found sites go to data/guessed_websites.json, which careers_links.py
reads as one more website source.

    python guess_websites.py candidates --out guess_candidates.json   # who needs a website, and which domains to try
    python guess_websites.py check guess_candidates.json --shard 0/8   # SITE lines (needs the web)
    python guess_websites.py merge check-*.log                          # write data/guessed_websites.json

A second pass tries other endings for the employers still without a site (--tlds net,io,co,...). It uses only the two
most likely name forms per employer and skips employers that already have a guessed site; merge keeps earlier finds.
"""
import argparse
import html
import json
import re
import sys
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
OUT = DATA / "guessed_websites.json"
WORKERS = 12
MAX_DOMAINS = 6
# Endings for the second pass, most common first among small US finance firms
EXTRA_TLDS = ("net", "co", "io", "us", "capital", "partners", "group", "fund", "vc", "finance", "llc")

LEGAL = {"llc", "inc", "incorporated", "lp", "llp", "ltd", "limited", "corp", "corporation", "co", "company", "plc",
         "pllc", "na", "the", "us", "usa", "fsb", "ssb", "pc", "pa", "lllp", "sa", "ag", "nv", "bv", "gmbh"}
# Words a firm's domain often leaves out
GENERIC = {"capital", "management", "partners", "advisors", "advisers", "advisory", "group", "holdings", "holding",
           "investments", "investment", "asset", "assets", "financial", "finance", "securities", "fund", "funds",
           "ventures", "associates", "global", "international", "services", "consulting", "solutions", "technologies",
           "technology", "trading", "markets", "wealth", "equity", "and", "of", "americas", "america", "north", "insurance",
           "bank", "bancorp", "trust", "mutual"}
PARKED = re.compile(r"domain (is|may be) for sale|buy this domain|this domain (name )?(is|has been) (for sale|registered)|"
                    r"parked (free|domain)|hugedomains|afternic|sedo(parking)?\b|dan\.com|godaddy\.com/domainsearch|"
                    r"domain parking|future home of|coming soon", re.I)


def tokens(name):
    """Lower-case words of a firm name without punctuation or legal suffixes."""
    s = html.unescape(name).lower().replace("&", " and ").replace("'", "")
    s = re.sub(r"\(.*?\)", " ", s)
    s = re.sub(r"\b([a-z])\.(?=[a-z]\.)", r"\1", s)  # l.l.c -> llc, u.s. -> us
    words = re.findall(r"[a-z0-9]+", s)
    while words and (words[-1] in LEGAL or words[-1] in ("and", "of")):
        words.pop()
    while words and words[0] == "the":
        words.pop(0)
    return words


def domains(name, tlds=("com",)):
    """A few domain guesses for one name, most likely first. With other endings, only the two likeliest name forms."""
    t = [w for w in tokens(name) if w not in ("and", "of")]
    if not t:
        return []
    core = [w for w in t if w not in GENERIC]
    out = ["".join(t)]
    if core and core != t:
        out.append("".join(core))
        out += [core[0] + w for w in t if w in GENERIC][:2]
    if len(t) > 1:
        out.append("-".join(t))
    if len(t) >= 3:
        out.append("".join(w[0] for w in t))
    stems = []
    for d in out:
        if len(d) >= 4 and d not in stems:
            stems.append(d)
    if tuple(tlds) == ("com",):
        return [f"https://www.{d}.com/" for d in stems][:MAX_DOMAINS]
    return [f"https://www.{d}.{t}/" for d in stems[:2] for t in tlds]


def norm(text):
    return " " + " ".join(re.findall(r"[a-z0-9]+", html.unescape(text).lower().replace("&", " and "))) + " "


def page_names_firm(name, page):
    """True when the page's text holds the firm's whole name (and a one-word name is in the title too)."""
    if not page or PARKED.search(page[:200000]):
        return False
    t = tokens(name)
    if not t:
        return False
    text = norm(re.sub(r"<script.*?</script>|<style.*?</style>|<[^>]+>", " ", page[:400000], flags=re.S | re.I))
    phrases = {" " + " ".join(t) + " ", " " + " ".join(w for w in t if w != "and") + " "}
    # "Semper Capital Management" also counts as named by "Semper Capital"
    short = list(t)
    while len(short) > 2 and short[-1] in GENERIC:
        short.pop()
    if len(short) >= 2 and any(w not in GENERIC for w in short):
        phrases.add(" " + " ".join(short) + " ")
    if not any(p in text for p in phrases):
        return False
    if len([w for w in t if w not in GENERIC]) <= 1 and len(t) == 1:
        m = re.search(r"<title[^>]*>(.*?)</title>", page, re.I | re.S)
        return bool(m) and f" {t[0]} " in norm(m.group(1)) and len(t[0]) >= 5
    return True


def check(name, aliases, urls, fetch):
    """(url, matched name) of the first guessed domain whose page names the firm, or None."""
    for u in urls:
        final, page = fetch(u)
        for n in [name] + aliases:
            if page_names_firm(n, page):
                return final or u, n
    return None


def candidates(unsupported, known, lca, tlds=("com",)):
    out = {}
    limit = MAX_DOMAINS + 2 if tuple(tlds) == ("com",) else 4 * len(tlds)
    for c in unsupported:
        name = c["name"]
        if name in known or c.get("url"):
            continue
        e = lca.get(name, {})
        aliases = [a for a in (e.get("legal_name"), e.get("dba")) if a and a != name]
        urls = []
        for n in [name] + aliases:
            urls += [u for u in domains(n, tlds) if u not in urls]
        if urls:
            out[name] = {"aliases": aliases, "urls": urls[:limit]}
    return out


def cmd_candidates(a):
    import careers_links as cl
    uns = json.loads((DATA / "unsupported.json").read_text(encoding="utf-8"))["companies"]
    tlds = tuple(t.strip().lstrip(".") for t in a.tlds.split(",") if t.strip()) if a.tlds else ("com",)
    known = set()
    for p in cl.SOURCES:
        # the .com pass re-checks its own earlier finds; a later pass skips them
        if p.exists() and (p != OUT or tlds != ("com",)):
            known |= set(json.loads(p.read_text(encoding="utf-8")).get("found", {}))
    lca = {e["name"]: e for e in json.loads((DATA / "lca_candidates.json").read_text(encoding="utf-8"))["employers"]}
    found = candidates(uns, known, lca, tlds)
    Path(a.out).write_text(json.dumps(found, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"{len(found)} employers to guess, {sum(len(v['urls']) for v in found.values())} domains", file=sys.stderr)
    return 0


def cmd_check(a):
    import resolve_hidden_ats as rh
    found = json.loads(Path(a.candidates).read_text(encoding="utf-8"))
    names = sorted(found)
    if a.shard:
        i, n = (int(x) for x in a.shard.split("/"))
        names = names[i::n]

    def one(name):
        try:
            return name, check(name, found[name]["aliases"], found[name]["urls"], rh.get)
        except Exception as e:  # one bad site must not stop the shard
            print(f"# {name}: {e}", file=sys.stderr)
            return name, None

    print(f"# employers {len(names)}", flush=True)
    with ThreadPoolExecutor(WORKERS) as ex:
        for name, hit in ex.map(one, names):
            if hit:
                print("SITE\t" + json.dumps({"name": name, "url": hit[0], "matched": hit[1]}, ensure_ascii=False),
                      flush=True)
    return 0


def cmd_merge(a):
    found = {}
    if a.add and OUT.exists():
        found = json.loads(OUT.read_text(encoding="utf-8")).get("found", {})
    for path in a.logs:
        for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split("SITE\t", 1)
            if len(parts) == 2:
                row = json.loads(parts[1])
                host = urllib.parse.urlsplit(row["url"]).netloc.lower().removeprefix("www.")
                found[row["name"]] = {"url": row["url"], "source": "name_guess", "registry_name": host,
                                      "how": f"home page names {row['matched']}"}
    out = {"note": "Websites guessed from Not covered employers' names (guess_websites.py); kept only when the home "
                   "page names the firm. careers_links.py reads this as a website source.",
           "generated": date.today().isoformat(), "found": dict(sorted(found.items()))}
    OUT.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{len(found)} websites", file=sys.stderr)
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("candidates")
    s.add_argument("--out", default="guess_candidates.json")
    s.add_argument("--tlds", default="", help="comma list of endings for a second pass, e.g. net,io,co")
    s = sub.add_parser("check")
    s.add_argument("candidates")
    s.add_argument("--shard")
    s = sub.add_parser("merge")
    s.add_argument("--add", action="store_true", help="keep the sites already in data/guessed_websites.json")
    s.add_argument("logs", nargs="+")
    a = p.parse_args(argv)
    return {"candidates": cmd_candidates, "check": cmd_check, "merge": cmd_merge}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
