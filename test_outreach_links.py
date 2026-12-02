"""The public page gets per-row search links and nothing personal; the plain renderer (local dedup base) stays without them."""
import job_scout as js
import outreach_links

ROW = dict(id="1", company="Acme Bank", role="Treasury Analyst", link="https://example.com/1", location="New York, NY",
           posted="2026-12-01", posted_source="exact", first_seen="2026-12-01", kw_hits=[], state="new")


def _page(tmp_path, **kw):
    out = tmp_path / "page.html"
    js.write_queue_html([dict(ROW)], str(out), **kw)
    return out.read_text(encoding="utf-8")


def test_search_links_only_when_asked(tmp_path):
    assert outreach_links.MARK not in _page(tmp_path)
    assert outreach_links.MARK in _page(tmp_path, search_links=True)


def test_public_block_holds_nothing_personal():
    block = outreach_links.block()
    for word in ("CFA", "Axis", "Copy note", "connect"):
        assert word.lower() not in block.lower(), word
    assert "__DATA__" not in block and "linkedin.com/search/results/people" in block
