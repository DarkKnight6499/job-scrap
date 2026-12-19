import json, re, urllib.parse, job_scout as js
host = "usearlycareers.ey.com"
for path in ["/search-jobs", "/search-jobs/results?ActiveFacetID=0&CurrentPage=1&RecordsPerPage=50&SearchType=5&ResultsType=0",
             "/search-jobs/results?CurrentPage=1&RecordsPerPage=50", "/sitemap.xml"]:
    try:
        raw = js.http(f"https://{host}{path}", raw=True, timeout=40,
                      headers={"X-Requested-With": "XMLHttpRequest", "Accept": "application/json, text/html, */*"})
        t = raw.decode("utf-8", "ignore")
        print("PROBE", path, "len", len(t))
        print("  HEAD", re.sub(r"\s+", " ", t[:600]))
        links = re.findall(r'href="([^"]*/job/[^"]+)"', t) or re.findall(r"<loc>([^<]*/job/[^<]+)</loc>", t)
        print("  LINKS", len(links), links[:5])
        m = re.search(r'data-total-pages="(\d+)"|data-total-results="(\d+)"|"totalResults"\s*:\s*(\d+)', t)
        print("  TOTAL", m.groups() if m else None)
    except Exception as e:
        print("PROBE", path, "ERROR", repr(e))
