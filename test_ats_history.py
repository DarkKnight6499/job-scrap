"""Author: Yazad Madan. Offline tests for ats_history.py."""
import ats_history as ah


def test_dropped_rows_skip_live_boards_and_read_old_links():
    log = ["diff --git a/ats-companies/greenhouse.csv b/ats-companies/greenhouse.csv", "--- a/x", "-name,url",
           "-Gtcr,https://job-boards.greenhouse.io/gtcr", "-Kept,https://job-boards.greenhouse.io/kept", "+Added,https://job-boards.greenhouse.io/added",
           "diff --git a/ats-companies/README.md b/ats-companies/README.md", "-some, text"]
    assert ah.dropped_rows(log, {("greenhouse", "kept")}) == [
        ("greenhouse", "gtcr", "Gtcr", "https://job-boards.greenhouse.io/gtcr", "stapply-dropped")]


def test_workday_slug_comes_from_the_link():
    url = "https://goldentree.wd5.myworkdayjobs.com/en-US/GoldenTree"
    assert ah.fill_slug(("workday", "goldentree", "GoldenTree", url, "s"))[1] == "goldentree/GoldenTree"


def test_uncovered_adds_sponsors_on_neither_list():
    names = ah.uncovered({"companies": [{"name": "Zions Bancorporation"}]}, {"companies": [{"name": "Permira Advisers"}]},
                         {"employers": [{"name": "Zions Bancorporation"}, {"name": "Permira Advisers"}, {"name": "Digital Currency Group"}]})
    assert names == ["Permira Advisers", "Digital Currency Group"]
