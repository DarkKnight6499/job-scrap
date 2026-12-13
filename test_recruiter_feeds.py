"""Offline tests for recruiter_feeds.py: the three parsers, the place rules and one full run (no network)."""
import json
from datetime import date, timedelta

import recruiter_feeds as rf

TODAY = date.today().isoformat()
OLD = (date.today() - timedelta(days=rf.SELBY_MAX_AGE_DAYS + 5)).isoformat()

SELBY_INDEX = """<?xml version="1.0" encoding="UTF-8"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<sitemap><loc>https://www.selbyjennings.com/sitemap-general-en-us.xml</loc></sitemap>
<sitemap><loc>https://www.selbyjennings.com/sitemap-job-1.xml</loc></sitemap></sitemapindex>"""

SELBY_JOBS = f"""<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://www.selbyjennings.com/job/vp-liquidity-risk-pr619209_1794957737</loc><lastmod>{TODAY}T07:29:41.833Z</lastmod></url>
<url><loc>https://www.selbyjennings.com/job/vp-liquidity-risk-pr619209_1790000000</loc><lastmod>{OLD}T07:29:41.833Z</lastmod></url>
<url><loc>https://www.selbyjennings.com/job/quantitative-researcher-alternative-data-nyc-pr622536_1797018505</loc><lastmod>{TODAY}</lastmod></url>
<url><loc>https://www.selbyjennings.com/job/senior-spezialist-treasury-mfd-pr622285_1796812337</loc><lastmod>{TODAY}</lastmod></url>
<url><loc>https://www.selbyjennings.com/job/market-risk-manager-london-pr600001_1796812000</loc><lastmod>{TODAY}</lastmod></url>
<url><loc>https://www.selbyjennings.com/job/vpdirector-prime-brokerage-market-risk-pr612392_1796916938</loc><lastmod>{OLD}</lastmod></url>
<url><loc>https://www.selbyjennings.com/en-us/jobs/f-market-risk</loc><lastmod>{TODAY}</lastmod></url>
</urlset>"""

MADISON_RSS = """<?xml version="1.0"?>
<rss version="2.0" xmlns:job="http://haleymarketing.com/rss/2.0/modules/job/"><channel><title>Madison-Davis</title>
<item><title><![CDATA[VP Liquidity Stress Modeling & Treasury Analytics]]></title>
<link><![CDATA[https://careers.madisondavis.com/jb/VP-Liquidity-Stress-Modeling-Jobs-in-New-York-New-York/14400001]]></link>
<description><![CDATA[<p>A bank seeks...</p>]]></description>
<pubDate>Tue, 27 Oct 2026 00:00:00 EST</pubDate>
<job:referencenumber><![CDATA[14400001]]></job:referencenumber><job:city><![CDATA[New York]]></job:city>
<job:state><![CDATA[NY]]></job:state><job:country><![CDATA[]]></job:country><job:payrate><![CDATA[$180,000-$220,000]]></job:payrate>
<job:customfilter1><![CDATA[Permanent]]></job:customfilter1><job:customfilter2><![CDATA[Risk Management]]></job:customfilter2>
<job:repemail><![CDATA[someone@example.com]]></job:repemail></item>
<item><title><![CDATA[Senior Observability Engineer]]></title>
<link><![CDATA[https://careers.madisondavis.com/jb/Senior-Observability-Engineer-Jobs-in-Bridgewater-New-Jersey/14462081]]></link>
<pubDate>Fri, 11 Dec 2026 00:00:00 EST</pubDate><job:referencenumber><![CDATA[14462081]]></job:referencenumber>
<job:city><![CDATA[Bridgewater]]></job:city><job:state><![CDATA[NJ]]></job:state></item>
<item><title><![CDATA[Market Risk Analyst]]></title><link><![CDATA[https://careers.madisondavis.com/jb/x/14400002]]></link>
<job:city><![CDATA[Toronto]]></job:city><job:state><![CDATA[ON]]></job:state><job:country><![CDATA[Canada]]></job:country></item>
</channel></rss>"""

OXFORD_PAGE = """<ul><li> <a class="toggle" href="#" data-slug="jobs/quant-developer-risk-treasury" id="#q">
<div class="toggle__content"> <h5>Quant Developer &#8211; Risk &amp; Treasury</h5> <p>Global Hedge Fund</p> </div>
<div class="toggle__info"> <p>New York City / London</p> <p>New Listing</p> </div> </a> <div class="inner">...</div></li>
<li> <a class="toggle" href="#" data-slug="jobs/escalations-engineer-2" id="#e"> <div class="toggle__content">
<h5>Escalations Engineer</h5> <p>Prime Brokerage Platform</p> </div> <div class="toggle__info"> <p>London</p> </div> </a></li></ul>"""

OXFORD_SITEMAP = """<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://oxfordknight.co.uk/jobs/quant-developer-risk-treasury/</loc><lastmod>2026-12-07T09:15:39+00:00</lastmod></url>
</urlset>"""

FILTERS = {"title_include": ["risk", "treasury", "liquidity", "quantitative", "quant"], "title_exclude": ["engineer"],
           "locations_include": ["united states", "new york", ", ny", ", nj"], "locations_exclude": ["london", "canada"]}


def test_slug_title_restores_acronyms():
    assert rf.slug_title("vp-liquidity-risk") == "VP Liquidity Risk"
    assert rf.slug_title("vpdirector-prime-brokerage-market-risk") == "VP/Director Prime Brokerage Market Risk"
    assert rf.slug_title("and-more") == "And More"
    assert rf.slug_title("head-of-alm-and-ftp") == "Head of ALM and FTP"


def test_selby_place_rules():
    assert rf.selby_place("market-risk-manager-london") == ("", True)
    assert rf.selby_place("senior-spezialist-treasury-mfd") == ("", True)
    assert rf.selby_place("quant-researcher-nyc") == ("New York, NY", False)
    assert rf.selby_place("vp-liquidity-risk") == ("", False)
    assert rf.selby_place("business-analyst") == ("", False)  # "us" must be a whole slug word, not inside "business"


def test_selby_sitemap_rows():
    rows = rf.parse_selby_sitemap(SELBY_JOBS)
    ids = [r["id"] for r in rows]
    assert "selby-622285" not in ids and "selby-600001" not in ids  # German m/w/d and London postings dropped
    assert ids.count("selby-619209") == 2  # both listings of one requisition; read_selby keeps the newest
    nyc = next(r for r in rows if r["id"] == "selby-622536")
    assert nyc["location"] == "New York, NY" and nyc["posted"] == TODAY
    risk = next(r for r in rows if r["id"] == "selby-619209")
    assert risk["location"] == rf.LOCATION_UNKNOWN and risk["company"] == "Selby Jennings (client undisclosed)"


def test_read_selby_keeps_newest_and_recent(monkeypatch):
    pages = {rf.SELBY_INDEX: SELBY_INDEX, "https://www.selbyjennings.com/sitemap-job-1.xml": SELBY_JOBS}
    monkeypatch.setattr(rf, "_get", lambda url, accept="": pages[url])
    rows, note = rf.read_selby()
    by_id = {r["id"]: r for r in rows}
    assert by_id["selby-619209"]["link"].endswith("_1794957737")  # the newer listing
    assert "selby-612392" not in by_id  # last updated before the age cutoff
    assert "1 job sitemaps" in note


def test_madison_rss_rows():
    rows = rf.parse_madison_rss(MADISON_RSS)
    r = rows[0]
    assert r["id"] == "madison-14400001" and r["location"] == "New York, NY"
    assert r["posted"] == "2026-10-27" and r["salary"] == "$180,000-$220,000"
    assert r["employment_type"] == "Permanent" and r["category"] == "Risk Management"
    assert "someone@example.com" not in json.dumps(rows)  # the recruiter's own contact is not kept
    assert rows[2]["location"] == "Toronto, ON, Canada"
    assert rows[1]["posted"] == "2026-12-11"


def test_oxford_rows_and_dates():
    dates = dict(rf._locs(OXFORD_SITEMAP))
    rows = rf.parse_oxford_jobs(OXFORD_PAGE, dates)
    assert [r["title"] for r in rows] == ["Quant Developer – Risk & Treasury", "Escalations Engineer"]
    assert rows[0]["location"] == "New York City / London" and rows[0]["posted"] == "2026-12-07"
    assert rows[0]["client_note"] == "Global Hedge Fund"
    assert rows[1]["location"] == "London" and rows[1]["posted"] == ""


def test_passes_uses_title_alone_when_place_unknown():
    unknown = dict(title="VP Liquidity Risk", location=rf.LOCATION_UNKNOWN, link="x")
    assert rf.passes(unknown, FILTERS)
    assert not rf.passes(dict(unknown, title="Platform Engineer"), FILTERS)
    assert not rf.passes(dict(title="Market Risk Analyst", location="Toronto, ON, Canada", link="x"), FILTERS)


def test_full_run_writes_leads_and_keeps_a_failed_source(tmp_path, monkeypatch, capsys):
    cfg, queue, out = tmp_path / "config.json", tmp_path / "queue.json", tmp_path / "recruiter_jobs.json"
    cfg.write_text(json.dumps({"filters": FILTERS, "companies": []}))
    queue.write_text(json.dumps([{"company": "Somebank", "role": "VP Liquidity Risk"}]))
    old_oxford = dict(id="oxford-old", title="Old Role", first_seen=TODAY, recruiter="Oxford Knight")
    expired = dict(id="madison-1", title="Gone", first_seen="2000-01-01")
    seen_before = dict(id="madison-14400001", title="VP Liquidity Stress Modeling", first_seen="2026-12-01")
    out.write_text(json.dumps([old_oxford, expired, seen_before]))
    monkeypatch.setattr(rf, "CONFIG", cfg)
    monkeypatch.setattr(rf, "QUEUE", queue)
    monkeypatch.setattr(rf, "JOBS_OUT", out)
    monkeypatch.setattr(rf, "STATE", out.parent / "recruiter_state.json")
    pages = {rf.SELBY_INDEX: SELBY_INDEX, "https://www.selbyjennings.com/sitemap-job-1.xml": SELBY_JOBS,
             rf.MADISON_RSS: MADISON_RSS}

    def fake_get(url, accept=""):
        if "oxfordknight" in url:
            raise OSError("HTTP 403")
        return pages[url]
    monkeypatch.setattr(rf, "_get", fake_get)
    assert rf.main([]) == 0
    rows = json.loads(out.read_text())
    ids = {r["id"] for r in rows}
    assert "selby-619209" not in ids  # already in the queue under that title
    assert {"selby-622536", "madison-14400001", "oxford-old"} <= ids
    assert "madison-14462081" not in ids and "madison-1" not in ids  # filtered out; expired
    assert next(r for r in rows if r["id"] == "madison-14400001")["first_seen"] == "2026-12-01"
    assert len([r for r in rows if r["id"] == "madison-14400001"]) == 1
    assert "! oxford" in capsys.readouterr().err


def test_dry_run_writes_nothing(tmp_path, monkeypatch):
    cfg, out = tmp_path / "config.json", tmp_path / "recruiter_jobs.json"
    cfg.write_text(json.dumps({"filters": FILTERS, "companies": []}))
    monkeypatch.setattr(rf, "CONFIG", cfg)
    monkeypatch.setattr(rf, "QUEUE", tmp_path / "missing.json")
    monkeypatch.setattr(rf, "JOBS_OUT", out)
    monkeypatch.setattr(rf, "STATE", out.parent / "recruiter_state.json")
    monkeypatch.setattr(rf, "_get", lambda url, accept="": MADISON_RSS)
    assert rf.main(["--only", "madison", "--dry-run"]) == 0
    assert not out.exists()


def _lead(i, title="VP Liquidity Risk", location="location unknown", posted=TODAY, source="selbyjennings-sitemap"):
    return dict(id=i, company="Selby Jennings (client undisclosed)", title=title, location=location, posted=posted,
                link=f"https://www.selbyjennings.com/job/{i}", salary="", source=source, first_seen=TODAY)


def test_scout_merges_recruiter_rows_once(monkeypatch, tmp_path):
    js = rf.job_scout
    monkeypatch.setattr(js, "HOME", tmp_path)
    (tmp_path / "recruiter_jobs.json").write_text(json.dumps(
        [_lead("selby-1"), _lead("selby-2", title="Intern"), _lead("selby-3", posted="2020-01-01")]))
    cfg = {"companies": [], "filters": {"title_exclude": ["intern"], "locations_include": ["new york", "united states"]}}
    queue, counts = [], {}
    js._merge_recruiter(queue, cfg, counts)
    js._merge_recruiter(queue, cfg, counts)
    assert [e["id"] for e in queue] == ["recruiter:selby-1"]
    assert queue[0]["source"] == js.RECRUITER_SOURCE and queue[0]["state"] == "new"
    assert js.platform_of(queue[0], {}) == "Recruiter"
    assert queue[0]["experience"] is None  # readers compare it with numbers
    queue[0]["experience"] = "Unclear"
    js._merge_recruiter(queue, cfg, counts)
    assert queue[0]["experience"] is None

    js._drop_location_filtered(queue, cfg["filters"], counts)  # an unknown place is not a rejected one
    assert len(queue) == 1

    cfg["filters"]["title_exclude"] = ["intern", "liquidity"]
    js._merge_recruiter(queue, cfg, counts)
    assert queue == []
