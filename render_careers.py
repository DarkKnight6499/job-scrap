"""Finds job boards that Not covered employers' careers pages load with scripts, by opening each page in a real browser.

    python render_careers.py --shard 0/10        # ROW lines for ats_directory.py report (needs the web and Playwright)

Many careers pages are blank to a plain download: the openings arrive from a job system (Workday, Greenhouse, iCIMS
and so on) only after the page's scripts run. This opens each careers link in data/not_covered_links.json (or, for an
employer with only a website on file, its home page and the first careers link there) in headless Chromium, and hands
resolve_hidden_ats.from_page the rendered page plus every address the page requested, including frames. Each board
found is proved with job_scout's own fetcher. Report only: hand-check the BEST lines, then apply them with
"python ats_directory.py apply render_report.txt --from-report --only-file <checked names>".
"""
import argparse
import json
import re
import sys
import urllib.parse
from pathlib import Path

import resolve_hidden_ats as rh

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
CAREER_LINK = re.compile(r"career|jobs?\b|join[- ]?us|work[- ]with[- ]us|opportunit", re.I)
NOT_CAREER = re.compile(r"linkedin\.com|facebook\.com|twitter\.com|x\.com/|instagram\.com|youtube\.com|mailto:|"
                        r"efinancialcareers|harringtonstarr|indeed\.com|glassdoor\.|ziprecruiter\.com", re.I)
# Requests that never point at a job system (pictures, fonts, analytics)
SKIP_REQ = re.compile(r"\.(png|jpe?g|gif|svg|webp|ico|woff2?|ttf|css)(\?|$)|google-analytics|googletagmanager|doubleclick|"
                      r"facebook\.net|hotjar|clarity\.ms", re.I)
# Embedded job boards call their job system's API; these turn such a call into the board address from_page knows
API_TO_BOARD = [
    (re.compile(r"boards-api(?:\.eu)?\.greenhouse\.io/v1/boards/([a-z0-9_-]+)", re.I), "https://boards.greenhouse.io/{}"),
    (re.compile(r"greenhouse\.io/embed/job_board/js\?for=([a-z0-9_-]+)", re.I), "https://boards.greenhouse.io/{}"),
    (re.compile(r"api(?:\.eu)?\.lever\.co/v0/postings/([a-z0-9_-]+)", re.I), "https://jobs.lever.co/{}"),
    (re.compile(r"api\.ashbyhq\.com/posting-api/job-board/([A-Za-z0-9_.%-]+)", re.I), "https://jobs.ashbyhq.com/{}"),
    (re.compile(r"api\.smartrecruiters\.com/v1/companies/([A-Za-z0-9_-]+)", re.I), "https://jobs.smartrecruiters.com/{}"),
    (re.compile(r"apply\.workable\.com/api/v[0-9]+/(?:widget/)?accounts/([a-z0-9_-]+)", re.I), "https://apply.workable.com/{}"),
]
PAGE_MS = 25000
SETTLE_MS = 4000


def targets(unsupported, links, names=None):
    """[(name, url, kind)] for every Not covered employer with a link on file."""
    out = []
    for c in unsupported:
        name = c if isinstance(c, str) else c.get("name")
        if names and name not in names:
            continue
        link = links.get(name)
        if link and str(link.get("url", "")).startswith("http") and not NOT_CAREER.search(link["url"]):
            out.append((name, link["url"], link.get("kind", "site")))
    return out


def careers_link(base, hrefs):
    """The first careers-like link among [(href, text)] on a home page, as an absolute address."""
    for href, text in hrefs:
        if not href or NOT_CAREER.search(href):
            continue
        if CAREER_LINK.search(href) or CAREER_LINK.search(text or ""):
            u = urllib.parse.urljoin(base, href.strip())
            if u.startswith("http") and u.split("#")[0] != base.split("#")[0]:
                return u
    return None


def evidence_text(html, requests, frames):
    """One text blob that from_page can search: the rendered page, then each requested address and frame address."""
    reqs = [r for r in dict.fromkeys(requests) if not SKIP_REQ.search(r)]
    for r in list(reqs):
        for pat, board in API_TO_BOARD:
            m = pat.search(r)
            if m:
                reqs.append(board.format(m.group(1)))
    return "\n".join([html or "", *(f'<a href="{u}">' for u in reqs), *(f'<iframe src="{u}">' for u in dict.fromkeys(frames))])


def render(page, url):
    """(final url, evidence text, [(href, text)]) for one page, or (url, '', []) when it fails."""
    requests = []
    handler = lambda req: requests.append(req.url)  # noqa: E731
    page.on("request", handler)
    try:
        page.goto(url, timeout=PAGE_MS, wait_until="domcontentloaded")
        try:
            page.wait_for_load_state("networkidle", timeout=SETTLE_MS * 2)
        except Exception:  # noqa: BLE001
            page.wait_for_timeout(SETTLE_MS)
        html = page.content()
        frames = [f.url for f in page.frames if f.url.startswith("http")]
        hrefs = page.eval_on_selector_all("a[href]", "els => els.map(e => [e.getAttribute('href'), (e.innerText || '').trim()])")
        return page.url, evidence_text(html, requests, frames), hrefs
    except Exception:  # noqa: BLE001
        return url, "", []
    finally:
        page.remove_listener("request", handler)


def candidates(name, url, kind, page):
    """[(fields, why)] found on one employer's rendered careers page and up to two 'openings' links on it."""
    final, text, hrefs = render(page, url)
    if kind != "careers" and text:
        link = careers_link(final, hrefs)
        if link:
            final, text, hrefs = render(page, link)
    out = [(c, f"rendered careers page {final}") for c in rh.from_page(final, text)]
    if not out and text:
        for link in rh.openings_links(final, text, limit=2):
            if NOT_CAREER.search(link):
                continue
            hop_final, hop, _ = render(page, link)
            out += [(c, f"rendered one click from the careers page: {link}") for c in rh.from_page(hop_final, hop)]
    seen, uniq = set(), []
    for c, why in out:
        k = json.dumps(c, sort_keys=True)
        if k not in seen:
            seen.add(k)
            uniq.append((c, why))
    return uniq


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--shard")
    ap.add_argument("--names", nargs="*")
    a = ap.parse_args(argv)
    import job_scout
    from playwright.sync_api import sync_playwright

    unsupported = json.loads((DATA / "unsupported.json").read_text(encoding="utf-8"))["companies"]
    links = json.loads((DATA / "not_covered_links.json").read_text(encoding="utf-8"))["links"]
    todo = targets(unsupported, links, set(a.names or []))
    if a.shard:
        i, n = (int(x) for x in a.shard.split("/"))
        todo = todo[i::n]
    print(f"# employers {len(todo)}", flush=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(user_agent=job_scout.BROWSER_UA, locale="en-US")
        page = ctx.new_page()
        for name, url, kind in todo:
            try:
                found = candidates(name, url, kind, page)
            except Exception as exc:  # noqa: BLE001
                print(f"# {name}: {type(exc).__name__}", flush=True)
                page.close()
                page = ctx.new_page()
                continue
            for fields, why in found:
                n, detail = rh.prove(name, fields, job_scout.FETCH)
                if n:
                    print("ROW\t" + json.dumps({"name": name, "check": "name", "ats": fields["ats"], "fields": fields,
                                                "directory_name": "", "source": f"rendered {kind} link {url}",
                                                "status": "proven", "jobs": n, "sample": [str(t) for t in detail][:4],
                                                "evidence": why}, ensure_ascii=False), flush=True)
        browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
