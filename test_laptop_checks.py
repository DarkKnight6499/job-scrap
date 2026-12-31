"""laptop_checks.py: one resumable run of every laptop-only check, with one report."""
import json
import subprocess
import sys
from pathlib import Path

import laptop_checks as lc

CFG = [dict(name="Acme", ats="icims"), dict(name="Beta", ats="jibe"), dict(name="Gamma", ats="workday"),
       dict(name="Delta", ats="greenhouse"), dict(name="Rip", ats="rippling")]


def _setup(tmp_path, monkeypatch):
    out = tmp_path / "laptop_report"
    monkeypatch.setattr(lc, "OUT", out)
    monkeypatch.setattr(lc, "STATE", out / "state.json")
    monkeypatch.setattr(lc, "REPORT", out / "REPORT.md")
    monkeypatch.setattr(lc, "config", lambda: CFG)
    return out


def test_loop_summary_counts_each_extra_boards_latest_result(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    log = tmp_path / "workday_local.log"
    log.write_text("\n".join([
        "2026-12-19 10:00:00 FAIL Acme: HTTP Error 403 [1, 5 left]",
        "2026-12-19 10:05:00 OK Acme: 12 jobs in 3s, 0 new matching",
        "2026-12-19 10:06:00 FAIL Beta: HTTP Error 504 [2, 4 left]",
        "2026-12-19 10:07:00 OK Gamma: 40 jobs in 9s, 1 new matching",
        "2026-12-19 10:08:00 published 300 boards to workday-local",
    ]), encoding="utf-8")
    s = lc.loop_summary(log, tmp_path / "workday_local.lock")
    assert s["running"] is False and s["last_publish"] == "2026-12-19 10:08:00"
    assert s["extra"]["icims"] == dict(ok=1, fail=0, boards=1)
    assert s["extra"]["jibe"] == dict(ok=0, fail=1, boards=1)
    assert s["extra"]["rippling"] == dict(ok=0, fail=0, boards=1)
    assert s["extra_fail_samples"] == ["FAIL Beta: HTTP Error 504 [2, 4 left]"]


def test_live_sample_reports_a_crashing_board_and_goes_on(monkeypatch, tmp_path):
    _setup(tmp_path, monkeypatch)

    def fetch(c):
        if c["name"] == "Beta":
            raise RuntimeError("boom")
        return c, [{"id": 1}], True, None
    rows = lc.live_sample(fetch)
    assert [r.split()[0] for r in rows] == ["OK", "FAIL", "OK"] and "boom" in rows[1]


def test_boards_step_takes_only_non_workday_boards_the_runner_failed():
    health = {"companies": {"failed": ["Gamma", "Delta", "Gone"], "incomplete": ["Acme"]}}
    assert lc.boards_to_probe(CFG, health) == ["Acme", "Delta"]


def test_campus_step_runs_only_when_its_script_is_here_and_passes_apply(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    monkeypatch.setattr(lc, "boards_to_probe", lambda: [f"B{i}" for i in range(85)])
    args = lc.argparse.Namespace(apply=True, campus_max=7)
    monkeypatch.setattr(lc, "REPO", tmp_path)
    plan = {k: cmds for k, _, cmds in lc.steps(args)}
    assert plan["campus"] is None
    assert [len(c) - 4 for c in plan["boards"]] == [40, 40, 5]  # chunks of names after "py -X utf8 probe_boards.py"
    (tmp_path / "campus_probe_local.py").write_text("")
    plan = {k: cmds for k, _, cmds in lc.steps(args)}
    assert plan["campus"][0][-3:] == ["--max", "7", "--apply"]


def test_a_second_run_the_same_day_skips_finished_steps_and_fresh_reruns_them(tmp_path, monkeypatch):
    out = _setup(tmp_path, monkeypatch)
    ran = []
    ok = [sys.executable, "-c", "print('fine')"]
    bad = [sys.executable, "-c", "import sys; sys.exit(3)"]
    plan = [("loop", "Loop", None), ("domains", "Domains", [ok]), ("dates", "Dates", [bad]), ("campus", "Campus", None)]
    monkeypatch.setattr(lc, "steps", lambda args: plan)
    monkeypatch.setattr(lc, "step_loop", lambda log: ran.append("loop") or 0)
    real_run = lc.run
    monkeypatch.setattr(lc, "run", lambda c, log, t: (ran.append(c[-1]), real_run(c, log, t))[1])
    assert lc.main([]) == 0
    state = json.loads((out / "state.json").read_text())["steps"]
    assert state["loop"]["status"] == "done" and state["domains"]["status"] == "done"
    assert state["dates"]["status"].startswith("finished with errors") and state["campus"]["status"].startswith("skipped")
    assert "fine" in (out / "domains.log").read_text() and (out / ".gitignore").read_text() == "*\n"
    report = (out / "REPORT.md").read_text()
    assert "## Domains (domains): done" in report and "## Dates (dates): finished with errors" in report
    ran.clear()
    lc.main([])
    assert ran == ["import sys; sys.exit(3)"]  # only the step that did not finish runs again
    ran.clear()
    lc.main(["--fresh", "--only", "loop"])
    assert ran == ["loop"]


def test_push_commits_the_report_on_its_own_branch_without_touching_the_checkout(tmp_path, monkeypatch):
    git = lambda *a, cwd: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cwd, check=True,
                                         capture_output=True, text=True).stdout.strip()
    origin, repo = tmp_path / "origin.git", tmp_path / "repo"
    git("init", "-q", "--bare", "-b", "main", str(origin), cwd=tmp_path)
    git("clone", "-q", str(origin), str(repo), cwd=tmp_path)
    (repo / "README.md").write_text("x")
    git("add", "README.md", cwd=repo)
    git("commit", "-qm", "init", cwd=repo)
    git("push", "-q", "origin", "HEAD:main", cwd=repo)
    git("checkout", "-qb", "work", cwd=repo)
    (repo / "local.txt").write_text("uncommitted work")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "t"); monkeypatch.setenv("GIT_AUTHOR_EMAIL", "t@t")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "t"); monkeypatch.setenv("GIT_COMMITTER_EMAIL", "t@t")
    monkeypatch.setattr(lc, "REPO", repo)
    monkeypatch.setattr(lc, "OUT", repo / "laptop_report")
    (repo / "laptop_report").mkdir()
    (repo / "laptop_report" / "REPORT.md").write_text("# report")
    (repo / "laptop_report" / "state.json").write_text("{}")
    (repo / "laptop_report" / ".gitignore").write_text("*\n")
    assert lc.push_report("2026-12-19") == "laptop-report-2026-12-19"
    files = git("ls-tree", "-r", "--name-only", "laptop-report-2026-12-19", cwd=origin).splitlines()
    assert "laptop_report/REPORT.md" in files and "laptop_report/state.json" not in files
    assert "laptop_report/.gitignore" not in files
    assert git("rev-parse", "--abbrev-ref", "HEAD", cwd=repo) == "work"
    assert (repo / "local.txt").read_text() == "uncommitted work"
    assert not Path(git("worktree", "list", cwd=repo).splitlines()[-1].split()[0]).name.startswith("wt")


def test_the_loop_checkout_with_the_newest_log_is_read(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    monkeypatch.setattr(lc, "REPO", tmp_path)
    loop = tmp_path / "_local" / "workday-loop"
    loop.mkdir(parents=True)
    (loop / "workday_local.log").write_text("2026-12-19T10:00:00Z published 3 boards to workday-local", encoding="utf-8")
    assert lc.loop_folder() == loop
    assert lc.loop_summary()["last_publish"] == "2026-12-19T10:00:00"


def test_a_leftover_lock_file_is_not_a_running_loop(tmp_path):
    path = tmp_path / "workday_local.lock"
    assert lc.lock_held(path) is False
    path.write_text("")
    assert lc.lock_held(path) is False
    holder = subprocess.Popen([sys.executable, "-c", (
        "import os,sys,time\n"
        "f=open(sys.argv[1],'a+'); f.seek(0)\n"
        "if os.name=='nt':\n    import msvcrt; msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)\n"
        "else:\n    import fcntl; fcntl.flock(f.fileno(), fcntl.LOCK_EX)\n"
        "print('held', flush=True); time.sleep(30)\n"), str(path)], stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        assert lc.lock_held(path) is True
    finally:
        holder.kill()
        holder.wait()


def test_home_paths_are_removed_before_a_push():
    for text in (r'File "C:\Users\Some Name\job-scrap\a.py"', '"C:\\\\Users\\\\bob\\\\x.json"', "c:/users/bob/x"):
        out = lc.scrub(text)
        assert "~" in out and "bob" not in out and "Some Name" not in out


def test_recheck_reads_aon_and_shows_what_a_failing_jibe_list_url_answers(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    monkeypatch.setattr(lc, "config", lambda: CFG + [dict(name="Aon", ats="jibe", host="jobs.aon.com")])
    asked = []

    def fetch(c):
        raise ValueError("Expecting value: line 1 column 1 (char 0)")
    rows = lc.recheck(fetch, answer=lambda url: asked.append(url) or "HTTP 200 [text/html] '<html>'")
    assert rows[0].startswith("FAIL jibe") and "Expecting value" in rows[0]
    assert asked == ["https://jobs.aon.com/api/jobs?page=1&limit=1"] and "text/html" in rows[1]


def test_recheck_says_when_a_board_left_config(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    assert lc.recheck(lambda c: (c, [], True, None), answer=lambda u: "") == ["SKIP Aon: not in config"]


# ---- --fix ----

def _git(*a, cwd):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


CFG_TEXT = """{
 "filters": {},
 "companies": [
  {
   "name": "KeyBank",
   "ats": "workday",
   "host": "key.wd5.myworkdayjobs.com"
  },
  {
   "name": "Mirrored",
   "ats": "workday",
   "mirror": {"ats": "phenom", "host": "old.example.com"},
   "host": "m.wd1.myworkdayjobs.com"
  },
  {
   "name": "Green",
   "ats": "greenhouse",
   "slug": "green"
  }
 ]
}
"""
MIRROR = {"ats": "phenom", "host": "www.key.com", "path": "/careers"}


def test_apply_mirrors_adds_only_to_an_unmirrored_workday_company(tmp_path):
    cfg = tmp_path / "config.json"
    cfg.write_text(CFG_TEXT)
    msgs = lc.apply_mirrors({"KeyBank": MIRROR, "Mirrored": {"ats": "phenom", "host": "new.example.com"},
                             "Green": MIRROR, "Gone": MIRROR}, cfg)
    by = {c["name"]: c for c in json.loads(cfg.read_text())["companies"]}
    assert by["KeyBank"]["mirror"] == MIRROR and by["Mirrored"]["mirror"]["host"] == "old.example.com"
    assert "mirror" not in by["Green"]
    assert any(m.startswith("added mirror KeyBank") for m in msgs)
    assert any("compare by hand" in m for m in msgs) and sum(m.startswith("skipped") for m in msgs) == 3
    assert lc.apply_mirrors({"KeyBank": MIRROR}, cfg) == ["mirror KeyBank: already in config.json"]


def _repo(tmp_path, monkeypatch):
    origin, repo = tmp_path / "origin.git", tmp_path / "repo"
    _git("init", "-q", "--bare", "-b", "main", str(origin), cwd=tmp_path)
    _git("clone", "-q", str(origin), str(repo), cwd=tmp_path)
    (repo / "data").mkdir()
    (repo / "data" / "config.json").write_text(CFG_TEXT)
    (repo / "validate_config.py").write_text("print('config OK')\n")
    _git("add", ".", cwd=repo)
    _git("commit", "-qm", "init", cwd=repo)
    _git("push", "-q", "origin", "HEAD:main", cwd=repo)
    _git("checkout", "-qb", "work", cwd=repo)
    (repo / "local.txt").write_text("uncommitted work")
    for k in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{k}_NAME", "t")
        monkeypatch.setenv(f"GIT_{k}_EMAIL", "t@t")
    monkeypatch.setattr(lc, "REPO", repo)
    monkeypatch.setattr(lc, "OUT", repo / "laptop_report")
    return origin, repo


def _campus(cfg, log, day):
    data = json.loads(cfg.read_text())
    data["companies"].append(dict(name="Acme Campus", ats="workday", host="acme.wd1.myworkdayjobs.com"))
    cfg.write_text(json.dumps(data, indent=1))
    log.write_text("[]")
    return ["added Acme Campus"]


def test_fix_commits_boards_and_mirrors_on_a_local_branch_when_checks_pass(tmp_path, monkeypatch):
    origin, repo = _repo(tmp_path, monkeypatch)
    ok = [sys.executable, "-c", "print('1 passed')"]
    branch, msgs = lc.apply_results("2026-12-21", test_cmd=ok, campus=_campus, mirrors={"KeyBank": MIRROR})
    assert branch == "laptop-fixes-2026-12-21"
    cfg = json.loads(_git("show", f"{branch}:data/config.json", cwd=repo))
    names = {c["name"]: c for c in cfg["companies"]}
    assert names["KeyBank"]["mirror"] == MIRROR and "Acme Campus" in names
    assert any(m.startswith("tests: passed") for m in msgs) and "git push -u origin" in msgs[-1]
    assert _git("ls-remote", "--heads", str(origin), branch, cwd=repo) == ""  # not pushed without --push
    assert _git("rev-parse", "--abbrev-ref", "HEAD", cwd=repo) == "work"
    assert (repo / "local.txt").read_text() == "uncommitted work"
    assert "Acme Campus" not in (repo / "data" / "config.json").read_text()
    assert "added mirror KeyBank" in (repo / "laptop_report" / "fixes.log").read_text()
    # a second run the same day keeps the first commit under another name
    branch2, _ = lc.apply_results("2026-12-21", test_cmd=ok, campus=_campus, mirrors={})
    assert branch2 == branch and "laptop-fixes-2026-12-21-earlier-" in _git("branch", "--list", cwd=repo)


def test_fix_does_not_commit_when_tests_fail_or_nothing_changed(tmp_path, monkeypatch):
    _, repo = _repo(tmp_path, monkeypatch)
    bad = [sys.executable, "-c", "import sys; print('1 failed'); sys.exit(1)"]
    branch, msgs = lc.apply_results("2026-12-21", test_cmd=bad, campus=_campus, mirrors={})
    assert branch is None and any(m.startswith("tests: FAILED") for m in msgs)
    assert "laptop-fixes" not in _git("branch", "--list", cwd=repo)
    branch, msgs = lc.apply_results("2026-12-21", campus=lambda *a: [], mirrors={})
    assert branch is None and msgs == ["nothing to apply: no new board or mirror"]


def test_fix_keeps_the_campus_step_off_its_own_branch(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    monkeypatch.setattr(lc, "REPO", tmp_path)
    monkeypatch.setattr(lc, "boards_to_probe", lambda: [])
    (tmp_path / "campus_probe_local.py").write_text("")
    plan = {k: c for k, _, c in lc.steps(lc.argparse.Namespace(apply=True, fix=True, campus_max=5))}
    assert "--apply" not in plan["campus"][0]
