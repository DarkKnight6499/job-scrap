#!/usr/bin/env python3
"""Build the importable n8n workflows from n8n/lib/mailtracker.js.

Each Code node gets the whole library followed by a short entry snippet, so the code n8n runs is the code the tests
run (n8n/tests). Run after editing the library or this file; test_n8n_mail_tracker.py fails if the JSON is stale.

  python n8n/build_workflow.py          # writes n8n/job_mail_tracker.json and n8n/job_mail_tracker_errors.json
  python n8n/build_workflow.py --check  # exit 1 if either file differs from what this would write
"""
import argparse
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIB = (HERE / "lib" / "mailtracker.js").read_text(encoding="utf-8")

SHEET_ID = "PASTE_YOUR_GOOGLE_SHEET_ID"
INDEX_URL = "https://darkknight6499.github.io/job-scrap/match_index.json"
GMAIL_QUERY = (
    "(from:myworkday.com OR from:jobs-noreply@linkedin.com OR from:greenhouse-mail.io OR from:icims.com OR from:lever.co"
    " OR from:oraclecloud.com OR from:taleo.net OR from:adp.com OR from:smartrecruiters.com OR from:ashbyhq.com"
    " OR from:modernhire.com OR from:paradox.ai OR from:hackerrankforwork.com OR from:hirevue.com OR from:codesignal.com"
    " OR subject:(application OR applying OR interview OR candidacy OR assessment)) -in:sent -in:chats"
)
GH = "https://api.github.com/repos/{{ $('Config').first().json.repo }}"


def code(entry):
    return LIB + "\n// ---- entry ----\n" + entry.strip() + "\n"


def node(name, ntype, version, pos, params, **extra):
    n = {"parameters": params, "name": name, "type": ntype, "typeVersion": version, "position": pos,
         "id": "jmt-" + name.lower().replace(" ", "-").replace(":", "").replace(".", "")}
    n.update(extra)
    return n


def sheet(name, op, tab, pos, matching=None):
    params = {"operation": op,
              "documentId": {"__rl": True, "mode": "id", "value": "={{ $('Config').first().json.sheet_id }}"},
              "sheetName": {"__rl": True, "mode": "name", "value": tab}}
    if op == "read":
        params["options"] = {}
        return node(name, "n8n-nodes-base.googleSheets", 4.7, pos, params,
                    executeOnce=True, alwaysOutputData=True)
    params["columns"] = {"mappingMode": "autoMapInputData", "value": {}, "schema": [],
                         **({"matchingColumns": matching} if matching else {})}
    params["options"] = {"handlingExtraData": "ignoreIt"}
    return node(name, "n8n-nodes-base.googleSheets", 4.7, pos, params)


def http(name, method, url, pos, body=None, execute_once=True):
    params = {"method": method, "url": url, "authentication": "predefinedCredentialType", "nodeCredentialType": "githubApi",
              "sendHeaders": True,
              "headerParameters": {"parameters": [{"name": "Accept", "value": "application/vnd.github+json"},
                                                  {"name": "X-GitHub-Api-Version", "value": "2022-11-28"}]},
              "options": {"response": {"response": {"fullResponse": True, "neverError": True}}}}
    if body:
        params.update({"sendBody": True, "specifyBody": "json", "jsonBody": body})
    extra = {"executeOnce": True} if execute_once else {}
    return node(name, "n8n-nodes-base.httpRequest", 4.2, pos, params, **extra)


def condition(left, op, right=None, kind="string"):
    c = {"id": "c-" + hashlib.md5(f"{left}|{op}|{right}".encode()).hexdigest()[:8], "leftValue": left,
         "operator": {"type": kind, "operation": op}}
    if right is not None:
        c["rightValue"] = right
    if op in ("true", "false"):
        c["operator"]["singleValue"] = True
    return c


def conds(*cs):
    return {"options": {"caseSensitive": True, "leftValue": "", "typeValidation": "loose", "version": 2},
            "conditions": list(cs), "combinator": "and"}


def main_workflow():
    routes = ["event", "application", "review", "untracked", "applied", "lowodds"]
    nodes = [
        node("Every 30 minutes", "n8n-nodes-base.scheduleTrigger", 1.2, [0, 0],
             {"rule": {"interval": [{"field": "minutes", "minutesInterval": 30}]}}),
        node("Run once by hand", "n8n-nodes-base.manualTrigger", 1, [0, 200], {}),
        node("Config", "n8n-nodes-base.set", 3.4, [220, 100], {
            "mode": "manual", "includeOtherFields": False, "options": {},
            "assignments": {"assignments": [
                {"id": "cfg-sheet", "name": "sheet_id", "value": SHEET_ID, "type": "string"},
                {"id": "cfg-repo", "name": "repo", "value": "DarkKnight6499/job-scrap", "type": "string"},
                {"id": "cfg-branch", "name": "applied_branch", "value": "applied-ids", "type": "string"},
                {"id": "cfg-index", "name": "index_url", "value": INDEX_URL, "type": "string"},
                {"id": "cfg-days", "name": "lookback_days", "value": 3, "type": "number"},
                {"id": "cfg-query", "name": "gmail_query", "value": GMAIL_QUERY, "type": "string"},
            ]}}),
        sheet("Read Events", "read", "Events", [440, 100]),
        sheet("Read Applications", "read", "Applications", [660, 100]),
        node("Fetch match index", "n8n-nodes-base.httpRequest", 4.2, [880, 100], {
            "method": "GET", "url": "={{ $('Config').first().json.index_url }}",
            "options": {"response": {"response": {"responseFormat": "json"}}, "timeout": 60000}},
            executeOnce=True, retryOnFail=True, maxTries=3, waitBetweenTries=5000),
        node("Get job mail", "n8n-nodes-base.gmail", 2.1, [1100, 100], {
            "resource": "message", "operation": "getAll", "returnAll": True, "simple": False,
            "filters": {"q": "={{ $('Config').first().json.gmail_query }} newer_than:{{ $('Config').first().json.lookback_days }}d"},
            "options": {}}, executeOnce=True, alwaysOutputData=True),
        node("Classify and match", "n8n-nodes-base.code", 2, [1320, 100], {"mode": "runOnceForAllItems", "jsCode": code("""
const rows = (name) => $(name).all().map((i) => i.json);
const out = MT.runClassify({
  mails: rows('Get job mail').filter((j) => j && j.id),
  pastEvents: rows('Read Events').filter((r) => r.msg_id),
  apps: rows('Read Applications').filter((r) => r.app_key),
  index: $('Fetch match index').first().json,
});
return out.map((json) => ({ json }));
""")}),
        node("Route", "n8n-nodes-base.switch", 3.2, [1540, 100], {
            "rules": {"values": [{"conditions": conds(condition("={{ $json._route }}", "equals", r)),
                                  "renameOutput": True, "outputKey": r} for r in routes]},
            "options": {}}),
        sheet("Add to Events", "append", "Events", [1800, -200]),
        sheet("Update Applications", "appendOrUpdate", "Applications", [1800, -40], matching=["app_key"]),
        sheet("Add to Needs review", "append", "Needs review", [1800, 120]),
        sheet("Update Untracked", "appendOrUpdate", "Untracked", [1800, 280], matching=["company"]),
        # applied ids -> applied.json on the applied-ids branch (never main)
        http("GitHub: read applied.json", "GET",
             "=" + GH + "/contents/applied.json?ref={{ $('Config').first().json.applied_branch }}", [1800, 440]),
        node("Plan applied write", "n8n-nodes-base.code", 2, [2020, 440], {"mode": "runOnceForAllItems", "jsCode": code("""
const ids = $('Route').all(4).length ? $('Route').all(4)[0].json.ids : [];
const plan = MT.planApplied($input.first().json, ids, $('Config').first().json.applied_branch, new Date().toISOString().slice(0, 10));
return [{ json: plan }];
""")}),
        node("Anything new?", "n8n-nodes-base.if", 2.2, [2240, 440], {
            "conditions": conds(condition("={{ $json.changed }}", "true", kind="boolean")), "options": {}}),
        http("GitHub: write applied.json", "PUT", "=" + GH + "/contents/applied.json", [2460, 440],
             body="={{ JSON.stringify($json.body) }}"),
        # sponsorship rejections -> a PR that adds companies to data/low_odds.json (only when none is open)
        http("GitHub: open PRs", "GET", "=" + GH + "/pulls?state=open&per_page=100", [1800, 620]),
        http("GitHub: read low_odds.json", "GET", "=" + GH + "/contents/data/low_odds.json?ref=main", [2020, 620]),
        http("GitHub: main ref", "GET", "=" + GH + "/git/ref/heads/main", [2240, 620]),
        node("Plan low-odds PR", "n8n-nodes-base.code", 2, [2460, 620], {"mode": "runOnceForAllItems", "jsCode": code("""
const plan = MT.planLowOdds(
  $('Route').all(5)[0].json.companies,
  $('GitHub: open PRs').first().json,
  $('GitHub: read low_odds.json').first().json,
  $input.first().json,
  new Date().toISOString().slice(0, 16).replace(/[-:]/g, '').replace('T', '-'),
);
return [{ json: plan }];
""")}),
        node("Propose?", "n8n-nodes-base.if", 2.2, [2680, 620], {
            "conditions": conds(condition("={{ $json.propose }}", "true", kind="boolean")), "options": {}}),
        http("GitHub: create branch", "POST", "=" + GH + "/git/refs", [2900, 620],
             body="={{ JSON.stringify({ ref: 'refs/heads/' + $json.branch, sha: $json.mainSha }) }}"),
        http("GitHub: write low_odds.json", "PUT", "=" + GH + "/contents/data/low_odds.json", [3120, 620],
             body="={{ JSON.stringify($('Plan low-odds PR').first().json.put) }}"),
        http("GitHub: open the PR", "POST", "=" + GH + "/pulls", [3340, 620],
             body="={{ JSON.stringify($('Plan low-odds PR').first().json.pull) }}"),
    ]
    link = lambda a, b, out=0: (a, out, b)
    edges = [
        link("Every 30 minutes", "Config"), link("Run once by hand", "Config"),
        link("Config", "Read Events"), link("Read Events", "Read Applications"),
        link("Read Applications", "Fetch match index"), link("Fetch match index", "Get job mail"),
        link("Get job mail", "Classify and match"), link("Classify and match", "Route"),
        link("Route", "Add to Events", 0), link("Route", "Update Applications", 1), link("Route", "Add to Needs review", 2),
        link("Route", "Update Untracked", 3), link("Route", "GitHub: read applied.json", 4), link("Route", "GitHub: open PRs", 5),
        link("GitHub: read applied.json", "Plan applied write"), link("Plan applied write", "Anything new?"),
        link("Anything new?", "GitHub: write applied.json"),
        link("GitHub: open PRs", "GitHub: read low_odds.json"), link("GitHub: read low_odds.json", "GitHub: main ref"),
        link("GitHub: main ref", "Plan low-odds PR"), link("Plan low-odds PR", "Propose?"),
        link("Propose?", "GitHub: create branch"), link("GitHub: create branch", "GitHub: write low_odds.json"),
        link("GitHub: write low_odds.json", "GitHub: open the PR"),
    ]
    connections = {}
    for src, out, dst in edges:
        outs = connections.setdefault(src, {"main": []})["main"]
        while len(outs) <= out:
            outs.append([])
        outs[out].append({"node": dst, "type": "main", "index": 0})
    return {"name": "job-scrap: job mail to tracker", "nodes": nodes, "connections": connections, "active": False,
            "settings": {"executionOrder": "v1", "saveManualExecutions": True, "timezone": "America/New_York"},
            "pinData": {}, "meta": {"templateCredsSetupCompleted": False}, "tags": []}


def error_workflow():
    nodes = [
        node("When the mail flow fails", "n8n-nodes-base.errorTrigger", 1, [0, 0], {}),
        node("Push to ntfy", "n8n-nodes-base.httpRequest", 4.2, [240, 0], {
            "method": "POST", "url": "https://ntfy.sh/PASTE_YOUR_NTFY_TOPIC",
            "sendHeaders": True, "headerParameters": {"parameters": [{"name": "Title", "value": "n8n job mail flow failed"}]},
            "sendBody": True, "contentType": "raw", "rawContentType": "text/plain",
            "body": "={{ $json.execution.error.message }} (node: {{ $json.execution.lastNodeExecuted }})", "options": {}}),
    ]
    connections = {"When the mail flow fails": {"main": [[{"node": "Push to ntfy", "type": "main", "index": 0}]]}}
    return {"name": "job-scrap: job mail flow errors", "nodes": nodes, "connections": connections, "active": False,
            "settings": {"executionOrder": "v1"}, "pinData": {}, "tags": []}


OUTPUTS = {"job_mail_tracker.json": main_workflow, "job_mail_tracker_errors.json": error_workflow}


def render(fn):
    return json.dumps(fn(), indent=2, ensure_ascii=False) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args(argv)
    stale = []
    for fname, fn in OUTPUTS.items():
        path, text = HERE / fname, render(fn)
        if args.check:
            if not path.exists() or path.read_text(encoding="utf-8") != text:
                stale.append(fname)
        else:
            path.write_text(text, encoding="utf-8")
            print(f"wrote {path}")
    if stale:
        print("stale, run python n8n/build_workflow.py: " + ", ".join(stale))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
