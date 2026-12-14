import careers_links as cl


def fake(pages):
    def fetch(url):
        return url, pages.get(url, "")
    return fetch


def test_careers_url_already_known_is_kept():
    assert cl.find_careers("https://bank.com/about/careers", fake({})) == ("https://bank.com/about/careers", "careers")


def test_link_on_home_page_wins():
    pages = {"https://acme.com/": '<a href="/about">About</a><a href="/join">Careers</a>',
             "https://acme.com/join": "<h1>Open roles</h1>"}
    assert cl.find_careers("https://acme.com/", fake(pages)) == ("https://acme.com/join", "careers")


def test_own_site_link_before_other_hosts():
    page = '<a href="https://www.linkedin.com/company/acme/jobs">LinkedIn jobs</a>' \
           '<a href="https://boards.example-ats.com/acme">Jobs</a><a href="/careers">Careers</a>'
    assert cl.career_links("https://acme.com/", page) == ["https://acme.com/careers", "https://boards.example-ats.com/acme"]


def test_guessed_path_needs_careers_words():
    pages = {"https://acme.com/": "<p>Welcome</p>", "https://acme.com/careers": "<p>404 page not here</p>",
             "https://acme.com/jobs": "<h2>Job openings</h2>"}
    assert cl.find_careers("https://acme.com/", fake(pages)) == ("https://acme.com/jobs", "careers")


def test_falls_back_to_home_page():
    assert cl.find_careers("https://acme.com/", fake({"https://acme.com/": "<p>Hi</p>"})) == ("https://acme.com/", "site")
    assert cl.find_careers("https://down.com/", fake({})) == ("https://down.com/", "site")


def test_homepages_prefers_unsupported_url():
    uns = [{"name": "A", "url": "https://a.com/careers"}, {"name": "B"}, {"name": "C"}]
    found = cl.homepages(uns, [{"A": {"url": "https://a.com/"}, "B": {"url": "https://b.com/", "source": "sec_ia"},
                                "Z": {"url": "https://z.com/"}}])
    assert found == {"A": {"url": "https://a.com/careers", "from": "unsupported"},
                     "B": {"url": "https://b.com/", "from": "sec_ia"}}


def test_merge_reads_link_lines(tmp_path, monkeypatch):
    log = tmp_path / "find.log"
    log.write_text('# employers 1\nLINK\t{"name": "A", "url": "https://a.com/careers", "kind": "careers", "from": "x"}\n')
    out = tmp_path / "links.json"
    monkeypatch.setattr(cl, "OUT", out)
    cl.main(["merge", str(log)])
    import json
    assert json.loads(out.read_text())["links"] == {"A": {"url": "https://a.com/careers", "kind": "careers", "from": "x"}}


def test_investment_opportunities_link_is_not_careers():
    page = '<a href="/solutions/">Opportunities</a><a href="/how-opportunities-are-made">Our approach</a>'
    assert cl.career_links("https://fund.com/", page) == []


def test_sitemap_finds_careers_page_on_a_script_built_site():
    pages = {"https://acme.com/": "<div id=root></div>",
             "https://acme.com/robots.txt": "User-agent: *\nSitemap: https://acme.com/sitemap-index.xml\n",
             "https://acme.com/sitemap-index.xml": "<sitemapindex><sitemap><loc>https://acme.com/image-sitemap.xml</loc>"
                                                   "</sitemap><sitemap><loc>https://acme.com/page-sitemap.xml</loc>"
                                                   "</sitemap></sitemapindex>",
             "https://acme.com/page-sitemap.xml": "<urlset><url><loc>https://acme.com/team</loc></url>"
                                                  "<url><loc>https://acme.com/about/careers-at-acme</loc></url>"
                                                  "<url><loc>https://other.com/careers</loc></url></urlset>",
             "https://acme.com/about/careers-at-acme": "<h1>Work here</h1>"}
    assert cl.find_careers("https://acme.com/", fake(pages)) == ("https://acme.com/about/careers-at-acme", "careers")


def test_sitemap_without_careers_page_keeps_home():
    pages = {"https://acme.com/": "<p>Hi</p>",
             "https://acme.com/sitemap.xml": "<urlset><url><loc>https://acme.com/portfolio</loc></url></urlset>"}
    assert cl.find_careers("https://acme.com/", fake(pages)) == ("https://acme.com/", "site")


def test_sitemap_blog_posts_about_jobs_do_not_count():
    pages = {"https://acme.com/": "<p>Hi</p>",
             "https://acme.com/sitemap.xml": "<urlset>"
             "<url><loc>https://acme.com/2024/06/jobs-report-fed/</loc></url>"
             "<url><loc>https://acme.com/news/acme-announces-hiring-of-cfo/</loc></url>"
             "<url><loc>https://acme.com/team/robert-job-cfa/</loc></url>"
             "<url><loc>https://acme.com/blog/job-loss-checklist</loc></url></urlset>"}
    assert cl.find_careers("https://acme.com/", fake(pages)) == ("https://acme.com/", "site")
    ok = {"https://acme.com/": "<p>Hi</p>",
          "https://acme.com/sitemap.xml": "<urlset><url><loc>https://acme.com/careers.html</loc></url></urlset>",
          "https://acme.com/careers.html": "<p>Roles</p>"}
    assert cl.find_careers("https://acme.com/", fake(ok)) == ("https://acme.com/careers.html", "careers")
