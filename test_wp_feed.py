"""WordPress job feeds (BNP Paribas US) are read page by page."""
import urllib.error

import pytest

import job_scout as js

ITEM = ("<item><title>{t} &#8211; Risk</title><link>https://x.test/jobs/{t}/</link><pubDate>Tue, 22 Dec 2026 01:12:36 +0000</pubDate>"
        "<description>short</description><content:encoded><![CDATA[<p>Full text {t}</p>]]></content:encoded></item>")
C = {"name": "X", "ats": "sitemap", "sitemap": "https://x.test/jobs/feed/", "wp_feed": True}


def feed(*titles):
    return ('<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel><lastBuildDate>Tue, 22 Dec 2026 01:12:36 +0000'
            "</lastBuildDate>" + "".join(ITEM.format(t=t) for t in titles) + "</channel></rss>").encode()


def serve(monkeypatch, pages, end=404):
    def http(url, **_):
        n = int(url.rsplit("=", 1)[1])
        if n > len(pages):
            raise urllib.error.HTTPError(url, end, "x", {}, None)
        return pages[n - 1]
    monkeypatch.setattr(js, "http", http)


def test_reads_every_page_with_date_and_full_text(monkeypatch):
    serve(monkeypatch, [feed("a", "b"), feed("c")])
    jobs, complete = js.sitemap(C)
    assert complete and [j["id"] for j in jobs] == [f"https://x.test/jobs/{t}/" for t in "abc"]
    assert jobs[0]["posted"] == "2026-12-22" and "Full text a" in jobs[0]["desc"]


def test_repeated_page_ends_the_list(monkeypatch):
    serve(monkeypatch, [feed("a"), feed("a"), feed("z")])
    assert [len(js.sitemap(C)[0]), js.sitemap(C)[1]] == [1, True]


def test_failed_later_page_is_incomplete(monkeypatch):
    serve(monkeypatch, [feed("a")], end=500)
    jobs, complete = js.sitemap(C)
    assert len(jobs) == 1 and not complete


def test_failed_first_page_raises(monkeypatch):
    serve(monkeypatch, [], end=403)
    with pytest.raises(urllib.error.HTTPError):
        js.sitemap(C)
