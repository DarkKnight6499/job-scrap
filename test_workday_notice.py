"""Both queue pages (the public page and the Resume dedup page, which calls write_queue_html) carry the Workday notice."""
import job_scout as js


def test_queue_page_shows_the_workday_notice(tmp_path, monkeypatch):
    out = tmp_path / "index.html"
    js.write_queue_html([], str(out))
    text = out.read_text(encoding="utf-8")
    assert 'id="workday-notice"' in text and "Workday coverage is compromised" in text
    monkeypatch.setattr(js, "WORKDAY_NOTICE", "")
    js.write_queue_html([], str(out))
    assert 'id="workday-notice"' not in out.read_text(encoding="utf-8")
