"""Writes docs/not_covered.html: the Not covered list as a searchable, sortable table.

Each employer links to its careers page when one is known (data/not_covered_links.json, built by careers_links.py),
to its home page when only that is known, and otherwise to a web search for "<name> careers", marked as a search.
H-1B figures come from data/lca_candidates.json (lca_sponsors.py).

    python not_covered_page.py docs/not_covered.html
"""
import html
import json
import re
import sys
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"


def load(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def group(reason):
    r = reason.lower()
    if r.startswith("h-1b lca sponsor"):
        return "H-1B sponsor"
    if r.startswith("h-1b cap-exempt"):
        return "Cap-exempt"
    if r.startswith("custom careers site") or r.startswith("no ats board"):
        return "Custom careers site"
    return "Blocked or special"


def search_url(name):
    return "https://www.google.com/search?q=" + urllib.parse.quote_plus(f'"{name}" careers')


def states(worksites):
    out = []
    for w in worksites:
        m = re.search(r",\s*([A-Z]{2})$", w.strip())
        if m and m.group(1) not in out:
            out.append(m.group(1))
    return out


def rows(unsupported, links, lca):
    out = []
    for c in unsupported:
        name = c["name"]
        e = lca.get(name, {})
        link = links.get(name)
        if link:
            url, kind = link["url"], link["kind"]
        elif c.get("url", "").startswith("http"):
            url, kind = c["url"], "careers"
        else:
            url, kind = search_url(e.get("legal_name") or name), "search"
        ws = e.get("worksites", [])
        g = group(c.get("reason", ""))
        out.append({
            "n": name, "u": url, "k": kind, "q": e.get("legal_name") or name, "g": g,
            # A sponsor row's reason only repeats the H-1B figures shown in their own columns
            "why": "" if g == "H-1B sponsor" else c.get("reason", ""),
            "lca": e.get("matching_lcas", 0), "fy": e.get("fy_latest_matching", 0),
            "entry": sum(x.get("entry_level", 0) for x in e.get("entities", [])),
            "perm": e.get("perm_matching", 0), "wage": e.get("median_wage") or 0,
            "last": e.get("latest_decision", ""), "nyc": e.get("region") == "nyc",
            "size": e.get("size", ""), "where": ws[:3], "st": states(ws), "t": e.get("titles", [])[:4],
        })
    return out


PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Not covered employers</title>
<style>
body { font-family: system-ui, sans-serif; margin: 1.5rem; background: #fafafa; color: #111; }
h1 { font-size: 1.3rem; margin: 0 0 4px; }
p.lead { color: #555; margin: 0 0 12px; font-size: 0.9rem; max-width: 70rem; }
#bar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 10px; }
#bar input[type=search] { flex: 1 1 260px; padding: 6px 10px; font-size: 0.95rem; border: 1px solid #aaa; border-radius: 6px; }
#bar select, #bar input[type=number], #bar button { padding: 5px 8px; font-size: 0.85rem; border: 1px solid #aaa; border-radius: 6px; background: #fff; }
#bar label { font-size: 0.85rem; color: #333; display: flex; gap: 4px; align-items: center; }
#count { font-size: 0.85rem; color: #555; margin-left: auto; }
table { border-collapse: collapse; width: 100%; background: #fff; font-size: 0.85rem; }
th, td { border-bottom: 1px solid #e3e3e3; padding: 5px 8px; text-align: left; vertical-align: top; }
th { position: sticky; top: 0; background: #f1f1f1; cursor: pointer; user-select: none; white-space: nowrap; }
th.num, td.num { text-align: right; }
th[data-dir=asc]::after { content: " \\25B2"; } th[data-dir=desc]::after { content: " \\25BC"; }
td a { color: #0645ad; text-decoration: none; } td a:hover { text-decoration: underline; }
.tag { display: inline-block; font-size: 0.72rem; padding: 0 6px; border-radius: 999px; margin-left: 6px; border: 1px solid; }
.careers { color: #1b5e20; border-color: #81c784; } .site { color: #8a5300; border-color: #ffb74d; }
.search { color: #555; border-color: #bbb; }
.alt { font-size: 0.75rem; margin-left: 6px; color: #777; }
.why { color: #666; font-size: 0.78rem; max-width: 22rem; }
.muted { color: #888; }
a.back { font-size: 0.85rem; }
</style></head><body>
<a class="back" href="index.html">&larr; Jobs Tracker</a>
<h1>Not covered employers (__TOTAL__)</h1>
<p class="lead">The scout cannot read these employers' job lists yet, so check them directly. Each name opens its careers
page (green), its home page when no careers page was found (amber), or a web search when no website is on file (grey).
H-1B figures count certified quant, risk and finance filings. Updated __UPDATED__.</p>
<div id="bar">
<input type="search" id="q" placeholder="Search name, title or city (space = AND)" autocomplete="off">
<select id="region"><option value="">All US</option><option value="nyc">NYC area</option></select>
<select id="state"><option value="">Any state</option></select>
<select id="kind"><option value="">Any link</option><option value="careers">Careers page</option>
<option value="site">Home page</option><option value="search">Search only</option></select>
<select id="grp"><option value="">Any reason</option></select>
<label>Min filings <input type="number" id="min" min="0" value="0" style="width:4.5rem"></label>
<label><input type="checkbox" id="entry"> Entry-level filings</label>
<label><input type="checkbox" id="perm"> Green card filings</label>
<button type="button" id="reset">Reset</button>
<button type="button" id="csv">Download CSV</button>
<span id="count" role="status" aria-live="polite"></span>
</div>
<table><thead><tr>
<th data-k="n">Employer</th><th data-k="g">Why not covered</th><th data-k="lca" class="num" title="Certified H-1B quant, risk and finance filings, all years loaded">Filings</th>
<th data-k="fy" class="num" title="Filings in the latest fiscal year">Latest FY</th><th data-k="entry" class="num" title="Filings at entry-level titles">Entry</th>
<th data-k="perm" class="num" title="PERM green card filings for matching titles">Green card</th><th data-k="wage" class="num">Median wage</th>
<th data-k="where">Where</th><th data-k="t">Sample titles</th>
</tr></thead><tbody id="rows"></tbody></table>
<script>
const DATA = __DATA__;
const $ = id => document.getElementById(id);
const esc = s => String(s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const LABEL = {careers: "careers", site: "home page", search: "search"};
const KEY = "notCoveredFilters";
const searchUrl = n => "https://www.google.com/search?q=" + encodeURIComponent('"' + n + '" careers');
let sortK = "lca", sortDir = "desc";
for (const s of [...new Set(DATA.flatMap(r => r.st))].sort()) $("state").add(new Option(s, s));
for (const g of [...new Set(DATA.map(r => r.g))].sort()) $("grp").add(new Option(g, g));
const blob = r => (r.n + " " + r.t.join(" ") + " " + r.where.join(" ") + " " + r.why).toLowerCase();
DATA.forEach(r => r.b = blob(r));
function filtered() {
  const words = $("q").value.toLowerCase().split(/\\s+/).filter(Boolean);
  const min = +$("min").value || 0;
  return DATA.filter(r => words.every(w => r.b.includes(w))
    && (!$("region").value || r.nyc) && (!$("state").value || r.st.includes($("state").value))
    && (!$("kind").value || r.k === $("kind").value) && (!$("grp").value || r.g === $("grp").value)
    && r.lca >= min && (!$("entry").checked || r.entry > 0) && (!$("perm").checked || r.perm > 0));
}
function sorted(list) {
  const d = sortDir === "asc" ? 1 : -1;
  return list.sort((a, b) => {
    let x = a[sortK], y = b[sortK];
    if (Array.isArray(x)) { x = x.join(", "); y = y.join(", "); }
    if (typeof x === "string") return d * x.localeCompare(y) || a.n.localeCompare(b.n);
    return d * (x - y) || a.n.localeCompare(b.n);
  });
}
function render() {
  const list = sorted(filtered());
  $("count").textContent = `Showing ${list.length} of ${DATA.length}`;
  $("rows").innerHTML = list.map(r => `<tr>
<td><a href="${esc(r.u)}" target="_blank" rel="noopener">${esc(r.n)}</a><span class="tag ${r.k}">${LABEL[r.k]}</span>${r.k !== "search" ? `<a class="alt" href="${esc(searchUrl(r.q))}" target="_blank" rel="noopener">search</a>` : ""}</td>
<td><div>${esc(r.g)}</div>${r.why ? `<div class="why">${esc(r.why)}</div>` : ""}</td>
<td class="num">${r.lca || ""}</td><td class="num">${r.fy || ""}</td><td class="num">${r.entry || ""}</td>
<td class="num">${r.perm || ""}</td><td class="num">${r.wage ? "$" + r.wage.toLocaleString() : ""}</td>
<td>${esc(r.where.join("; "))}</td><td class="muted">${esc(r.t.join("; "))}</td></tr>`).join("");
  document.querySelectorAll("th").forEach(th => th.dataset.k === sortK ? th.dataset.dir = sortDir : delete th.dataset.dir);
  try { localStorage.setItem(KEY, JSON.stringify(state())); } catch (e) {}
}
const IDS = ["q", "region", "state", "kind", "grp", "min"], CHECKS = ["entry", "perm"];
function state() {
  const s = {sortK, sortDir};
  IDS.forEach(i => s[i] = $(i).value); CHECKS.forEach(i => s[i] = $(i).checked);
  return s;
}
try {
  const s = JSON.parse(localStorage.getItem(KEY) || "{}");
  IDS.forEach(i => { if (s[i] !== undefined) $(i).value = s[i]; });
  CHECKS.forEach(i => { if (s[i] !== undefined) $(i).checked = s[i]; });
  if (s.sortK) { sortK = s.sortK; sortDir = s.sortDir; }
} catch (e) {}
IDS.forEach(i => $(i).addEventListener("input", render));
CHECKS.forEach(i => $(i).addEventListener("change", render));
document.querySelectorAll("th").forEach(th => th.addEventListener("click", () => {
  const k = th.dataset.k;
  sortDir = sortK === k ? (sortDir === "asc" ? "desc" : "asc") : (["n", "g", "where", "t"].includes(k) ? "asc" : "desc");
  sortK = k; render();
}));
$("reset").addEventListener("click", () => {
  IDS.forEach(i => $(i).value = i === "min" ? "0" : ""); CHECKS.forEach(i => $(i).checked = false);
  sortK = "lca"; sortDir = "desc"; render();
});
$("csv").addEventListener("click", () => {
  const q = v => '"' + String(v).replace(/"/g, '""') + '"';
  const head = ["Employer", "Link", "Link type", "Why", "Filings", "Latest FY", "Entry", "Green card", "Median wage", "Where", "Titles"];
  const body = sorted(filtered()).map(r => [r.n, r.u, LABEL[r.k], r.why, r.lca, r.fy, r.entry, r.perm, r.wage,
                                             r.where.join("; "), r.t.join("; ")].map(q).join(","));
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([[head.map(q).join(","), ...body].join("\\n")], {type: "text/csv"}));
  a.download = "not_covered.csv"; a.click();
});
render();
</script>
</body></html>
"""


def build(unsupported, links, lca, updated):
    data = rows(unsupported, links, lca)
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return (PAGE.replace("__TOTAL__", f"{len(data):,}").replace("__UPDATED__", html.escape(updated))
            .replace("__DATA__", blob))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    out = Path(argv[0] if argv else HERE / "docs" / "not_covered.html")
    uns = [c for c in load(DATA / "unsupported.json", {}).get("companies", []) if c.get("name")]
    links = load(DATA / "not_covered_links.json", {}).get("links", {})
    lca = {e["name"]: e for e in load(DATA / "lca_candidates.json", {}).get("employers", [])}
    updated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(build(uns, links, lca, updated), encoding="utf-8")
    kinds = {}
    for r in rows(uns, links, lca):
        kinds[r["k"]] = kinds.get(r["k"], 0) + 1
    print(f"{out}: {len(uns)} employers {kinds}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
