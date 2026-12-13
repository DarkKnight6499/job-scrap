import csv
import json

import lca_email_domains as led


def test_domain():
    assert led.domain("Jane.Doe@Acme-Capital.com") == "acme-capital.com"
    assert led.domain("hr@mail.acme.com") == "acme.com"
    assert led.domain("x@firm.co.uk") == "firm.co.uk"
    assert led.domain("someone@gmail.com") == "" and led.domain("n/a") == ""


def test_build_skips_shared_and_generic(tmp_path, monkeypatch):
    uns = tmp_path / "unsupported.json"
    uns.write_text(json.dumps({"companies": [{"name": "Acme Capital LLC"}, {"name": "Beta Trading"},
                                             {"name": "Gamma Partners", "url": "https://g.com"}, {"name": "Delta Fund"}]}))
    out = tmp_path / "out.json"
    monkeypatch.setattr(led, "UNSUPPORTED", uns)
    monkeypatch.setattr(led, "OUT", out)
    f = tmp_path / "lca.csv"
    rows = [("ACME CAPITAL, LLC", "hr@acmecap.com"), ("Acme Capital LLC", "hr@acmecap.com"), ("Acme Capital LLC", "a@lawfirm.com"),
            ("Beta Trading Inc", "b@gmail.com"), ("Delta Fund LP", "d@lawfirm.com")]
    rows += [(f"Other Co {i}", "x@lawfirm.com") for i in range(4)]
    with open(f, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["EMPLOYER_NAME", "EMPLOYER_POC_EMAIL"])
        w.writerows(rows)
    led.build([f])
    found = json.loads(out.read_text())["found"]
    assert found == {"Acme Capital LLC": {"url": "https://acmecap.com/", "source": "lca_email", "registry_name": "acmecap.com",
                                          "how": "2 filings"}}
