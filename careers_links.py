"""Careers links for the Not covered list.

Every Not covered employer gets one link on the shared page. This tool finds the best one it can and saves it in
data/not_covered_links.json:

    careers  a careers or jobs page on the employer's own site (or the careers URL already in unsupported.json)
    site     the employer's home page, when no careers page could be found on it

Employers with no known website get no entry; the page gives them a web search for "<name> careers" instead and
marks it as a search. Home pages come from unsupported.json's url, website_candidates.json (FDIC, SEC adviser list,
Wikidata), data/lca_employer_domains.json (H-1B filing email domains) and data/guessed_websites.json
(guess_websites.py).

    python careers_links.py homepages --out homepages.json        # who has a website, and which
    python careers_links.py find homepages.json --shard 0/10       # LINK lines: name, careers page (needs the web)
    python careers_links.py merge find-*.log                       # write data/not_covered_links.json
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
OUT = DATA / "not_covered_links.json"
SOURCES = (HERE / "website_candidates.json", DATA / "lca_employer_domains.json", DATA / "guessed_websites.json")
WORKERS = 8

# A careers link: its address or its text reads like a careers page. Bare "opportunities" is left out because
# fund sites use it for investment pages.
PATH_WORDS = re.compile(r"career|jobs?\b|join[-_]?(us|our[-_]?team|the[-_]?team)|employment|hiring|vacanc|work[-_]?(with|for)[-_]?us",
                        re.I)
TEXT_WORDS = re.compile(r"career|\bjobs?\b|join (us|our team|the team)|employment|we.re hiring|vacanc|work (with|for) us|"
                        r"open (positions|roles)|job opportunit", re.I)
SKIP = re.compile(r"\.(pdf|jpe?g|png|docx?)$|mailto:|tel:|linkedin\.com|facebook\.com|twitter\.com|x\.com/|instagram\.com|"
                  r"youtube\.com|glassdoor\.|indeed\.com", re.I)
GUESS_PATHS = ("/careers", "/careers/", "/about/careers", "/about-us/careers", "/company/careers", "/jobs", "/join-us",
               "/employment", "/career", "/careers.html", "/join", "/work-with-us")
SITEMAPS = ("/sitemap.xml", "/sitemap_index.xml", "/wp-sitemap.xml")
MAX_CHILD_SITEMAPS = 4
# A sitemap page counts only when its last path part is itself a careers name ("careers", "join-us", "careers-at-acme"),
# at most two levels down and not under a blog or news section. Blog posts that mention jobs or hiring never count.
SITEMAP_PAGE = re.compile(r"^(careers?\d?|jobs?|join([-_](us|our[-_]team|the[-_]team))?|employment|work[-_](with|for)[-_]us|"
                          r"open[-_](positions|roles)|vacancies|job[-_]openings|careers?[-_][a-z0-9-]{1,25}|"
                          r"[a-z0-9-]{1,20}[-_]careers?)(\.html?|\.php)?$", re.I)
SITEMAP_NOT = re.compile(r"/(blog|news|insights?|stories|story|articles?|press|publications?|podcasts?|videos?|"
                         r"posts?|media|thoughts?|research|team|people|portfolio|\d{4})/", re.I)
PAGE_WORDS = re.compile(r"career|job opening|open position|join (our|the) team|employment opportunit|apply", re.I)


def is_root(url):
    return urllib.parse.urlsplit(url).path.strip("/") == ""


def homepages(unsupported, sources):
    """{name: {"url", "from"}} for every Not covered employer with a known website."""
    out = {}
    for c in unsupported:
        if c.get("url", "").startswith("http"):
            out[c["name"]] = {"url": c["url"], "from": "unsupported"}
    names = {c["name"] for c in unsupported}
    for found in sources:
        for name, row in found.items():
            if name in names and name not in out and row.get("url", "").startswith("http"):
                out[name] = {"url": row["url"], "from": row.get("source", "")}
    return out


def same_site(a, b):
    ha, hb = (urllib.parse.urlsplit(u).netloc.lower().removeprefix("www.") for u in (a, b))
    return ha == hb or ha.endswith("." + hb) or hb.endswith("." + ha)


def career_links(base, page):
    """Careers-looking links on a page, best first: own-site links before ATS or other hosts."""
    seen, own, other = set(), [], []
    for href, text in re.findall(r'<a\b[^>]*href=["\']([^"\'#]+)["\'][^>]*>(.*?)</a>', page or "", re.I | re.S):
        u = urllib.parse.urljoin(base, href.strip())
        label = re.sub(r"<[^>]+>", " ", text)
        if not u.startswith("http") or SKIP.search(u) or u in seen:
            continue
        if PATH_WORDS.search(urllib.parse.urlsplit(u).path) or TEXT_WORDS.search(label):
            seen.add(u)
            (own if same_site(base, u) else other).append(u)
    return own + other


def sitemap_urls(xml):
    """(page urls, child sitemap urls) listed in a sitemap."""
    locs = [html.unescape(u.strip()) for u in re.findall(r"<loc>\s*(.*?)\s*</loc>", xml or "", re.I | re.S)]
    if re.search(r"<sitemapindex", xml or "", re.I):
        return [], locs
    return locs, []


def sitemap_careers(home, fetch):
    """The site's own careers page named in its sitemap (or the sitemaps robots.txt points to), shortest path first."""
    maps = [urllib.parse.urljoin(home, m) for m in SITEMAPS]
    _, robots = fetch(urllib.parse.urljoin(home, "/robots.txt"))
    maps = [m.strip() for m in re.findall(r"(?im)^\s*sitemap:\s*(\S+)", robots or "")] + maps
    pages, seen = [], set()
    for m in maps:
        if m in seen or len(seen) >= len(SITEMAPS) + MAX_CHILD_SITEMAPS + 2:
            continue
        seen.add(m)
        _, xml = fetch(m)
        locs, children = sitemap_urls(xml)
        pages += locs
        # page and post sitemaps hold the careers page; skip product, image and tag maps
        children = sorted(children, key=lambda c: (not re.search(r"page|main|site", c, re.I), len(c)))
        for c in children[:MAX_CHILD_SITEMAPS]:
            if c not in seen:
                seen.add(c)
                pages += sitemap_urls(fetch(c)[1])[0]
        if pages:
            break
    def careers_page(u):
        path = urllib.parse.urlsplit(u).path
        parts = [x for x in path.split("/") if x]
        return 1 <= len(parts) <= 2 and bool(SITEMAP_PAGE.match(parts[-1])) and not SITEMAP_NOT.search(path + "/")

    hits = [u for u in pages if u.startswith("http") and same_site(home, u) and not SKIP.search(u) and careers_page(u)]
    return sorted(set(hits), key=lambda u: (len(urllib.parse.urlsplit(u).path.strip("/").split("/")), len(u)))


def find_careers(home, fetch):
    """(url, kind) for one website. fetch(url) -> (final_url, html or '')."""
    if not is_root(home):
        return home, "careers"
    final, page = fetch(home)
    if not page:
        return home, "site"
    for u in career_links(final or home, page)[:3]:
        f, p = fetch(u)
        if p:
            return f or u, "careers"
    for path in GUESS_PATHS:
        u = urllib.parse.urljoin(final or home, path)
        f, p = fetch(u)
        if p and PAGE_WORDS.search(p) and not is_root(f or u):
            return f or u, "careers"
    for u in sitemap_careers(final or home, fetch)[:2]:
        f, p = fetch(u)
        if p:
            return f or u, "careers"
    return final or home, "site"


def cmd_homepages(a):
    uns = json.loads((DATA / "unsupported.json").read_text(encoding="utf-8"))["companies"]
    sources = [json.loads(p.read_text(encoding="utf-8")).get("found", {}) for p in SOURCES if p.exists()]
    found = homepages(uns, sources)
    Path(a.out).write_text(json.dumps(found, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"{len(found)} of {len(uns)} Not covered employers have a website", file=sys.stderr)
    return 0


def cmd_find(a):
    import resolve_hidden_ats as rh
    found = json.loads(Path(a.homepages).read_text(encoding="utf-8"))
    names = sorted(found)
    if a.shard:
        i, n = (int(x) for x in a.shard.split("/"))
        names = names[i::n]

    def one(name):
        try:
            return name, *find_careers(found[name]["url"], rh.get)
        except Exception as e:  # one bad site must not stop the shard
            print(f"# {name}: {e}", file=sys.stderr)
            return name, found[name]["url"], "site"

    print(f"# employers {len(names)}", flush=True)
    with ThreadPoolExecutor(WORKERS) as ex:
        for name, url, kind in ex.map(one, names):
            print("LINK\t" + json.dumps({"name": name, "url": url, "kind": kind,
                                         "from": found[name].get("from", "")}, ensure_ascii=False), flush=True)
    return 0


def cmd_merge(a):
    links = {}
    for path in a.logs:
        for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.split("LINK\t", 1)
            if len(line) == 2:
                row = json.loads(line[1])
                links[row["name"]] = {"url": row["url"], "kind": row["kind"], "from": row["from"]}
    out = {"note": "Link shown for each Not covered employer on docs/not_covered.html (careers_links.py). kind: "
                   "careers = careers page, site = home page with no careers page found. Employers missing here get "
                   "a marked web search instead.",
           "generated": date.today().isoformat(),
           "links": dict(sorted(links.items()))}
    OUT.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    kinds = {}
    for v in links.values():
        kinds[v["kind"]] = kinds.get(v["kind"], 0) + 1
    print(f"{len(links)} links {kinds}", file=sys.stderr)
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("homepages")
    s.add_argument("--out", default="homepages.json")
    s = sub.add_parser("find")
    s.add_argument("homepages")
    s.add_argument("--shard")
    s = sub.add_parser("merge")
    s.add_argument("logs", nargs="+")
    a = p.parse_args(argv)
    return {"homepages": cmd_homepages, "find": cmd_find, "merge": cmd_merge}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
