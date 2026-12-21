// mailtracker.js - classify job-application mail and match it to job-scrap queue rows.
//
// Shared by the n8n workflow (n8n/job_mail_tracker.json, built by n8n/build_workflow.py, which inlines this file into
// its Code nodes) and by the tests (n8n/tests/*.test.js, run with `node --test n8n/tests`). No require(), no network:
// n8n Code nodes run it as plain JavaScript.
//
// Rules only. Anything the rules cannot place becomes type "other" and goes to the Needs review tab, not to an AI call.

const MT = (() => {
  const ATS_SENDER = /(myworkday\.com|cloud\.oracle\.com|comeet-notifications\.com|paylocity\.com|workday\.|greenhouse(-mail)?\.io|icims\.com|lever\.co|oraclecloud\.com|taleo\.net|successfactors|smartrecruiters\.com|ashbyhq\.com|adp\.com|jobvite\.com|paradox\.ai|modernhire\.com|hirevue\.com|hackerrank(forwork)?\.com|codesignal\.com|avature\.net|eightfold\.ai|phenompeople\.com|dayforcehcm\.com|ultipro\.com|ukg\.com|bamboohr\.com|workable\.com|recruitee\.com|jazzhr\.com|breezy\.hr)/i;
  const NOREPLY = /(^|[._-])(no-?reply|do[_-]?not[_-]?reply|donotreply|notifications?|noreply|mailer|careers?|recruiting|jobs|talent|hr|workday)([._-]|@|\d|$)/i;

  const REJECT = [
    /not (?:to )?mov(?:e|ing) forward/i, /will not be moving forward/i, /won'?t be moving forward/i,
    /decided to (?:pursue|move forward with|proceed with) other/i, /pursue other candidates/i,
    /move forward with (?:other )?candidates/i, /(?:position|role|requisition) has been (?:filled|closed|cancelled)/i,
    /no longer (?:under consideration|being considered|considering)/i, /(?:have|has) not been selected/i,
    /were not selected/i, /regret to inform/i, /decided not to (?:proceed|move forward|pursue)/i,
    /not (?:be )?proceed(?:ing)? with your (?:application|candidacy)/i, /unable to (?:move forward|offer you)/i,
    /other (?:applicants|candidates) whose/i, /application (?:was|has been) unsuccessful/i,
  ];
  const SPONSOR_NO = /(?:\bnot\b|\bunable to\b|\bcannot\b|\bcan'?t\b|\bno\b|\bwithout\b)[^.\n]{0,60}\bsponsor/i;
  const SPONSOR_NEED = /(?:you (?:will )?(?:require|need)[^.\n]{0,40}sponsor|requir(?:e|es|ing) (?:visa |employment |immigration )?sponsorship|employment requirements|immigration (?:support|sponsorship)|work authori[sz]ation)/i;
  const SPONSOR_ROLE = /sponsor[^.\n]{0,60}(?:for this (?:position|role|opportunity)|this particular)|(?:for this (?:position|role)|this particular (?:position|role))[^.\n]{0,60}sponsor/i;
  const ASSESS_SENDER = /(hackerrank|codesignal|hirevue|pymetrics|harver|shl\.com|testgorilla|criteriacorp|mettl|imocha|karat\.com|vervoe)/i;
  const ASSESS_SUBJECT = /\b(assessment|online test|math test|coding (?:test|challenge)|hackerrank|codesignal|hirevue|pymetrics|aptitude)\b/i;
  const INTERVIEW_SENDER = /(modernhire\.com|paradox\.ai|goodtime\.io|calendly\.com|gem\.com)/i;
  const INTERVIEW_SUBJECT = /\b(interview|phone screen|screening call|schedule (?:a|your) (?:call|time|conversation)|your availability)\b/i;
  const NOT_INVITE = /\b(feedback|survey|reminder|thank you for interviewing)\b/i;
  const CONFIRM_SUBJECT = /(thank(?:s| you) for (?:applying|your application|your interest|considering)|application (?:received|submitted|confirmation)|we(?:'ve| have)? received your application|your application (?:to|for|with)|received your (?:application|resume)|application for )/i;
  const ROLE_STRIP = /\s*(?:\(|-|–|—|#|\bJob ID\b|\bReq(?:uisition)?\b)?\s*(?:[A-Z]{0,4}[-_]?\d[\d-]{3,}\d(?:-WD)?)\)?\s*/g;
  const COMPANY_NOISE = /\b(workday|recruiting|recruitment|careers?|talent acquisition|talent|human resources|hr|notifications?|team|jobs?|global|people)\b/gi;
  const SUFFIX = /\b(inc|incorporated|llc|ltd|limited|plc|corp|corporation|co|company|n\.?a|group|holdings?|the|usa|us|na|financial|bank|bancorp|services)\b/g;
  const RANK = { applied: 1, assessment: 2, interview: 3, offer: 4, rejected: 5 };
  const STATUS_OF = { confirmation: "applied", assessment: "assessment", interview: "interview",
                      rejection: "rejected", sponsorship_rejection: "rejected" };

  function addrOf(from) {
    if (!from) return { address: "", name: "" };
    if (typeof from === "object") {
      const v = (from.value && from.value[0]) || {};
      return { address: (v.address || "").toLowerCase(), name: v.name || "" };
    }
    const m = String(from).match(/^\s*"?([^"<]*?)"?\s*<([^>]+)>/);
    return m ? { address: m[2].trim().toLowerCase(), name: m[1].trim() } : { address: String(from).trim().toLowerCase(), name: "" };
  }

  // n8n's Gmail node returns either the full message (simplify off) or a simplified one; accept both.
  function normalizeMail(j) {
    const from = addrOf(j.from || j.From);
    let text = j.text || j.textPlain || j.plaintextBody || "";
    if (!text && j.html) text = String(j.html).replace(/<style[\s\S]*?<\/style>|<script[\s\S]*?<\/script>/gi, " ").replace(/<[^>]+>/g, " ").replace(/&nbsp;/g, " ").replace(/&amp;/g, "&");
    if (!text) text = j.snippet || "";
    return {
      id: j.id || "", threadId: j.threadId || j.id || "",
      subject: (j.subject || j.Subject || "").replace(/\s+/g, " ").trim(),
      from: from.address, fromName: from.name,
      date: j.date ? new Date(j.date).toISOString() : (j.internalDate ? new Date(Number(j.internalDate)).toISOString() : ""),
      text: String(text).slice(0, 6000), html: String(j.html || "").slice(0, 20000),
      labels: j.labelIds || j.labels || [],
    };
  }

  function hasReject(text) {
    for (const re of REJECT) {
      const m = text.match(re);
      if (!m) continue;
      const before = text.slice(Math.max(0, m.index - 40), m.index);
      if (/\b(if|should|in the event|whether)\b[^.]*$/i.test(before)) continue; // "if we decide not to move forward ..."
      return true;
    }
    return false;
  }

  function classify(mail) {
    const s = mail.subject, t = mail.text, f = mail.from;
    const out = { type: "ignore", sponsorScope: "" };
    if ((mail.labels || []).includes("SENT")) return out;
    if (/linkedin\.com$/.test(f)) {
      if (!/^jobs-noreply@/.test(f)) return out;
      let m = s.match(/your application was sent to (.+)$/i);
      if (m) {
        const lines = t.split(/\n/).map((x) => x.trim()).filter(Boolean);
        const i = lines.findIndex((x) => /your application was sent to/i.test(x));
        return { ...out, type: "confirmation", company: m[1].trim(), role: lines[i + 1] && !/^https?:/.test(lines[i + 1]) ? lines[i + 1] : "" };
      }
      m = s.match(/^your application to (.+) at (.+)$/i);
      if (m && (/your update from/i.test(t) || /application_rejected/i.test(mail.html + t))) {
        return { ...out, type: "rejection", company: m[2].trim(), role: m[1].trim() };
      }
      return out;
    }
    const body = s + "\n" + t;
    const sponsorNo = SPONSOR_NO.test(body), sponsorNeed = SPONSOR_NEED.test(body);
    const reject = hasReject(body);
    if (sponsorNo && (reject || sponsorNeed)) {
      return { ...out, type: "sponsorship_rejection", sponsorScope: SPONSOR_ROLE.test(body) ? "role" : "company" };
    }
    if (reject) return { ...out, type: "rejection" };
    if (ASSESS_SENDER.test(f) || ASSESS_SUBJECT.test(s)) return { ...out, type: "assessment" };
    if ((INTERVIEW_SENDER.test(f) || INTERVIEW_SUBJECT.test(s)) && !NOT_INVITE.test(s)) return { ...out, type: "interview" };
    if (CONFIRM_SUBJECT.test(s) || /(thank you for applying|we have received your application|received your application)/i.test(t.slice(0, 600))) {
      return { ...out, type: "confirmation" };
    }
    if (/\b(feedback|survey)\b/i.test(s)) return out; // "rate your interview experience" surveys
    if (/\b(application (?:status )?update|update (?:on|regarding) your (?:recent )?application|status of your application)\b/i.test(s)) {
      return { ...out, type: "other" }; // an ATS status mail that no rule placed: worth a look
    }
    // A person (not an ATS robot) writing about a role is worth a look; robots that fit no rule are ignored.
    if (!ATS_SENDER.test(f) && !NOREPLY.test(f.split("@")[0]) && /\b(role|position|application|interview|opportunity|candidacy)\b/i.test(s)) {
      return { ...out, type: "other" };
    }
    return out;
  }

  function cleanRole(r) {
    if (!r) return "";
    let x = r.replace(ROLE_STRIP, " ").replace(/\s+/g, " ").replace(/^[\s:–—-]+|[\s:!.–—-]+$/g, "").trim();
    x = x.replace(/^(?:for |of )?(?:the|our|a|an) /i, "").replace(/ (?:position|role|opening|opportunity|job)$/i, "")
         .replace(/ (?:at|with) [A-Z][\w&.' ]+$/, "").replace(/ \((?:open|ID|Job number)[^)]*\)?$/i, "").trim();
    return /^(update|application|received|thank you)$/i.test(x) ? "" : x;
  }

  function extractRole(mail) {
    const s = mail.subject, t = mail.text.slice(0, 1500);
    const subj = [
      /applying (?:for|to) the (.+?) (?:role|position)\b/i,
      /(?:thanks|thank you) for applying (?:for|to) (?:the )?(.+?) at [A-Z]/i,
      /application received for (.+)$/i,
      /we received your application for (.+)$/i,
      /update regarding your application for (.+?)(?: job id|$)/i,
      /thank you for applying to (?:[A-Z][\w&. ]+ - \d+ - )?(.+?) at .+$/i,
      /thank you for applying to (?:[A-Z][\w&. ]+ - \d+ - )(.+)$/i,
      /thank you for your interest in (?:[^:]+: )?(.+?) (?:position|role)$/i,
      /thank you for your interest[^:]*: (.+)$/i,
      /thank you for your interest in (?:the )?(.+?) (?:opportunity|position|role)\b/i,
      /your application (?:status )?for (?:the position of )?(.+?)(?: \(|$)/i,
      /job application (?:to [^:]+: )(.+)$/i,
      /application status update - (.+?) - /i,
      /application update - (.+)$/i,
      /application for (.+?)(?: at |$)/i,
      /interview (?:with|at) .+? for (.+)$/i,
      /invited to interview with \S+(?: \S+)?\s{1,2}(.+)$/i,
    ];
    for (const re of subj) {
      const m = s.match(re);
      if (m && m[1] && m[1].length > 3) return cleanRole(m[1]);
    }
    const bod = [
      /interest in the role of (.+?)(?:[.\n]|-\d{5,})/i,
      /interest in the (.+?) (?:position|role|opportunity)\b/i,
      /(?:application|applying) for the (.+?) (?:position|role)\b/i,
      /for the position of (.+?)[.\n]/i,
      /received your application (?:for|to) (?:the )?(.+?)(?: \((?:ID|Job)| position| role|,? requisition|\. )/i,
      /(?:submit(?:ting)? (?:your |an )?application|apply|applying) for (?:the |our )?(.+?)(?: position| role| opening| \(|, \d| - \d|\. )/i,
      /your application for (.+?) has been received/i,
      /review(?:ed|ing)? your application for (?:the )?(.+?)\s*\./i,
      /interest in the position (?:of )?(.+?)\.\s/i,
      /Job Application: [^-\n]+ - (.+?)(?: \(|\n|$)/i,
    ];
    for (const re of bod) {
      const m = t.match(re);
      if (m && m[1] && m[1].length > 3 && m[1].length < 120) return cleanRole(m[1]);
    }
    return "";
  }

  function normCompany(n) {
    return String(n || "").toLowerCase().replace(/&/g, " and ").replace(/_\d+$/, "").replace(/[^a-z0-9 ]+/g, " ")
      .replace(SUFFIX, " ").replace(/\s+/g, " ").trim();
  }

  function companyHints(mail) {
    const hints = [];
    const [local, domain = ""] = mail.from.split("@");
    if (/myworkday\.com$/.test(domain)) hints.push({ tenant: local.replace(/^donotreply/, "").replace(/^noreply/, "") });
    const dom = domain.replace(/^(mail\.)?(notices\.|workday\.|careers?\.|jobs\.|email\.|recruiting\.|people\.|talent\.)+/, "").split(".");
    if (dom.length >= 2 && !ATS_SENDER.test(domain)) hints.push({ name: dom[dom.length - 2] });
    const subj = mail.subject;
    for (const re of [/ at ([^:!?|]+?)[!.]*$/i, /applying to ([A-Z][^!:|-]+?)!*$/i, /interest in ([A-Z][^!:|]+?)[!.]*$/i,
                      /with ([A-Z][^!:|]+?)!*$/i, /^([A-Z][\w&.' ]+?) (?:careers|application|- application)/i,
                      /interview with ([A-Z][\w&.' ]+?)\s{1,2}/i, /^([A-Z][\w&.' ]+?)(?:: | phone interview)/i]) {
      const m = subj.match(re);
      if (m) hints.push({ name: m[1].trim() });
    }
    for (const re of [/(?:position|role|opportunity|opening) (?:with|at) ([A-Z][\w&.' -]{1,40}?)[.,!\n]/,
                      /(?:interest in|applying to|apply to|joining|career with) ([A-Z][\w&.' -]{1,40}?)[.,!\n]/]) {
      const m = mail.text.match(re);
      if (m) hints.push({ name: m[1].trim() });
    }
    if (mail.fromName) hints.push({ name: mail.fromName.replace(COMPANY_NOISE, " ").replace(/\s+/g, " ").trim() });
    const STOP = /^(your|you|we|our|thank|thanks|update|application|job|the|this|hello|hi|dear|great news|action needed)$/i;
    return hints.filter((h) => (h.name || h.tenant || "").length > 1 && !(h.name && STOP.test(h.name.trim())));
  }

  function exactKey(n) {
    return String(n || "").toLowerCase().replace(/&/g, " and ").replace(/_\d+$/, "").replace(/[^a-z0-9]+/g, "");
  }

  function prepareIndex(index) {
    if (index._prepared) return index;
    const byNorm = new Map(), byExact = new Map(), byTenant = new Map(), byToken = new Map(), rowsByCompany = new Map();
    for (const c of index.companies || []) {
      byExact.set(exactKey(c), c);
      const k = normCompany(c);
      if (k) byNorm.set(k, byNorm.has(k) && byNorm.get(k) !== c ? null : c); // null: two companies share the short name
    }
    for (const [t, cs] of Object.entries(index.tenants || {})) byTenant.set(t, cs);
    (index.rows || []).forEach((r, i) => {
      const [, company, , , tokens] = r;
      if (!rowsByCompany.has(company)) rowsByCompany.set(company, []);
      rowsByCompany.get(company).push(i);
      for (const tok of tokens || []) {
        if (!byToken.has(tok)) byToken.set(tok, []);
        byToken.get(tok).push(i);
      }
    });
    Object.assign(index, { _prepared: true, byNorm, byExact, byTenant, byToken, rowsByCompany });
    return index;
  }

  function resolveCompany(hints, index, explicit) {
    // LinkedIn names the company itself: no guessing from other parts of the mail
    const names = explicit ? [{ name: explicit }] : hints;
    for (const h of names) {
      if (h.tenant && index.byTenant.has(h.tenant)) return { companies: index.byTenant.get(h.tenant), how: "workday_tenant" };
    }
    for (const h of names) {
      if (h.name && index.byExact.has(exactKey(h.name))) return { companies: [index.byExact.get(exactKey(h.name))], how: "company_name" };
    }
    for (const h of names) {
      if (!h.name) continue;
      const n = normCompany(h.name);
      if (n && index.byNorm.get(n)) return { companies: [index.byNorm.get(n)], how: "company_name" };
    }
    for (const h of names) { // "Citi" vs "Citigroup Inc", "MUFG" vs "MUFG Americas": one name starting the other
      if (!h.name) continue;
      const n = normCompany(h.name);
      if (n.length < 4) continue;
      const hit = [...index.byNorm.entries()].filter(([k, v]) => v && (k.startsWith(n + " ") || n.startsWith(k + " ")));
      if (hit.length === 1) return { companies: [hit[0][1]], how: "company_prefix" };
    }
    return { companies: [], how: "" };
  }

  function mailTokens(text) {
    const out = new Set();
    const re = /(?<![A-Za-z0-9])([A-Za-z]{0,4}[-_]?\d[\d-]{3,}\d)(?![A-Za-z0-9])/g;
    for (const m of text.matchAll(re)) {
      for (const v of new Set([m[1], m[1].replace(/-\d{1,2}$/, "")])) {
        const tok = v.toUpperCase().replace(/[^A-Z0-9]/g, "");
        const digits = tok.replace(/\D/g, "");
        if (/[A-Z]/.test(tok) && digits.length >= 5) out.add(tok);
        if (digits.length >= 6) out.add(digits); // bare numbers need 6+ digits: zip codes and years must not match
      }
    }
    return [...out];
  }

  function words(s) {
    return new Set(String(s || "").toLowerCase().replace(/&/g, " and ").replace(/\b(sr)\b/g, "senior").replace(/\b(mgr)\b/g, "manager")
      .split(/[^a-z0-9]+/).filter((w) => w.length > 1 && !["the", "and", "of", "for", "in", "us", "to", "at"].includes(w)));
  }

  function titleScore(a, b) {
    const A = words(a), B = words(b);
    if (!A.size || !B.size) return 0;
    let both = 0;
    for (const w of A) if (B.has(w)) both++;
    return (2 * both) / (A.size + B.size);
  }

  function match(mail, cls, index) {
    prepareIndex(index);
    const role = cleanRole(cls.role || extractRole(mail));
    const hints = companyHints(mail);
    const resolved = resolveCompany(hints, index, cls.company);
    const company = resolved.companies.length === 1 ? resolved.companies[0] : (resolved.companies[0] || cls.company || (hints.find((h) => h.name) || {}).name || "");
    const res = { company, inIndex: resolved.companies.length > 0, role, queueId: "", how: "", score: 0, reqId: "" };
    const allowed = new Set(resolved.companies);
    const toks = mailTokens(mail.subject + "\n" + mail.text.slice(0, 3000));
    const tokenHits = new Map();
    for (const tok of toks) {
      for (const i of index.byToken.get(tok) || []) {
        const row = index.rows[i];
        if (allowed.size && !allowed.has(row[1])) continue;
        if (!allowed.size && tok.replace(/\D/g, "").length < 7) continue;
        tokenHits.set(i, tok);
      }
    }
    if (tokenHits.size) {
      const ranked = [...tokenHits.keys()].sort((x, y) => titleScore(role, index.rows[y][2]) - titleScore(role, index.rows[x][2]));
      const lineage = new Set(ranked.map((i) => index.rows[i][2].toLowerCase() + "|" + index.rows[i][1]));
      if (lineage.size === 1 || titleScore(role, index.rows[ranked[0]][2]) >= 0.6) {
        const row = index.rows[ranked[0]];
        return { ...res, company: row[1], inIndex: true, role: row[2] || role, queueId: row[0], how: "req_id", score: 1, reqId: tokenHits.get(ranked[0]) };
      }
    }
    if (role && resolved.companies.length) {
      let best = -1, bestScore = 0;
      for (const c of resolved.companies) {
        for (const i of index.rowsByCompany.get(c) || []) {
          const sc = titleScore(role, index.rows[i][2]);
          const prefer = sc > bestScore || (sc === bestScore && best >= 0 && index.rows[i][5] === "applied" && index.rows[best][5] !== "applied");
          if (prefer) { best = i; bestScore = sc; }
        }
      }
      if (best >= 0 && bestScore >= 0.75) {
        const row = index.rows[best];
        return { ...res, company: row[1], role: row[2] || role, queueId: row[0], how: resolved.how + "+title", score: Math.round(bestScore * 100) / 100 };
      }
    }
    return { ...res, how: resolved.companies.length ? resolved.how : "none", reqId: toks.find((t) => /[A-Z]/.test(t)) || "" };
  }

  function appKey(company, role, queueId) {
    if (queueId) return queueId;
    return normCompany(company) + "|" + String(role || "").toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
  }

  function mailLink(mail) {
    return mail.threadId ? "https://mail.google.com/mail/u/0/#all/" + mail.threadId : "";
  }

  // Fold one run's events into the Applications rows. Status only moves forward (applied < assessment < interview <
  // offer); rejected closes a row, and an interview after a rejection reopens it with a note.
  function foldApplications(existing, events) {
    const rows = new Map(existing.filter((r) => r.app_key).map((r) => [String(r.app_key), { ...r }]));
    const touched = new Set(), review = [];
    const sorted = [...events].sort((a, b) => String(a.date).localeCompare(String(b.date)));
    for (const ev of sorted) {
      const status = STATUS_OF[ev.type];
      if (!status) continue;
      let key = appKey(ev.company, ev.role, ev.queue_id);
      if (!rows.has(key) && status !== "applied" && !ev.queue_id) {
        // a rejection or invite that names no role: attach it to the one open application at that company, if only one
        const open = [...rows.values()].filter((r) => normCompany(r.company) === normCompany(ev.company) && r.status !== "rejected");
        if (open.length === 1) key = String(open[0].app_key);
        else if (open.length > 1 && !ev.role) { review.push({ ...ev, reason: "several open applications at this company" }); continue; }
        else if (!ev.role) key = appKey(ev.company, "role unknown " + String(ev.msg_id || ev.date)); // applied before the Sheet existed
      }
      const cur = rows.get(key);
      if (!cur) {
        rows.set(key, { app_key: key, company: ev.company, role: ev.role, req_id: ev.req_id, queue_id: ev.queue_id,
                        status, applied_on: status === "applied" ? ev.date.slice(0, 10) : "", last_update: ev.date.slice(0, 10),
                        last_type: ev.type, sponsorship: ev.type === "sponsorship_rejection" ? ev.sponsor_scope || "yes" : "",
                        match: ev.match, mail_link: ev.mail_link, note: status === "applied" ? "" : "first mail seen was " + ev.type });
        touched.add(key);
        continue;
      }
      const next = { ...cur, last_update: ev.date.slice(0, 10), last_type: ev.type, mail_link: ev.mail_link };
      if (!next.role && ev.role) next.role = ev.role;
      if (!next.queue_id && ev.queue_id) next.queue_id = ev.queue_id;
      if (!next.req_id && ev.req_id) next.req_id = ev.req_id;
      if (status === "applied" && !next.applied_on) next.applied_on = ev.date.slice(0, 10);
      if (cur.status === "rejected" && (status === "interview" || status === "offer")) {
        next.status = status; next.note = "reopened: " + ev.type + " after a rejection, check";
      } else if (cur.status !== "rejected" && (RANK[status] || 0) > (RANK[cur.status] || 0)) {
        next.status = status;
      }
      if (ev.type === "sponsorship_rejection") next.sponsorship = ev.sponsor_scope || "yes";
      rows.set(key, next);
      touched.add(key);
    }
    const clean = (r) => { const { row_number, ...rest } = r; return rest; }; // n8n's read adds row_number
    return { rows: [...touched].map((k) => clean(rows.get(k))), all: [...rows.values()], review };
  }

  // Companies to propose for data/low_odds.json: company-wide sponsorship wording counts after one mail, wording tied to
  // one role after two. Already listed names and aliases are skipped.
  function lowOddsCandidates(allEvents, lowOdds) {
    const listed = new Set();
    for (const c of (lowOdds && lowOdds.companies) || []) for (const n of [c.name, ...(c.aliases || [])]) if (n) listed.add(normCompany(n));
    const by = new Map();
    for (const ev of allEvents) {
      if (ev.type !== "sponsorship_rejection" || !ev.company) continue;
      const k = normCompany(ev.company);
      if (!k || listed.has(k)) continue;
      const cur = by.get(k) || { name: ev.company, inIndex: false, company: 0, role: 0 };
      cur[ev.sponsor_scope === "role" ? "role" : "company"]++;
      if (String(ev.in_index) === "true") { cur.name = ev.company; cur.inIndex = true; }
      by.set(k, cur);
    }
    return [...by.values()].filter((c) => c.company >= 1 || c.role >= 2).map((c) => c.name).sort();
  }

  // One run of the "Classify and match" Code node. Returns plain objects; each carries _route for the Switch node.
  function runClassify({ mails, pastEvents, apps, index }) {
    prepareIndex(index);
    const seen = new Set(pastEvents.map((e) => String(e.msg_id || "")).filter(Boolean));
    const events = [], review = [], out = [];
    const done = new Set();
    for (const raw of mails) {
      const mail = normalizeMail(raw);
      if (!mail.id || seen.has(mail.id) || done.has(mail.id)) continue;
      done.add(mail.id);
      const cls = classify(mail);
      if (cls.type === "ignore") continue;
      const m = match(mail, cls, index);
      const ev = { msg_id: mail.id, thread_id: mail.threadId, date: mail.date, type: cls.type, company: m.company,
                   role: m.role, req_id: m.reqId, queue_id: m.queueId, match: m.how + (m.score && m.score < 1 ? " " + m.score : ""),
                   in_index: String(m.inIndex), sponsor_scope: cls.sponsorScope, from: mail.from, subject: mail.subject.slice(0, 200),
                   mail_link: mailLink(mail) };
      events.push(ev);
      if (cls.type === "other") review.push({ ...ev, reason: "a person wrote about a role; no rule placed it" });
    }
    const folded = foldApplications(apps, events);
    for (const ev of events) out.push({ _route: "event", ...ev });
    for (const row of folded.rows) out.push({ _route: "application", ...row });
    for (const r of [...review, ...folded.review]) out.push({ _route: "review", msg_id: r.msg_id, date: r.date, type: r.type,
      company: r.company, role: r.role, reason: r.reason, subject: r.subject, mail_link: r.mail_link });
    const untracked = new Map();
    for (const ev of events) {
      if (ev.in_index === "true" || !ev.company || ev.type === "other") continue;
      untracked.set(normCompany(ev.company), { _route: "untracked", company: ev.company, last_seen: ev.date.slice(0, 10),
                                               example_role: ev.role, example_subject: ev.subject, mail_link: ev.mail_link });
    }
    out.push(...untracked.values());
    if (events.length) {
      const ids = [...new Set(folded.all.map((r) => String(r.queue_id || "")).filter(Boolean))].sort();
      if (ids.length) out.push({ _route: "applied", ids });
      const lowOdds = lowOddsCandidates([...pastEvents, ...events], null);
      if (lowOdds.length) out.push({ _route: "lowodds", companies: lowOdds });
    }
    return out;
  }

  function b64encode(s) {
    if (typeof Buffer !== "undefined") return Buffer.from(s, "utf8").toString("base64");
    return btoa(unescape(encodeURIComponent(s)));
  }
  function b64decode(s) {
    const clean = String(s || "").replace(/\s+/g, "");
    if (typeof Buffer !== "undefined") return Buffer.from(clean, "base64").toString("utf8");
    return decodeURIComponent(escape(atob(clean)));
  }

  // GET /contents/applied.json?ref=<branch> (full response, never error) -> the PUT body, or changed=false.
  function planApplied(resp, ids, branch, today) {
    const status = Number(resp.statusCode || 0);
    let current = [], sha;
    if (status === 200) {
      sha = resp.body.sha;
      try { current = (JSON.parse(b64decode(resp.body.content)).ids || []); } catch (e) { current = []; }
    } else if (status === 404 && /no commit found for the ref/i.test(JSON.stringify(resp.body || ""))) {
      throw new Error("The " + branch + " branch does not exist yet. Create it once from main (see n8n/README.md, step 2).");
    } else if (status !== 404) {
      throw new Error("GitHub returned " + status + " reading applied.json: " + JSON.stringify(resp.body || "").slice(0, 300));
    }
    // ids only ever accumulate: an application the Sheet no longer lists keeps its applied mark
    const merged = [...new Set([...current, ...ids])].sort();
    if (merged.length === current.length && merged.every((x, i) => x === [...current].sort()[i])) return { changed: false };
    const content = JSON.stringify({ ids: merged, updated: today }, null, 1) + "\n";
    const body = { message: "Applied ids from the n8n mail flow (" + (merged.length - current.length) + " new)", content: b64encode(content), branch };
    if (sha) body.sha = sha;
    return { changed: true, added: merged.length - current.length, body };
  }

  // Inputs: candidate company names, GET /pulls?state=open, GET /contents/data/low_odds.json?ref=main, GET /git/ref/heads/main.
  function planLowOdds(candidates, openPulls, fileResp, refResp, today) {
    const pulls = Array.isArray(openPulls.body) ? openPulls.body : (Array.isArray(openPulls) ? openPulls : []);
    if (pulls.some((p) => String((p.head && p.head.ref) || "").startsWith("low-odds-auto/"))) return { propose: false, reason: "a low-odds PR is already open" };
    if (Number(fileResp.statusCode) !== 200 || Number(refResp.statusCode) !== 200) {
      throw new Error("Could not read data/low_odds.json or main from GitHub (" + fileResp.statusCode + ", " + refResp.statusCode + ")");
    }
    const text = b64decode(fileResp.body.content);
    const data = JSON.parse(text);
    const fresh = lowOddsCandidates(candidates.map((c) => ({ type: "sponsorship_rejection", company: c, sponsor_scope: "company" })), data);
    if (!fresh.length) return { propose: false, reason: "every candidate is already listed" };
    const entries = fresh.map((n) => "    " + JSON.stringify({ name: n, aliases: [] }).replace(/","/g, '", "').replace(/":/g, '": ')).join(",\n");
    let next;
    const close = text.lastIndexOf("\n  ]");
    if (close > 0 && (data.companies || []).length) {
      next = text.slice(0, close).replace(/\s+$/, "") + ",\n" + entries + text.slice(close);
    } else {
      data.companies = [...(data.companies || []), ...fresh.map((n) => ({ name: n, aliases: [] }))];
      next = JSON.stringify(data, null, 1) + "\n";
    }
    JSON.parse(next); // never open a PR with a broken file
    const branch = "low-odds-auto/" + today;
    return {
      propose: true, companies: fresh, branch, mainSha: refResp.body.object.sha,
      put: { message: "low_odds: add " + fresh.join(", "), content: b64encode(next), sha: fileResp.body.sha, branch },
      pull: { title: "Low odds: add " + fresh.join(", "), head: branch, base: "main",
              body: "Opened by the n8n mail flow (n8n/README.md). These companies sent rejection mail that cites visa sponsorship: " +
                    "company-wide wording once, or role-specific wording twice. Mail details stay in the private Sheet.\n\n" +
                    fresh.map((n) => "- " + n).join("\n") + "\n\nCheck each name matches the queue's company name, add aliases if needed, then merge or close." },
    };
  }

  return { normalizeMail, classify, extractRole, companyHints, prepareIndex, resolveCompany, mailTokens, titleScore,
           match, appKey, mailLink, foldApplications, lowOddsCandidates, normCompany, STATUS_OF, runClassify, planApplied,
           planLowOdds, b64encode, b64decode };
})();

if (typeof module !== "undefined" && module.exports) module.exports = MT;
