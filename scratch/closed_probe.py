"""One-off: how many older Handshake public job pages are closed, and does the sitemap carry dates."""
import json, re, sys, time, random
from datetime import date
sys.path.insert(0, ".")
import job_scout, handshake_feed as hf
from concurrent.futures import ThreadPoolExecutor

idx = job_scout.http(hf.SITEMAP_INDEX, raw=True, timeout=30).decode("utf-8", "ignore")
print("INDEX head:", idx[:600].replace("\n", " "))
kids = re.findall(r"<loc>([^<]+)</loc>", idx)
k0 = job_scout.http(kids[0], raw=True, timeout=60).decode("utf-8", "ignore")
print("CHILD tags:", sorted(set(re.findall(r"<([a-z:]+)[ >]", k0))))
print("CHILD head:", k0[:500].replace("\n", " "))
ids, _ = hf.sitemap_ids()
ids = sorted(ids)
print("ids", len(ids), "min", ids[0], "max", ids[-1])
sponsors, boards = hf.sponsor_keys(), hf.board_keys()
filters = json.load(open(hf.CONFIG))["filters"]
CLOSED_RE = re.compile(r"(no longer accepting|job (?:has )?expired|this job is closed|posting has closed|applications? (?:are )?closed)", re.I)

def look(jid):
    try:
        page = job_scout.http(hf.JOB_URL.format(id=jid), raw=True, timeout=30,
                              headers={"Accept": "text/html", "User-Agent": job_scout.BROWSER_UA}).decode("utf-8", "ignore")
        status = 200
    except Exception as e:
        page, status = "", getattr(e, "code", "err")
    finally:
        time.sleep(0.6)
    post = job_scout._jsonld_jobposting(page) or {} if page else {}
    valid = str(post.get("validThrough") or "")[:10]
    posted = str(post.get("datePosted") or "")[:10]
    row = hf.parse_job_page(page, jid) if page else None
    fit = bool(row) and job_scout.matches(dict(title=row["title"], location=row["location"], link=row["link"]), filters)
    return dict(id=jid, status=status, has_ld=bool(post), valid=valid, posted=posted,
                closed_text=bool(CLOSED_RE.search(page)), open_row=bool(row), fit=fit,
                title=(row or {}).get("title", ""), company=(row or {}).get("company", ""), loc=(row or {}).get("location", ""))

# map position -> posted date with a few anchor reads
with ThreadPoolExecutor(3) as ex:
    anchors = list(ex.map(look, [ids[int(q * (len(ids) - 1))] for q in [0, .1, .2, .3, .4, .5, .6, .7, .8, .9, .95, 1]]))
for a in anchors:
    print("ANCHOR", a["id"], a["status"], a["posted"], a["valid"])
random.seed(1)
today = date.today()
def pos_for(days_back):
    # anchors are by quantile; pick the quantile whose posted date is closest to the target age
    best = min((a for a in anchors if a["posted"]), key=lambda a: abs((today - date.fromisoformat(a["posted"])).days - days_back))
    return ids.index(best["id"])
summary = {}
for label, back in (("1mo", 30), ("3mo", 90), ("6mo", 180)):
    p = pos_for(back)
    window = ids[max(0, p - 1500): p + 1500]
    sample = random.sample(window, min(200, len(window)))
    with ThreadPoolExecutor(3) as ex:
        res = list(ex.map(look, sample))
    n = len(res)
    c = lambda f: sum(1 for r in res if f(r))
    s = dict(n=n, http_ok=c(lambda r: r["status"] == 200), gone=c(lambda r: r["status"] in (404, 410)),
             other_err=c(lambda r: r["status"] not in (200, 404, 410)), has_ld=c(lambda r: r["has_ld"]),
             valid_past=c(lambda r: r["valid"] and r["valid"] < today.isoformat()),
             valid_future=c(lambda r: r["valid"] and r["valid"] >= today.isoformat()), no_valid=c(lambda r: r["status"] == 200 and not r["valid"]),
             closed_text=c(lambda r: r["closed_text"]), open_rows=c(lambda r: r["open_row"]), fits=c(lambda r: r["fit"]),
             posted_range=(min([r["posted"] for r in res if r["posted"]] or [""]), max([r["posted"] for r in res if r["posted"]] or [""])))
    summary[label] = s
    print("SAMPLE", label, json.dumps(s))
    for r in res:
        if r["fit"]:
            print("  FIT", label, r["company"], "|", r["title"], "|", r["loc"], "| valid", r["valid"], "| posted", r["posted"])
# position-to-age curve for the whole list
print("POSITIONS", json.dumps([(ids.index(a["id"]), a["posted"]) for a in anchors]))
