"""Finds employer career sites that can stand in for a Workday board (config "mirror").

A site is accepted only when its apply links carry this company's own Workday host and site, so a wrong guess of the
domain cannot attach another employer's postings. robots.txt is honoured and the normal job-scout User-Agent is used.

    python find_career_mirrors.py [--write] [--workers 12] [--only "Name,Name"] [--out data/mirror_probe.json]
"""
import argparse
import json
import re
import urllib.parse
import urllib.request
import urllib.robotparser
from concurrent.futures import ThreadPoolExecutor, as_completed
from http.cookiejar import CookieJar
from pathlib import Path

import atomic_json
import job_scout as js

SUFFIXES = r"\b(inc|incorporated|corp|corporation|company|co|group|holdings|plc|llc|ltd|the|financial|services|bank|and)\b"
SEARCH_PATHS = ("/us/en/search-results", "/global/en/search-results", "/en/search-results", "/ca/en/search-results")
MIN_MATCH = 0.9  # share of a site's first page whose apply links are this Workday board
SAMPLE = 5  # job pages opened to accept a sitemap mirror


def candidates(c):
    name = c["name"].lower().replace("&", " and ")
    full = re.sub(r"[^a-z0-9]", "", name)
    short = re.sub(r"[^a-z0-9]", "", re.sub(SUFFIXES, " ", name))
    slugs = [s for s in dict.fromkeys((c["tenant"].lower(), full, short)) if len(s) > 2]
    known = js.load_json(js.HOME / "career_hosts.json", {}).get(c["name"], [])  # found by hand; guesses follow
    return list(dict.fromkeys(known + [f"{p}.{s}.com" for s in slugs for p in ("careers", "jobs")]))


def fetch(opener, url, data=None, headers=None, timeout=15):
    req = urllib.request.Request(url, data=data, headers=dict({"User-Agent": js.UA["User-Agent"]}, **(headers or {})))
    with opener.open(req, timeout=timeout) as r:
        return r.geturl(), r.read(3_000_000).decode("utf-8", "ignore")


def allowed(opener, host, path):
    try:
        _, text = fetch(opener, f"https://{host}/robots.txt")
    except urllib.error.HTTPError as e:
        return 400 <= e.code < 500 and e.code not in (401, 403, 429)  # no robots file sets no rules; a refusal does
    except Exception:  # noqa: BLE001
        return False
    rules = urllib.robotparser.RobotFileParser()
    rules.parse(text.splitlines())
    return rules.can_fetch(js.UA["User-Agent"], f"https://{host}{path}")


def try_phenom(c, opener, host, home_url, home):
    first = urllib.parse.urlsplit(home_url).path
    local = re.match(r"^/([a-z]{2,6}/[a-z]{2})(/|$)", first)
    paths = ([f"/{local.group(1)}/search-results"] if local else []) + list(SEARCH_PATHS)
    for path in dict.fromkeys(paths):
        if not (allowed(opener, host, path) and allowed(opener, host, "/widgets")):
            continue
        try:
            _, page = fetch(opener, f"https://{host}{path}")
            setting = {k: re.search(r'"%s"\s*:\s*"([^"]+)"' % k, page).group(1) for k in ("refNum", "pageId", "locale", "country")}
            body = {"from": 0, "size": 100, "jobs": True, "counts": True, "pageName": "search-results", "ddoKey": "refineSearch",
                    "pageId": setting["pageId"], "refNum": setting["refNum"], "lang": setting["locale"], "country": setting["country"],
                    "siteType": "external", "deviceType": "desktop", "global": True, "keywords": "", "selected_fields": {},
                    "sort": {"order": "desc", "field": "postedDate"}, "sortBy": "", "subsearch": "", "clearAll": False,
                    "jdsource": "facets", "isSliderEnable": False, "all_fields": ["category", "country", "state", "city", "type"]}
            _, raw = fetch(opener, f"https://{host}/widgets", json.dumps(body).encode(), {"Content-Type": "application/json"}, 40)
            data = json.loads(raw)["refineSearch"]
            rows = data["data"]["jobs"]
        except Exception:  # noqa: BLE001  next path
            continue
        hit = sum(js._workday_id(c, r.get("applyUrl")) is not None for r in rows)
        if rows and hit / len(rows) >= MIN_MATCH:
            return {"ats": "phenom", "host": host, "path": path}, data.get("totalHits"), f"{hit}/{len(rows)}"
    return None


def try_talentbrew(c, opener, host):
    if not allowed(opener, host, "/search-jobs/results?x=1"):
        return None
    try:
        listed, _ = js.talentbrew({"host": host, "max_pages": 1})
        for j in listed[:3]:
            _, page = fetch(opener, j["url"])
            if any(js._workday_id(c, u) for u in re.findall(r'https://[^"\'<> ]+/job/[^"\'<> ?]+/apply', page)):
                return {"ats": "talentbrew", "host": host}, None, "apply link"
    except Exception:  # noqa: BLE001
        return None
    return None


def try_sitemap(c, host):
    rules = {}
    try:
        if not js._robots_ok(f"https://{host}/", rules):
            return None
        starts = [s for s in rules[host].site_maps() or [] if js._site_of(s) == js._site_of(f"https://{host}/")]
        for start in starts[:3] or [f"https://{host}/sitemap.xml"]:
            listed = sorted(js._sitemap_job_urls(start, rules), reverse=True)
            sample = [u for _, u in listed[:SAMPLE] if js._robots_ok(u, rules)]
            hit = sum(js._page_workday_id(c, js._career_get(u, rules, timeout=30, headers={"Accept": "text/html"}).decode("utf-8", "ignore")) is not None
                      for u in sample)
            if len(sample) == SAMPLE and hit >= SAMPLE - 1:
                return {"ats": "sitemap", "sitemap": start}, len(listed), f"{hit}/{len(sample)} pages"
    except Exception:  # noqa: BLE001  next host
        return None
    return None


def probe(c):
    notes = []
    for host in candidates(c):
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()), js.CareerRedirects({}))
        try:
            home_url, home = fetch(opener, f"https://{host}/")
        except Exception as e:  # noqa: BLE001  most guesses do not resolve
            if getattr(e, "code", None):
                notes.append(f"{host} HTTP {e.code}")
            continue
        final = urllib.parse.urlsplit(home_url).netloc
        found = None
        if re.search(r"phenompeople|phApp\.ddo", home, re.I):
            found = try_phenom(c, opener, final, home_url, home)
        elif re.search(r"talentbrew|tbcdn", home, re.I):
            found = try_talentbrew(c, opener, final)
        found = found or try_sitemap(c, final)
        if found:
            return c["name"], found, notes
        notes.append(f"{host} -> {final} no usable Workday mirror")
    return c["name"], None, notes


def add_to_config(found, path=None):
    """Inserts a "mirror" line after each company's "ats" line, leaving the rest of the file byte for byte."""
    path = Path(path or js.HOME / "config.json")
    text = path.read_bytes().decode("utf-8")
    nl = "\r\n" if "\r\n" in text else "\n"
    for name, mirror in found.items():
        m = re.search(r'\n([ \t]*)"name": %s,\r?\n[ \t]*"ats": "workday",\r?\n' % re.escape(json.dumps(name, ensure_ascii=False)), text)
        if m:
            text = text[:m.end()] + f'{m.group(1)}"mirror": {json.dumps(mirror)},{nl}' + text[m.end():]
        else:
            print(f"! {name}: add by hand: {json.dumps(mirror)}")
    path.write_bytes(text.encode("utf-8"))


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--write", action="store_true", help="add the mirrors found to data/config.json")
    ap.add_argument("--workers", type=int, default=12)
    ap.add_argument("--only", help="comma-separated company names")
    ap.add_argument("--out", default=str(js.REPO_DIR / "mirror_probe.json"))
    args = ap.parse_args()
    only = set(args.only.split(",")) if args.only else None
    todo = [c for c in js.load_json(js.HOME / "config.json", {})["companies"]
            if c.get("ats") == "workday" and not c.get("mirror") and (only is None or c["name"] in only)]
    found, report = {}, {}
    with ThreadPoolExecutor(args.workers) as ex:
        futures = [ex.submit(probe, c) for c in todo]
        for n, fut in enumerate(as_completed(futures), 1):
            name, hit, notes = fut.result()
            report[name] = {"mirror": hit[0] if hit else None, "total": hit[1] if hit else None, "notes": notes}
            if hit:
                found[name] = hit[0]
                print(f"[{n}/{len(todo)}] FOUND {name}: {hit[0]} total {hit[1]} matched {hit[2]}", flush=True)
            if n % 25 == 0 or n == len(todo):
                atomic_json.write(args.out, report)
                print(f"[{n}/{len(todo)}] {len(found)} mirrors so far", flush=True)
    if args.write:
        add_to_config(found)
        print(f"added {len(found)} mirrors to config.json")


if __name__ == "__main__":
    main()
