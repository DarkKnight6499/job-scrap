"""Author: Yazad Madan. Add one job board found by hand to data/config.json after a live check (2026-11-23).

For companies discover_boards.py cannot detect (bot-checked career page, ATS link read from a job post): the board is fetched through
the same fetcher the scout uses, must return jobs, and only then is it appended (config keeps indent=1, UTF-8) and written to the tried-log.

Run: py -3 -X utf8 add_board.py "Company Name" --ats adp_rm --set domain=constellationinsurancecareers [--set key=value | --set 'hosts=["a.icims.com"]' ...] [--alias "Other Name"] [--note "how it was found"] [--dry-run]
Needs the fields the ats' adapter reads (see config_entry in discover_boards.py and the adapter docstring in job_scout.py). Read the printed titles: they must belong to the company.
After a real add run validate_config.py (done here) and commit config.json plus board_discovery_log.json together.
"""
import argparse
import datetime
import json
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

from discover_boards import UA, words

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "data" / "config.json"
LOG_FILE = HERE / "data" / "board_discovery_log.json"
SHOW_TITLES = 10
MAX_EXTRA_WORDS = 1  # a board name with more unexplained words than this is another employer
OWNER_URLS = {"greenhouse": "https://boards-api.greenhouse.io/v1/boards/{slug}",
              "smartrecruiters": "https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=1"}


def norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def board_owner(entry):
    """The employer name the board reports about itself, or "" when the ats exposes none."""
    url = OWNER_URLS.get(entry["ats"])
    if not url:
        return ""
    try:
        with urllib.request.urlopen(urllib.request.Request(url.format(slug=entry["slug"]), headers=UA), timeout=20) as r:
            data = json.loads(r.read())
        if entry["ats"] == "greenhouse":
            return data.get("name", "")
        return data["content"][0]["company"]["name"]
    except (OSError, ValueError, KeyError, IndexError):
        return ""


def owner_matches(names, owner):
    theirs = set(words(owner))
    for name in names:
        ours = set(words(name))
        if norm("".join(words(name))) == norm("".join(words(owner))) or (ours & theirs and len(theirs - ours) <= MAX_EXTRA_WORDS):
            return True
    return False


def write_json(path, data, previous_raw):
    """indent=1, UTF-8, ensure_ascii off; keeps the file's CRLF or LF and its trailing newline (config.json is CRLF, see Job_Scrap_Notes.md)."""
    text = json.dumps(data, indent=1, ensure_ascii=False) + ("\n" if previous_raw.endswith("\n") else "")
    if "\r\n" in previous_raw:
        text = text.replace("\n", "\r\n")
    open(path, "w", encoding="utf-8", newline="").write(text)


def add_board(config_path, log_path, name, ats, fields, fetch, today, aliases=(), note="", dry_run=False, is_us=None, owner=None):
    """Verify, then append. Returns (ok, message, jobs). `fetch` is job_scout.FETCH[ats]-shaped: entry -> (jobs, complete)."""
    raw = open(config_path, encoding="utf-8", newline="").read()  # newline="" keeps CRLF visible so the file keeps its line endings
    cfg = json.loads(raw)
    companies = cfg["companies"]
    if any(norm(c["name"]) == norm(name) for c in companies):
        return False, f"{name} is already in config.json", []
    entry = {"name": name, "ats": ats, **fields}
    clash = [c["name"] for c in companies if c.get("ats") == ats and all(c.get(k) == v for k, v in fields.items())]
    if clash:
        return False, f"same board already used by {clash[0]}", []
    try:
        jobs, _complete = fetch(entry)
    except Exception as exc:  # noqa: BLE001
        return False, f"fetch failed: {exc}", []
    if not jobs:
        return False, "the board returned no jobs; not added", []
    if is_us and not any(is_us(j) for j in jobs):
        return False, "no US jobs on this board, so it may be a same-named foreign employer (--allow-non-us to override)", jobs
    reported = owner(entry) if owner else ""
    if reported and not owner_matches((name, *aliases), reported):
        return False, f"board says it belongs to {reported!r} (pass --alias with that name if it is the same employer)", jobs
    if dry_run:
        return True, f"dry run: {len(jobs)} jobs, nothing written", jobs
    companies.append(entry)
    write_json(config_path, cfg, raw)
    log_raw = open(log_path, encoding="utf-8", newline="").read() if Path(log_path).exists() else ""
    log = json.loads(log_raw) if log_raw else {}
    found = f"{ats} {next(iter(fields.values()), '')}".strip()
    for label in (name, *aliases):
        log[norm(label)] = {"name": label, "date": today, "found": found, "note": note or f"added by hand, {len(jobs)} jobs verified {today}"}
    write_json(log_path, log, log_raw)
    return True, f"added {name} ({len(jobs)} jobs)", jobs


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("name")
    ap.add_argument("--ats", required=True)
    ap.add_argument("--set", action="append", default=[], metavar="key=value", help="adapter field, repeatable")
    ap.add_argument("--alias", action="append", default=[], help="other company name to record in the tried-log")
    ap.add_argument("--note", default="")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-non-us", action="store_true", help="add a board with no US job today")
    a = ap.parse_args()
    fields = {k: (json.loads(v) if v.startswith("[") else v) for k, v in (kv.split("=", 1) for kv in a.set)}  # a [..] value is a JSON list (icims hosts)
    sys.path.insert(0, str(HERE))
    import job_scout  # noqa: E402
    if a.ats not in job_scout.FETCH:
        sys.exit(f"unknown ats {a.ats!r}; known: {', '.join(sorted(job_scout.FETCH))}")
    filters = json.loads(CONFIG.read_text(encoding="utf-8"))["filters"]
    is_us = None if a.allow_non_us else lambda j: job_scout._location_ok(job_scout.effective_location(j), filters)
    ok, msg, jobs = add_board(CONFIG, LOG_FILE, a.name, a.ats, fields, job_scout.FETCH[a.ats], datetime.date.today().isoformat(), a.alias, a.note, a.dry_run,
                              is_us, board_owner)
    print(msg)
    for j in jobs[:SHOW_TITLES]:
        print("  ", j.get("title"), "|", j.get("location"))
    if not ok:
        sys.exit(1)
    if not a.dry_run:
        done = subprocess.run([sys.executable, "-X", "utf8", str(HERE / "validate_config.py")], capture_output=True, text=True, encoding="utf-8")
        print((done.stdout or done.stderr).strip())
        sys.exit(done.returncode)


if __name__ == "__main__":
    main()
