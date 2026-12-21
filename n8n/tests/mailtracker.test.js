// Run: node --test n8n/tests
// Fixtures copy the shape and boilerplate of real ATS mail with made-up companies, roles and people.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const MT = require("../lib/mailtracker.js");

const INDEX = {
  version: 1,
  companies: ["Acme Bank", "Borealis Capital", "Cobalt Financial Group", "Dunmore Insurance", "Low Odds Bank"],
  tenants: { acmebank: ["Acme Bank"], borealis: ["Borealis Capital"] },
  rows: [
    ["Acme Bank:/job/New-York/Treasury-Analyst_R-0004521-1", "Acme Bank", "Treasury Analyst", "acmebank", ["0004521", "00045211", "R0004521", "R00045211"], "new"],
    ["Acme Bank:/job/New-York/Market-Risk-Associate_R-0004599", "Acme Bank", "Market Risk Associate", "acmebank", ["0004599", "R0004599"], "new"],
    ["Borealis Capital:/job/Boston/ALM-Manager_JR108822", "Borealis Capital", "ALM Manager", "borealis", ["108822", "JR108822"], "new"],
    ["Cobalt Financial Group:991200", "Cobalt Financial Group", "Senior Liquidity Risk Analyst", "", ["991200"], "new"],
    ["Cobalt Financial Group:991201", "Cobalt Financial Group", "Credit Risk Analyst", "", ["991201"], "opt_only"],
  ],
};

const mail = (o) => ({ id: o.id || "m" + Math.random().toString(36).slice(2), threadId: "t1", labelIds: ["INBOX"],
  date: o.date || "2026-12-10T15:00:00.000Z", subject: o.subject, text: o.text || "",
  from: { value: [{ address: o.from, name: o.name || "" }], text: o.from } });

const idx = () => JSON.parse(JSON.stringify(INDEX));
const run = (m, index = idx()) => { const n = MT.normalizeMail(m); const c = MT.classify(n); return { c, r: c.type === "ignore" ? null : MT.match(n, c, index) }; };

test("Workday confirmation without a role resolves the company from the tenant", () => {
  const { c, r } = run(mail({ from: "acmebank@myworkday.com", name: "Acme Bank", subject: "Thank You For Applying!",
    text: "Dear Candidate,\nThank you so much for applying! Your application will be taken into careful consideration." }));
  assert.equal(c.type, "confirmation");
  assert.equal(r.company, "Acme Bank");
  assert.equal(r.queueId, "");
  assert.equal(r.inIndex, true);
});

test("requisition ID in the subject matches the queue row, ignoring the repost suffix", () => {
  const { c, r } = run(mail({ from: "acmebank@myworkday.com", subject: "Thank you for applying to R-0004521 Treasury Analyst at Acme Bank" }));
  assert.equal(c.type, "confirmation");
  assert.equal(r.queueId, "Acme Bank:/job/New-York/Treasury-Analyst_R-0004521-1");
  assert.equal(r.how, "req_id");
});

test("a zip code in a footer never matches a row", () => {
  const index = idx();
  index.rows.push(["Elsewhere:55402", "Elsewhere", "Analyst", "", ["55402"], "new"]);
  const { r } = run(mail({ from: "acmebank@myworkday.com", subject: "Thank you for applying!", text: "200 S 6th St, Minneapolis, MN 55402" }), index);
  assert.equal(r.queueId, "");
});

test("rejection naming the role matches by title within the company", () => {
  const { c, r } = run(mail({ from: "borealis@myworkday.com", subject: "Thank you for considering Borealis!",
    text: "Dear Candidate,\n\nThank you for your interest in the role of ALM Manager.\n\nWe want to let you know that we unfortunately will not be moving forward with your application for this particular role." }));
  assert.equal(c.type, "rejection");
  assert.equal(r.queueId, "Borealis Capital:/job/Boston/ALM-Manager_JR108822");
});

test("'if we decide not to move forward' in a confirmation is not a rejection", () => {
  const { c } = run(mail({ from: "acmebank@myworkday.com", subject: "Thank you for applying!",
    text: "We will review your application. If we decide not to move forward, we will let you know by email." }));
  assert.equal(c.type, "confirmation");
});

test("company-wide sponsorship wording is a sponsorship rejection with company scope", () => {
  const { c } = run(mail({ from: "workday@mail.notices.lowoddsbank.com", subject: "Your Application",
    text: "Thank you for your interest in the JR100001 Portfolio Manager position with Low Odds Bank.\n\nAfter careful consideration, we've decided to move forward with candidates whose employment requirements are more closely aligned with our current capabilities. Currently, Low Odds Bank is not able to offer employment sponsorship." }));
  assert.equal(c.type, "sponsorship_rejection");
  assert.equal(c.sponsorScope, "company");
});

test("role-specific sponsorship wording has role scope", () => {
  const { c } = run(mail({ from: "dunmore@myworkday.com", subject: "Update on your application",
    text: "After reviewing your application, we noted that you require visa sponsorship. Dunmore does not provide sponsorship for this position." }));
  assert.equal(c.type, "sponsorship_rejection");
  assert.equal(c.sponsorScope, "role");
});

test("a confirmation that only mentions a sponsorship policy stays a confirmation", () => {
  const { c } = run(mail({ from: "acmebank@myworkday.com", subject: "Thank you for applying!",
    text: "We received your application. Please note that we are not able to sponsor visas for some roles." }));
  assert.equal(c.type, "confirmation");
});

test("LinkedIn Easy Apply confirmation reads company from the subject and role from the body", () => {
  const { c, r } = run(mail({ from: "jobs-noreply@linkedin.com", subject: "Candidate, your application was sent to Cobalt Financial Group",
    text: "Your application was sent to Cobalt Financial Group\n\nSenior Liquidity Risk Analyst\nCobalt Financial Group\nNew York, NY\nView job: https://www.linkedin.com/comm/jobs/view/1/" }));
  assert.equal(c.type, "confirmation");
  assert.equal(r.queueId, "Cobalt Financial Group:991200");
});

test("LinkedIn rejection and LinkedIn job alerts", () => {
  const rej = run(mail({ from: "jobs-noreply@linkedin.com", subject: "Your application to Credit Risk Analyst at Cobalt Financial Group",
    text: "Your update from Cobalt Financial Group\n\n------" }));
  assert.equal(rej.c.type, "rejection");
  assert.equal(rej.r.queueId, "Cobalt Financial Group:991201");
  const alert = run(mail({ from: "jobalerts-noreply@linkedin.com", subject: "New jobs similar to Treasury Analyst" }));
  assert.equal(alert.c.type, "ignore");
});

test("assessment and interview invites", () => {
  assert.equal(run(mail({ from: "support@hackerrankforwork.com", subject: "Your HackerRank Borealis Capital Math Test Invitation" })).c.type, "assessment");
  assert.equal(run(mail({ from: "noreply@mail.modernhire.com", subject: "You are invited to interview with Acme Bank  Market Risk Associate R-0004599" })).c.type, "interview");
  assert.equal(run(mail({ from: "surveys@talent.acmebank.com", subject: "Acme Bank requests feedback on your recent interview" })).c.type, "ignore");
  const human = run(mail({ from: "jane.recruiter@borealiscap.com", subject: "Borealis / Video Interview / Monday" }));
  assert.equal(human.c.type, "interview");
});

test("a person writing about a role with no rule match goes to review", () => {
  assert.equal(run(mail({ from: "pat.smith@cobaltfg.com", subject: "Quick question about your application" })).c.type, "other");
  assert.equal(run(mail({ from: "newsletter@somewhere.com", subject: "Weekly market wrap" })).c.type, "ignore");
});

test("sent mail is ignored", () => {
  const m = mail({ from: "someone@example.com", subject: "Interview availability" });
  m.labelIds = ["SENT"];
  assert.equal(run(m).c.type, "ignore");
});

test("foldApplications moves status forward only, closes on rejection, reopens on a later interview", () => {
  const ev = (type, date, extra = {}) => ({ type, date, company: "Acme Bank", role: "Treasury Analyst", queue_id: "Q1", req_id: "", match: "req_id", mail_link: "", ...extra });
  let f = MT.foldApplications([], [ev("confirmation", "2026-12-01T00:00:00Z"), ev("assessment", "2026-12-03T00:00:00Z")]);
  assert.equal(f.rows[0].status, "assessment");
  assert.equal(f.rows[0].applied_on, "2026-12-01");
  f = MT.foldApplications(f.all, [ev("confirmation", "2026-12-04T00:00:00Z")]);
  assert.equal(f.rows[0].status, "assessment");
  f = MT.foldApplications(f.all, [ev("rejection", "2026-12-05T00:00:00Z")]);
  assert.equal(f.rows[0].status, "rejected");
  f = MT.foldApplications(f.all, [ev("interview", "2026-12-06T00:00:00Z")]);
  assert.equal(f.rows[0].status, "interview");
  assert.match(f.rows[0].note, /reopened/);
});

test("a rejection with no role attaches to the one open application at that company, else goes to review", () => {
  const apps = [{ app_key: "acme bank|treasury analyst", company: "Acme Bank", role: "Treasury Analyst", status: "applied" }];
  let f = MT.foldApplications(apps, [{ type: "rejection", date: "2026-12-09T00:00:00Z", company: "Acme Bank", role: "", queue_id: "" }]);
  assert.equal(f.rows[0].status, "rejected");
  const two = [...apps, { app_key: "acme bank|market risk associate", company: "Acme Bank", role: "Market Risk Associate", status: "applied" }];
  f = MT.foldApplications(two, [{ type: "rejection", date: "2026-12-09T00:00:00Z", company: "Acme Bank", role: "", queue_id: "" }]);
  assert.equal(f.rows.length, 0);
  assert.equal(f.review.length, 1);
  f = MT.foldApplications([], [{ type: "rejection", msg_id: "m9", date: "2026-12-09T00:00:00Z", company: "Acme Bank", role: "", queue_id: "" }]);
  assert.equal(f.rows.length, 1, "a rejection for an application made before the Sheet existed still gets a row");
  assert.equal(f.rows[0].status, "rejected");
});

test("lowOddsCandidates: company wording once, role wording twice, listed names skipped", () => {
  const ev = (company, scope) => ({ type: "sponsorship_rejection", company, sponsor_scope: scope });
  const listed = { companies: [{ name: "Listed Bank", aliases: ["Listed Bancorp"] }] };
  assert.deepEqual(MT.lowOddsCandidates([ev("Alpha Bank", "company"), ev("Beta Bank", "role"), ev("Gamma Bank", "role"), ev("Gamma Bank", "role"), ev("Listed Bancorp", "company")], listed),
    ["Alpha Bank", "Gamma Bank"]);
});

test("runClassify skips mail already in Events and routes every output", () => {
  const mails = [
    mail({ id: "a", from: "acmebank@myworkday.com", subject: "Thank you for applying to R-0004521 Treasury Analyst at Acme Bank" }),
    mail({ id: "b", from: "jobs-noreply@linkedin.com", subject: "Candidate, your application was sent to Nowhere Partners", text: "Your application was sent to Nowhere Partners\n\nRisk Analyst\nNowhere Partners" }),
    mail({ id: "c", from: "acmebank@myworkday.com", subject: "Thank you for applying!" }),
  ];
  const out = MT.runClassify({ mails, pastEvents: [{ msg_id: "c" }], apps: [], index: idx() });
  const by = (r) => out.filter((o) => o._route === r);
  assert.equal(by("event").length, 2);
  assert.equal(by("application").length, 2);
  assert.deepEqual(by("applied")[0].ids, ["Acme Bank:/job/New-York/Treasury-Analyst_R-0004521-1"]);
  assert.equal(by("untracked")[0].company, "Nowhere Partners");
});

test("planApplied adds ids, never removes them, and explains a missing branch", () => {
  const file = { ids: ["Q0"], updated: "2026-12-01" };
  const resp = { statusCode: 200, body: { sha: "abc", content: MT.b64encode(JSON.stringify(file)) } };
  const p = MT.planApplied(resp, ["Q1"], "applied-ids", "2026-12-21");
  assert.equal(p.changed, true);
  assert.equal(p.body.sha, "abc");
  assert.deepEqual(JSON.parse(MT.b64decode(p.body.content)).ids, ["Q0", "Q1"]);
  assert.equal(MT.planApplied(resp, ["Q0"], "applied-ids", "2026-12-21").changed, false);
  assert.equal(MT.planApplied({ statusCode: 404, body: { message: "Not Found" } }, ["Q1"], "applied-ids", "x").changed, true);
  assert.throws(() => MT.planApplied({ statusCode: 404, body: { message: "No commit found for the ref applied-ids" } }, ["Q1"], "applied-ids", "x"), /Create it once/);
});

test("planLowOdds keeps the file's one-entry-per-line layout and skips when a PR is open", () => {
  const text = fs.readFileSync(path.join(__dirname, "..", "..", "data", "low_odds.json"), "utf8");
  const fileResp = { statusCode: 200, body: { sha: "s1", content: MT.b64encode(text) } };
  const ref = { statusCode: 200, body: { object: { sha: "m1" } } };
  const p = MT.planLowOdds(["Zeta Test Bank"], { body: [] }, fileResp, ref, "20261221-1800");
  assert.equal(p.propose, true);
  const next = MT.b64decode(p.put.content);
  assert.ok(next.startsWith(text.slice(0, text.lastIndexOf("\n  ]")).replace(/\s+$/, "")));
  assert.match(next, /\n    \{"name": "Zeta Test Bank", "aliases": \[\]\}\n  \]/);
  assert.equal(JSON.parse(next).companies.at(-1).name, "Zeta Test Bank");
  assert.equal(p.pull.base, "main");
  const open = MT.planLowOdds(["Zeta Test Bank"], { body: [{ head: { ref: "low-odds-auto/20261220-0900" } }] }, fileResp, ref, "x");
  assert.equal(open.propose, false);
  const first = JSON.parse(text).companies[0].name;
  assert.equal(MT.planLowOdds([first], { body: [] }, fileResp, ref, "x").propose, false);
});

test("the built workflow's Code nodes run the shipped library", () => {
  const wf = JSON.parse(fs.readFileSync(path.join(__dirname, "..", "job_mail_tracker.json"), "utf8"));
  const codeNode = wf.nodes.find((n) => n.name === "Classify and match");
  const items = {
    "Get job mail": [mail({ id: "z1", from: "acmebank@myworkday.com", subject: "Thank you for applying to R-0004521 Treasury Analyst at Acme Bank" })],
    "Read Events": [{}],
    "Read Applications": [{}],
    "Fetch match index": [idx()],
  };
  const $ = (name) => ({ all: () => items[name].map((json) => ({ json })), first: () => ({ json: items[name][0] }) });
  const fn = new Function("$", "$input", codeNode.parameters.jsCode);
  const out = fn($, null);
  assert.ok(out.some((o) => o.json._route === "applied"));
  // every node name an expression or Code node refers to exists
  const names = new Set(wf.nodes.map((n) => n.name));
  for (const ref of JSON.stringify(wf).matchAll(/\$\('([^']+)'\)/g)) assert.ok(names.has(ref[1]), "missing node " + ref[1]);
  for (const [src, c] of Object.entries(wf.connections)) {
    assert.ok(names.has(src));
    for (const outs of c.main) for (const e of outs) assert.ok(names.has(e.node), "dangling edge to " + e.node);
  }
});
