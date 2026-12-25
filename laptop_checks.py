#!/usr/bin/env python3
"""Runs every check that only works from the laptop's home connection, in one go, and writes one report to send back.

GitHub's runners are refused by Workday, iCIMS, Jibe and several career sites, so these checks are run here:

  1. loop       the laptop loop: is it running, when did it last publish, and did it read iCIMS, Jibe and Rippling
                boards (PR 136)? Also reads up to 3 boards of each of those three types live, right now,
                and the RECHECK boards (Aon), showing what a failing Jibe list URL answers.
  2. domains    probe_career_domains.py for the employers whose career sites may stand in for Workday (PR 33).
  3. req_text   probe_career_domains.py for the employers whose career pages carry the Workday requisition id only in
                page text; confirms which page field holds it (docs/career_req_mapping.md, "Rule for the laptop probe").
  4. dates      probe_posted_fields.py: real posting-date fields on boards whose rows still show estimated dates.
  5. boards     probe_boards.py for the non-Workday boards that failed or came back incomplete on the runner, to tell
                a board refused by the runner from one that is broken.
  6. campus     campus_probe_local.py (PR 159), when it is on this checkout: campus and early-careers Workday boards.

Each step's full output goes to laptop_report/<step>.log, and laptop_report/REPORT.md sums them up. A step that
finished is skipped when the command is run again on the same day, so a stopped run picks up where it left off
(--fresh starts over). Without --fix nothing here edits data/config.json or the queue, and --fix edits it only on its own branch.

  py -3 -X utf8 laptop_checks.py              run every step, write laptop_report/REPORT.md
  py -3 -X utf8 laptop_checks.py --push       also push laptop_report/ to a new branch laptop-report-<date>, so it can
                                              be read on GitHub instead of sent by hand
  py -3 -X utf8 laptop_checks.py --apply      let the campus step add its hits on its own branch (its --apply)
  py -3 -X utf8 laptop_checks.py --fix        after the checks, apply what they found on branch laptop-fixes-<date>:
                                              campus boards with passing titles and proven career-site mirrors go into
                                              data/config.json, validate_config.py and the tests run, and the change is
                                              committed only if both pass. With --push the branch is pushed too.
  py -3 -X utf8 laptop_checks.py --only loop domains
  py -3 -X utf8 laptop_checks.py --fresh      ignore steps already done today
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent
OUT = REPO / "laptop_report"
STATE = OUT / "state.json"
REPORT = OUT / "REPORT.md"
PY = [sys.executable, "-X", "utf8"]

# Career sites that may stand in for Workday boards (PR 33); probe_career_domains.START has their start pages.
DOMAIN_EMPLOYERS = ["KeyBank", "Raymond James", "Deutsche Bank", "Accenture", "Fifth Third Bank", "M&T Bank",
                    "Wilmington Trust", "Morgan Stanley"]
# Career sites that carry the requisition id only in page text (docs/career_req_mapping.md, Finding 3).
REQ_TEXT_EMPLOYERS = ["Fidelity Investments", "Home Depot", "PwC", "Humana", "Applied Materials", "Chewy", "DaVita",
                      "Colliers", "Protiviti", "Wells Fargo", "Cushman & Wakefield"]
EXTRA_ATS = ("icims", "jibe", "rippling")
LIVE_SAMPLE = 3          # boards of each extra type read live in the loop step
# Boards the runner reads with an unexplained error; the loop step reads each live and shows what its list URL answers.
# Aon: its Jibe /api/jobs answered with something that is not JSON from 2026-12-19 ("Expecting value").
RECHECK = ("Aon",)
BOARDS_CHUNK = 40        # names per probe_boards.py call (Windows caps a command line at 8,191 characters)
TAIL_LINES = 25          # lines of each step's output quoted in REPORT.md
STEP_TIMEOUT = {"loop": 600, "domains": 1800, "req_text": 2400, "dates": 1800, "boards": 3600, "campus": 7200}


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def config():
    return read_json(REPO / "data" / "config.json", {}).get("companies", [])


def run(argv, log, timeout):
    """Runs one command from the repo, appending its output to log. Returns (exit code or "timeout", seconds)."""
    start = time.time()
    with open(log, "a", encoding="utf-8") as f:
        f.write(f"$ {' '.join(argv[2:] if argv[:1] == [sys.executable] else argv)}\n")
        f.flush()
        try:
            code = subprocess.run(argv, cwd=REPO, stdout=f, stderr=subprocess.STDOUT, timeout=timeout,
                                  env=dict(os.environ, PYTHONIOENCODING="utf-8")).returncode
        except subprocess.TimeoutExpired:
            code = "timeout"
        f.write(f"[exit {code}]\n")
    return code, time.time() - start


# ---- the loop step runs in this process: it only reads files and a few boards ----

def loop_folder():
    """The loop runs from its own checkout (_local/workday-loop); take whichever folder has the newest log."""
    found = [d for d in (REPO, REPO / "_local" / "workday-loop") if (d / "workday_local.log").exists()]
    return max(found, key=lambda d: (d / "workday_local.log").stat().st_mtime, default=REPO)


def lock_held(path):
    """True when another process holds the loop's lock; the file itself stays after the loop stops."""
    if not Path(path).exists():
        return False
    with open(path, "a+") as f:
        try:
            f.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        except OSError:
            return True
    return False


def loop_summary(log_path=None, lock_path=None, now=None):
    """What the laptop loop's log says about its last publish and the extra board types. Plain data, no requests."""
    folder = loop_folder()
    log_path = Path(log_path or folder / "workday_local.log")
    lock_path = Path(lock_path or folder / "workday_local.lock")
    extra = {c["name"]: c["ats"] for c in config() if c.get("ats") in EXTRA_ATS}
    out = dict(running=lock_held(lock_path), last_publish=None, last_line=None,
               extra={a: dict(ok=0, fail=0, boards=0) for a in EXTRA_ATS}, extra_fail_samples=[])
    for a in extra.values():
        out["extra"][a]["boards"] += 1
    try:
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-20000:]
    except OSError:
        out["log"] = "missing"
        return out
    seen = {}
    for line in lines:
        if " published " in line:
            out["last_publish"] = line[:19]
        for word in ("OK ", "FAIL "):
            i = line.find(word)
            if i < 0:
                continue
            name = line[i + len(word):].split(":", 1)[0]
            if name in extra:
                seen[name] = (word.strip(), line[i:][:160])
    for name, (res, line) in seen.items():  # each board's latest result
        out["extra"][extra[name]]["ok" if res == "OK" else "fail"] += 1
        if res == "FAIL" and len(out["extra_fail_samples"]) < 10:
            out["extra_fail_samples"].append(line)
    out["last_line"] = lines[-1][:200] if lines else None
    return out


def live_sample(fetch=None, per_ats=LIVE_SAMPLE):
    """Reads a few iCIMS, Jibe and Rippling boards right now and returns one line per board."""
    sys.path.insert(0, str(REPO))
    if fetch is None:
        import job_scout as js
        js._load_title_terms(read_json(REPO / "data" / "config.json", {}))
        fetch = js.fetch_company
    rows = []
    for ats in EXTRA_ATS:
        for c in [c for c in config() if c.get("ats") == ats][:per_ats]:
            start = time.time()
            try:
                _, jobs, complete, err = fetch(c)
            except Exception as e:  # a crash in one board is a result, not a reason to stop
                jobs, complete, err = None, False, e
            n = None if jobs is None else len(jobs)
            ok = jobs is not None and not err
            rows.append(f"{'OK  ' if ok else 'FAIL'} {ats:8} {c['name']}: jobs={n} complete={complete}"
                        f"{'' if ok else ' err=' + str(err)[:120]} ({time.time() - start:.0f}s)")
    return rows


def raw_answer(url, opener=None, timeout=30):
    """Status, final URL, content type and the first 300 characters of a GET, for a board whose answer will not parse."""
    import urllib.error
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "job-scout/1.0", "Accept": "application/json"})
    try:
        with (opener.open if opener else urllib.request.urlopen)(req, timeout=timeout) as r:
            body = r.read(300).decode("utf-8", "replace")
            return f"HTTP {r.status} {r.geturl()} [{r.headers.get('Content-Type', '?')}] {body!r}"
    except urllib.error.HTTPError as e:
        return f"HTTP {e.code} {url} [{e.headers.get('Content-Type', '?') if e.headers else '?'}]"
    except Exception as e:
        return f"{type(e).__name__}: {e}"[:300]


def recheck(fetch=None, answer=raw_answer):
    """Reads each RECHECK board live; for a Jibe board that fails, also shows what its list URL answers."""
    sys.path.insert(0, str(REPO))
    if fetch is None:
        import job_scout as js
        js._load_title_terms(read_json(REPO / "data" / "config.json", {}))
        fetch = js.fetch_company
    rows = []
    by_name = {c["name"]: c for c in config()}
    for name in RECHECK:
        c = by_name.get(name)
        if not c:
            rows.append(f"SKIP {name}: not in config")
            continue
        try:
            _, jobs, complete, err = fetch(c)
        except Exception as e:
            jobs, complete, err = None, False, e
        ok = jobs is not None and not err
        rows.append(f"{'OK  ' if ok else 'FAIL'} {c.get('ats', '?'):8} {name}: jobs={None if jobs is None else len(jobs)}"
                    f" complete={complete}{'' if ok else ' err=' + str(err)[:120]}")
        if not ok and c.get("ats") == "jibe" and c.get("host"):
            url = "https://" + c["host"] + "/api/jobs?page=1&limit=1"
            rows.append(f"     list URL answers: {answer(url)}")
    return rows


def step_loop(log):
    s = loop_summary()
    lines = [f"loop running (lock held): {s['running']}",
             f"last publish in the log: {s['last_publish'] or 'none found'}",
             f"last log line: {s['last_line']}"]
    if s.get("log") == "missing":
        lines.append("workday_local.log not found in this folder")
    for a, v in s["extra"].items():
        lines.append(f"{a}: {v['boards']} boards in config; latest loop result {v['ok']} OK, {v['fail']} FAIL")
    lines += ["loop FAIL samples:"] + [f"  {x}" for x in s["extra_fail_samples"]]
    lines += ["live read now:"] + [f"  {x}" for x in live_sample()]
    lines += ["boards to recheck:"] + [f"  {x}" for x in recheck()]
    with open(log, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    write_json(OUT / "loop.json", s)
    return 0


# ---- steps that run an existing script ----

def boards_to_probe(cfg=None, health=None):
    """Non-Workday boards the runner reported failed or incomplete (Workday ones are the laptop loop's job)."""
    cfg = config() if cfg is None else cfg
    health = read_json(REPO / "health.json", {}) if health is None else health
    ats = {c["name"]: c.get("ats") for c in cfg}
    comp = health.get("companies") or {}
    names = [n for k in ("failed", "incomplete") for n in comp.get(k, [])]
    return sorted({n for n in names if n in ats and ats[n] != "workday"})


def steps(args):
    domain_names = ",".join(DOMAIN_EMPLOYERS)
    req_names = ",".join(REQ_TEXT_EMPLOYERS)
    out = [
        ("loop", "Laptop loop and iCIMS, Jibe, Rippling reads", None),
        ("domains", "Career sites that may stand in for Workday",
         [[*PY, "probe_career_domains.py", "--only", domain_names, "--include-mirrored",
           "--out", str(OUT / "career_domain_probe.json"), "--proposals", str(OUT / "career_mirror_proposals.json")]]),
        ("req_text", "Requisition ids in career page text",
         [[*PY, "probe_career_domains.py", "--only", req_names, "--include-mirrored",
           "--out", str(OUT / "career_req_probe.json"), "--proposals", str(OUT / "career_req_proposals.json")]]),
        ("dates", "Real posting-date fields", [[*PY, "probe_posted_fields.py"]]),
        ("boards", "Non-Workday boards the runner could not read", None),
        ("campus", "Campus and early-careers Workday boards", None),
    ]
    names = boards_to_probe()
    out[4] = (out[4][0], out[4][1], [[*PY, "probe_boards.py", *names[i:i + BOARDS_CHUNK]]
                                     for i in range(0, len(names), BOARDS_CHUNK)] or None)
    if (REPO / "campus_probe_local.py").exists():
        own_branch = args.apply and not getattr(args, "fix", False)  # --fix applies the hits on its one branch
        out[5] = (out[5][0], out[5][1], [[*PY, "campus_probe_local.py", "--max", str(args.campus_max)]
                                         + (["--apply"] if own_branch else [])])
    return out


def summarize(step):
    """A few plain lines on a step's result files, for REPORT.md."""
    if step == "loop":
        s = read_json(OUT / "loop.json", {})
        return [f"{a}: {v['ok']} OK, {v['fail']} FAIL of {v['boards']} boards" for a, v in (s.get("extra") or {}).items()]
    if step in ("domains", "req_text"):
        rows = read_json(OUT / ("career_domain_probe.json" if step == "domains" else "career_req_probe.json"), None)
        if rows is None:
            return []
        rows = rows if isinstance(rows, list) else list(rows.values()) if isinstance(rows, dict) else []
        out = []
        for r in rows:
            if isinstance(r, dict):
                out.append(f"{r.get('name') or r.get('company')}: {r.get('status')} via {r.get('method')}"
                           + (f", mirror {json.dumps(r['mirror'])}" if r.get("mirror") else ""))
        return out
    if step == "campus":
        md = OUT.parent / "campus_probe_report.md"
        return md.read_text(encoding="utf-8").splitlines()[:40] if md.exists() else []
    return []


def tail(path, n=TAIL_LINES):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace").splitlines()[-n:]
    except OSError:
        return []


def write_report(state, plan):
    lines = [f"# Laptop checks, {state.get('day')}", "",
             f"Finished {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}. Full output of each step is in "
             "laptop_report/<step>.log.", ""]
    for key, title, _ in plan:
        st = state["steps"].get(key) or {}
        status = st.get("status", "not run")
        took = f", {st['seconds'] / 60:.0f} min" if st.get("seconds") else ""
        lines += [f"## {title} ({key}): {status}{took}", ""]
        summary = summarize(key)
        if summary:
            lines += [f"- {x}" for x in summary] + [""]
        t = tail(OUT / f"{key}.log")
        if t:
            lines += ["```", *t, "```", ""]
    REPORT.write_text("\n".join(lines), encoding="utf-8")


HOME_PATH_RE = re.compile(r"(?i)\b[a-z]:[\\/]+Users[\\/]+[^\\/\"'\r\n]+")


def scrub(text):
    """The repo is public: replace home folder paths (and with them the Windows username) by ~."""
    return HOME_PATH_RE.sub("~", text)


def copy_scrubbed(src, dest):
    dest.write_text(scrub(src.read_text(encoding="utf-8", errors="replace")), encoding="utf-8")


def push_report(day):
    """Commits laptop_report/ (and the campus report) to branch laptop-report-<day> through a temporary worktree, so
    the checkout the laptop loop runs from is never switched or touched."""
    import shutil
    import tempfile
    branch = f"laptop-report-{day}"
    git = lambda *a, cwd=REPO: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True)
    git("fetch", "origin", "main")
    tmp = Path(tempfile.mkdtemp(prefix="laptop-report-"))
    wt = tmp / "wt"
    git("worktree", "add", "-B", branch, str(wt), "origin/main")
    try:
        dest = wt / "laptop_report"
        dest.mkdir(exist_ok=True)
        for p in OUT.iterdir():
            if p.is_file() and p.name not in ("state.json", ".gitignore"):
                copy_scrubbed(p, dest / p.name)
        for name in ("campus_probe_report.md", "campus_probe_report.json"):
            if (REPO / name).exists():
                copy_scrubbed(REPO / name, dest / name)
        git("add", "-f", "laptop_report", cwd=wt)
        git("commit", "-m", f"Laptop checks report {day}", cwd=wt)
        git("push", "-f", "origin", branch, cwd=wt)
    finally:
        git("worktree", "remove", "--force", str(wt))
        shutil.rmtree(tmp, ignore_errors=True)
    return branch


# ---- --fix: apply what the checks found, on one branch ----

FIX_FILES = ("data/config.json", "data/board_discovery_log.json")
TEST_CMD = [sys.executable, "-X", "utf8", "-m", "pytest", "-q", "-p", "no:cacheprovider"]


def mirror_proposals(out=None):
    """Proven career-site mirrors from both probe_career_domains.py runs (domains and req_text), {name: mirror}."""
    out = out or OUT
    found = {}
    for f in ("career_mirror_proposals.json", "career_req_proposals.json"):
        found.update(read_json(Path(out) / f, {}) or {})
    return found


def apply_mirrors(proposals, config_path):
    """Adds each proposed mirror to a Workday company that has none. A company that already has another mirror is left
    for a person to compare. Returns the messages."""
    by_name = {c["name"]: c for c in read_json(config_path, {}).get("companies", [])}
    todo, msgs = {}, []
    for name, mirror in sorted(proposals.items()):
        c = by_name.get(name)
        if not c or c.get("ats") != "workday":
            msgs.append(f"skipped mirror {name}: not a Workday company in config.json")
        elif c.get("mirror") == mirror:
            msgs.append(f"mirror {name}: already in config.json")
        elif c.get("mirror"):
            msgs.append(f"skipped mirror {name}: config.json has another mirror {json.dumps(c['mirror'])}; "
                        f"proposed {json.dumps(mirror)}, compare by hand")
        else:
            todo[name] = mirror
    if todo:
        import find_career_mirrors as fcm
        fcm.add_to_config(todo, config_path)
        now = {c["name"]: c for c in read_json(config_path, {}).get("companies", [])}
        for name, mirror in todo.items():
            ok = (now.get(name) or {}).get("mirror") == mirror
            msgs.append(f"added mirror {name}: {json.dumps(mirror)}" if ok
                        else f"skipped mirror {name}: could not place it in config.json, add by hand {json.dumps(mirror)}")
    return msgs


def apply_campus(config_path, log_path, day, report=None, apply_hits=None):
    """Campus sites from campus_probe_report.json, added through campus_probe_local.apply_hits (add_board re-reads
    each site and refuses an empty one or a duplicate)."""
    hits = (read_json(report or REPO / "campus_probe_report.json", {}) or {}).get("hits") or []
    if not hits:
        return []
    if apply_hits is None:
        sys.path.insert(0, str(REPO))
        import campus_probe_local as cp
        import job_scout as js
        js._load_title_terms(read_json(config_path, {}))
        apply_hits = cp.apply_hits
    return apply_hits(hits, config_path, log_path, day)


def apply_results(day, push=False, test_cmd=None, campus=apply_campus, mirrors=None):
    """Builds branch laptop-fixes-<day> from origin/main in a temporary worktree (the checkout the loop runs from is
    never switched), applies the mirrors and campus boards, runs validate_config.py and the tests there, and commits
    only when both pass. Returns (branch or None, messages)."""
    import shutil
    import tempfile
    branch = f"laptop-fixes-{day}"
    git = lambda *a, cwd=REPO: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True)
    git("fetch", "origin", "main")
    existed = subprocess.run(["git", "rev-parse", "--verify", "--quiet", branch], cwd=REPO,
                             capture_output=True).returncode == 0
    if existed:  # an earlier run today left its commit: keep it under another name rather than reset it
        git("branch", "-m", branch, f"{branch}-earlier-{int(time.time())}")
    tmp = Path(tempfile.mkdtemp(prefix="laptop-fixes-"))
    wt = tmp / "wt"
    git("worktree", "add", "-b", branch, str(wt), "origin/main")
    msgs, done = [], None
    try:
        cfg = wt / "data" / "config.json"
        msgs += apply_mirrors(mirror_proposals() if mirrors is None else mirrors, cfg)
        msgs += campus(cfg, wt / "data" / "board_discovery_log.json", day)
        changed = subprocess.run(["git", "status", "--porcelain", "--", *FIX_FILES], cwd=wt, capture_output=True,
                                 text=True).stdout.strip()
        if not changed:
            msgs.append("nothing to apply: no new board or mirror")
            return None, msgs
        for label, cmd in (("validate_config.py", [*PY, "validate_config.py"]), ("tests", test_cmd or TEST_CMD)):
            r = subprocess.run(cmd, cwd=wt, capture_output=True, text=True, timeout=1800,
                               env=dict(os.environ, PYTHONIOENCODING="utf-8"))
            last = (r.stdout + r.stderr).strip().splitlines()[-3:]
            msgs.append(f"{label}: {'passed' if r.returncode == 0 else 'FAILED'} ({' | '.join(last)[:300]})")
            if r.returncode != 0:
                msgs.append("not committed: fix the failure above, or send laptop_report/ back")
                return None, msgs
        git("add", *[f for f in FIX_FILES if (wt / f).exists()], cwd=wt)
        git("commit", "-m", f"Laptop checks: boards and career-site mirrors found {day}", cwd=wt)
        done = branch
        if push:
            git("push", "-u", "origin", branch, cwd=wt)
            msgs.append(f"pushed {branch}: open a pull request from it")
        else:
            msgs.append(f"committed on local branch {branch}; push it with: git push -u origin {branch}")
        return done, msgs
    finally:
        git("worktree", "remove", "--force", str(wt))
        shutil.rmtree(tmp, ignore_errors=True)
        if done is None:
            subprocess.run(["git", "branch", "-D", branch], cwd=REPO, capture_output=True)
        OUT.mkdir(exist_ok=True)
        (OUT / "fixes.log").write_text("\n".join(msgs) + "\n", encoding="utf-8")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Every laptop-only check in one run, with one report.")
    ap.add_argument("--only", nargs="+", help="step keys to run: loop domains req_text dates boards campus")
    ap.add_argument("--fresh", action="store_true", help="run steps that already finished today again")
    ap.add_argument("--apply", action="store_true", help="campus step: add its hits on its own branch")
    ap.add_argument("--campus-max", type=int, default=40, help="employers the campus step tries this run (default 40)")
    ap.add_argument("--push", action="store_true", help="push laptop_report/ to branch laptop-report-<date>")
    ap.add_argument("--fix", action="store_true",
                    help="apply new campus boards and career-site mirrors on branch laptop-fixes-<date>, test, commit")
    args = ap.parse_args(argv)

    OUT.mkdir(exist_ok=True)
    (OUT / ".gitignore").write_text("*\n", encoding="utf-8")  # the report stays out of commits unless --push
    day = date.today().isoformat()
    state = read_json(STATE, {})
    if args.fresh or state.get("day") != day:
        state = dict(day=day, steps={})
    plan = steps(args)
    for key, title, cmds in plan:
        if args.only and key not in args.only:
            continue
        if state["steps"].get(key, {}).get("status") == "done":
            print(f"{key}: done earlier today, skipped (--fresh runs it again)", flush=True)
            continue
        log = OUT / f"{key}.log"
        log.write_text("", encoding="utf-8")
        print(f"{key}: {title} ...", flush=True)
        start = time.time()
        if key == "loop":
            try:
                codes = [step_loop(log)]
            except Exception as e:
                with open(log, "a", encoding="utf-8") as f:
                    f.write(f"loop step failed: {e!r}\n")
                codes = [1]
        elif not cmds:
            state["steps"][key] = dict(status="skipped (nothing to run on this checkout)")
            write_json(STATE, state)
            continue
        else:
            codes = [run(c, log, STEP_TIMEOUT[key])[0] for c in cmds]
        ok = all(c == 0 for c in codes)
        state["steps"][key] = dict(status="done" if ok else f"finished with errors {codes}",
                                   seconds=round(time.time() - start))
        write_json(STATE, state)  # after every step, so a stopped run resumes at the next one
        print(f"{key}: {state['steps'][key]['status']}", flush=True)
    write_report(state, plan)
    if args.fix:
        branch, msgs = apply_results(day, push=args.push)
        with open(REPORT, "a", encoding="utf-8") as f:
            f.write("## Applied on a branch (--fix)\n\n" + "".join(f"- {m}\n" for m in msgs) + "\n")
        print("\n".join(["fix:"] + [f"  {m}" for m in msgs]), flush=True)
    print(f"report: {REPORT}")
    if args.push:
        print(f"pushed to branch {push_report(day)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
