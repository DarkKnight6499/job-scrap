"""A LinkedIn dropdown on each open row of the public page, built in the browser from company and title. Links only."""
import json

MARK = "OUTREACH_LINKS_MARK"
PEOPLE_URL = 'https://www.linkedin.com/search/results/people/?keywords={q}'
CONTENT_URL = 'https://www.linkedin.com/search/results/content/?keywords={q}&datePosted=%22{window}%22&sortBy=%22date_posted%22'
SCHOOL_TERM = "Rutgers"
NETWORK_1ST_2ND = '&network=%5B%22F%22%2C%22S%22%5D'
POST_WINDOW = 'past-month'
COMPANY_ALIASES = {"BNY Pershing": "BNY"}  # name as used on LinkedIn
MANAGER_TITLES = {1: ["Vice President", "AVP", "Director", "Manager"],
                  2: ["Vice President", "Director", "Executive Director", "Head of"],
                  3: ["Director", "Executive Director", "Managing Director", "Head of"],
                  4: ["Managing Director", "Head of", "Chief"],
                  5: ["Chief", "Head of"]}
LEVEL_RULES = [  # (regex, level index); first match wins
    (r"\b(managing director|md|head of|chief)\b", 5),
    (r"\bdirector\b|\bexecutive director\b|\bsvp\b|\bsenior vice president\b", 4),
    (r"\bvp\b|\bvice president\b", 3),
    (r"\bavp\b|\bassistant vice president\b|\bsenior associate\b|\bsenior analyst\b|\bsr\.? |\bmanager\b", 2),
    (r"\bassociate\b|\banalyst\b|\bspecialist\b|\bofficer\b", 1),
]
FUNCTION_TERMS = [
    "counterparty credit risk", "counterparty risk", "market risk", "credit risk", "liquidity risk", "model risk", "operational risk", "enterprise risk",
    "interest rate risk", "asset liability management", "alm", "treasury", "liquidity", "funds transfer pricing", "capital planning", "balance sheet",
    "stress testing", "regulatory reporting", "model validation", "quantitative", "xva", "derivatives", "fixed income", "structured finance",
    "capital markets", "corporate development", "strategic finance", "fp&a", "financial planning", "investor relations", "portfolio", "credit research",
    "equity research", "investment risk", "securities finance", "collateral", "repo", "pricing", "analytics", "corporate planning",
    "financial planning and analysis", "model development", "strategic intelligence", "investment research", "regulatory capital",
]
SCRIPT = r"""<style>
.or-box{float:right;margin:0 0 2px 6px}
.or-btn{font-size:0.72rem;padding:0 5px;cursor:pointer}
.or-btn::before{content:'in \25BE'}  /* CSS content: the page's search and category filters read cell textContent */
.or-menu{position:fixed;z-index:1000;background:#fff;color:#111;border:1px solid #bbb;border-radius:6px;box-shadow:0 4px 14px rgba(0,0,0,.18);padding:4px 0;min-width:170px;font-size:0.82rem}
.or-menu a{display:block;width:100%;box-sizing:border-box;text-align:left;padding:5px 12px;border:0;background:none;font:inherit;color:#1d4ed8;text-decoration:none;cursor:pointer}
.or-menu a:hover{background:#eef2ff}
</style>
<script>
(function() {
  var C = __DATA__;
  var cols = new WeakMap();  // header scan once per table: per-row thead scans made 13k rows take a minute
  function cellOf(tr, name) {
    var t = tr.closest('table'); if (!t) return null;
    var c = cols.get(t);
    if (!c) { c = []; Array.prototype.forEach.call(t.querySelectorAll('thead th'), function(th) { c.push(th.textContent.trim().toLowerCase()); }); cols.set(t, c); }
    for (var i = 0; i < c.length; i++) if (c[i].indexOf(name) === 0) return tr.cells[i] || null;
    return null;
  }
  function textOf(el) {
    if (!el) return '';
    var c = el.cloneNode(true);
    Array.prototype.forEach.call(c.querySelectorAll('span, button'), function(s) { s.remove(); });
    return c.textContent.trim();
  }
  function esc(s) { return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }
  // Mirrors find_contacts.functions_for on the title alone.
  function functionOf(role) {
    var low = role.toLowerCase();
    var hit = C.terms.filter(function(t) { return new RegExp('(^|[^a-z0-9])' + esc(t) + '($|[^a-z0-9])').test(low); });
    hit = hit.filter(function(t) { return !hit.some(function(u) { return u !== t && u.indexOf(t) >= 0; }); });
    hit.sort(function(a, b) { return b.split(' ').length - a.split(' ').length; });
    return hit[0] || role.split(/\s+/).slice(0, 3).join(' ');
  }
  function levelOf(role) {
    var low = role.toLowerCase();
    for (var i = 0; i < C.levels.length; i++) if (new RegExp(C.levels[i][0]).test(low)) return C.levels[i][1];
    return 1;
  }
  function people(q, warm) { return C.people.replace('{q}', encodeURIComponent(q)) + (warm ? C.warm : ''); }
  function posts(q) { return C.content.replace('{q}', encodeURIComponent(q)).replace('{window}', C.window); }
  function linksFor(company, role) {
    var co = C.aliases[company] || company, fn = functionOf(role), mgr = C.managers[levelOf(role)];
    return [['Manager, 1st/2nd', people(co + ' ' + fn + ' ' + mgr[0], true)], ['Hiring chain', people(co + ' ' + fn + ' ' + mgr[0] + ' OR ' + mgr[1])],
            ['Rutgers', people(C.school + ' ' + co)], ['Recruiters', people(co + ' recruiter ' + fn)], ['Posts, past month', posts(co + ' hiring ' + fn)]];
  }
  // One menu for the whole page, fixed to the window so the scrolling table cells cannot clip it.
  var menu = null, owner = null;
  function close() { if (menu) menu.remove(); menu = owner = null; }
  function open(btn, company, role) {
    close();
    menu = document.createElement('div'); menu.className = 'or-menu'; owner = btn;
    linksFor(company, role).forEach(function(l) {
      var a = document.createElement('a'); a.textContent = l[0]; a.href = l[1]; a.target = '_blank'; a.rel = 'noopener'; menu.appendChild(a);
    });
    document.body.appendChild(menu);
    var r = btn.getBoundingClientRect(), h = menu.offsetHeight, w = menu.offsetWidth;
    menu.style.top = (r.bottom + h > window.innerHeight ? Math.max(0, r.top - h) : r.bottom) + 'px';
    menu.style.left = Math.max(4, Math.min(r.left, window.innerWidth - w - 8)) + 'px';
  }
  document.addEventListener('click', function(e) { if (menu && !menu.contains(e.target)) close(); });
  document.addEventListener('keydown', function(e) { if (e.key === 'Escape') close(); });
  window.addEventListener('scroll', close, true);
  window.addEventListener('resize', close);
  function build(company, role) {
    var box = document.createElement('span'); box.className = 'or-box';
    var b = document.createElement('button'); b.type = 'button'; b.className = 'or-btn';
    b.title = 'LinkedIn search links'; b.setAttribute('aria-label', 'LinkedIn search links');
    b.addEventListener('click', function(e) { e.preventDefault(); e.stopPropagation(); if (owner === b) close(); else open(b, company, role); });
    box.appendChild(b);
    return box;
  }
  function decorate(tr) {
    if (tr.querySelector('.or-box') || tr.getAttribute('data-spons') === 'Blocked') return;
    var rc = cellOf(tr, 'role'), cc = cellOf(tr, 'company'), a = rc && rc.querySelector('a');
    if (!a || !cc) return;  // closed rows have no posting link
    var company = textOf(cc), role = textOf(a);
    if (company && role) rc.insertBefore(build(company, role), rc.firstChild);
  }
  // Buttons are added only for rows near the viewport; decorating every row at load froze the page for a minute.
  var io = 'IntersectionObserver' in window ? new IntersectionObserver(function(es) {
    es.forEach(function(e) { if (e.isIntersecting) { io.unobserve(e.target); decorate(e.target); } });
  }, {rootMargin: '1000px 0px'}) : null;
  function watch(tr) { if (io) io.observe(tr); else decorate(tr); }
  function sweep(root) { Array.prototype.forEach.call(root.querySelectorAll('table tbody tr'), watch); }
  new MutationObserver(function(ms) {
    ms.forEach(function(m) {
      Array.prototype.forEach.call(m.addedNodes, function(n) {
        if (n.nodeType !== 1) return;
        if (n.tagName === 'TR') watch(n); else sweep(n);
      });
      // the compact page drops rows on every filter change; stop observing them so they can be freed
      if (io) Array.prototype.forEach.call(m.removedNodes, function(n) { if (n.tagName === 'TR') io.unobserve(n); });
    });
  }).observe(document.body, {subtree: true, childList: true});
  sweep(document);
})();
</script>"""


def block():
    data = dict(terms=FUNCTION_TERMS, levels=LEVEL_RULES, managers=MANAGER_TITLES, aliases=COMPANY_ALIASES,
                school=SCHOOL_TERM, people=PEOPLE_URL, content=CONTENT_URL, warm=NETWORK_1ST_2ND, window=POST_WINDOW)
    return f"<!--{MARK}-->" + SCRIPT.replace("__DATA__", json.dumps(data).replace("</", "<\\/"))
