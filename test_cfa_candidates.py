import cfa_candidates as cfa


CARD = ('<div class="job-card" role="listitem" data-job-id="123" onclick="x()"><div class="company-name">Oaktree &amp; Co</div>'
        '<div class="job-title"><button type="button" class="v3-job-select">AVP, Liquidity Management</button></div>'
        '<span class="meta-location"><i class="fa"></i> Los Angeles, California, United States (Hybrid) </span></div>')
NO_COMPANY = ('<div class="job-card" role="listitem" data-job-id="124"><div class="job-title">'
              '<button type="button" class="v3-job-select">Aggregator row</button></div></div>')


def test_parse_reads_card_fields_and_skips_rows_without_company():
    rows = cfa.parse("<html>" + CARD + NO_COMPANY + "</html>")
    assert rows == [dict(id="123", company="Oaktree & Co", title="AVP, Liquidity Management",
                         location="Los Angeles, California, United States (Hybrid)",
                         link="https://careers.cfainstitute.org/jobs/view/123/")]
