"""Reads Workday boards one at a time from this machine and feeds them to the hourly GitHub run.

Cloudflare challenges GitHub runner IPs on most Workday requests since 2026-12-02, while a home IP passes at a slow
pace. The loop reads one board at 1 request a second, keeps each good read for 6 hours in one snapshot, and force-pushes
that file to the workday-local branch every 10 minutes; scout.yml uses it to fill boards the run itself could not read.
A board GitHub read in full within COVERED_HOURS (health.json) is skipped here; only its missing descriptions are read.
It also reads the descriptions of new matches (and of queue rows added since the break) and ships them in the snapshot.
Boards of the ATS types in job_scout.LOCAL_EXTRA_ATS (iCIMS, Jibe, Rippling: refused on the runner since 2026-12-17) are
read the same way every EXTRA_EVERY_HOURS, between Workday boards, and the hourly run fills them from the snapshot too.

  pythonw workday_local.py            run until stopped (updates itself to origin/main before each pass)
  py -3 workday_local.py --stop       ask a running loop to stop after the current board
  py -3 workday_local.py --max 3 --no-push   read 3 boards, publish nothing
"""
import argparse
import gzip
import json
import os
import random
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent
BRANCH, FILE = "workday-local", "workday_snapshot.json.gz"  # gzip: 6 boards are already 2 MB raw
SNAPSHOT, TIMES = REPO / FILE, REPO / "workday_read_times.json"
LOG, STOP, LOCK = REPO / "workday_local.log", REPO / "workday_local.stop", REPO / "workday_local.lock"
SENT = REPO / "workday_jd_sent.json"  # backfill rows already read, so each is asked for once a week
DAILY = REPO / "workday_daily_read.json"  # last good read of each daily or mirrored board
PAGES = REPO / "workday_page_cache.json.gz"  # last whole listing of each board and its first page
NO_WINDOW = 0x08000000 if os.name == "nt" else 0  # no console flash from child processes under pythonw
RATE = 1.0                  # Workday requests a second; 1.5 to 4 drew rising 429s from this IP
PUBLISH_EVERY = 600         # seconds
PINNED_EVERY_HOURS = 3      # job_scout.WORKDAY_PINNED are re-read this often, ahead of the pass
KEEP_HOURS = 6              # job_scout.LOCAL_WORKDAY_MAX_AGE_HOURS
DETAIL_MAX = 60             # description reads per board visit
BACKFILL_SINCE = "2026-12-01"  # the runner has been refused since then; older rows were cached before
SENT_DAYS = 7
EXTRA_EVERY_HOURS = 4        # each LOCAL_EXTRA_ATS board is read this often; under KEEP_HOURS, so the run always has one
FULL_EVERY_HOURS = 24       # an unchanged board is still read whole this often, which is when postings can close
# The slowest boards (37% of a pass, Dec 2026 log) are read once a day; pinned boards never belong here.
DAILY_BOARDS = ("Accenture", "Walmart", "Lowe's", "Target", "PwC", "JLL", "RTX", "DaVita", "Thermo Fisher Scientific",
                "Beth Israel Lahey Health")
DAILY_EVERY_HOURS = 24
TOTAL_CAP = 2000            # Workday stops counting here, so a total at the cap cannot show a change
REFUSED_SHARE, REFUSED_MIN, REFUSED_BOARDS = 0.5, 15, 2  # a board over half refused is dropped; 2 in a row: rest
RESTS, GOOD_RUN = (600, 1800), 20  # 10 min, then 30 while refusals return before a good run
RETRY_AFTER_HOURS = (1, 2, 4)  # a refused board comes back this long after each refusal, then waits for the next pass
COVERED_HOURS = 12          # a board health.json shows read in full this recently is left to GitHub
HEALTH_MAX_AGE_HOURS = 3    # an older health.json proves nothing, so no board is skipped on it
TRIED_HOURS = 4             # a board tried here waits this long, whatever came of it, since passes can be short
PASS_MIN_SECONDS = 600      # a pass that found little to do waits out the rest of this before the next
DETAILS_ONLY = "descriptions only"  # err of a snapshot row without a listing: job_scout takes its details, never its jobs
FAILURE_KEEP_HOURS = 24     # a board's last failure stays in the snapshot this long, for health.json to show
CUT_SHORT = "HTTP 429: bot challenge partway through the listing"  # its text keeps "429", so it is retried and counted


UPDATE_TRIES, UPDATE_WAIT_S = 5, 20


def stamp(now=None):
    return (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")


def git(*args, inp=None):
    # Bytes in: text mode on Windows turns the newline mktree reads into CRLF, which ends up in the file name.
    done = subprocess.run(["git", "-C", str(REPO), *args], input=None if inp is None else inp.encode("utf-8"),
                          capture_output=True, check=True, timeout=300, creationflags=NO_WINDOW)
    return done.stdout.decode("utf-8", "replace").strip()


def say(text):
    line = f"{stamp()} {text}"
    print(line, flush=True)


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path, data):
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def read_snapshot(part="boards"):
    try:
        return json.loads(gzip.decompress(SNAPSHOT.read_bytes())).get(part, {})
    except (OSError, ValueError, EOFError):
        return {}


def write_snapshot(boards, failures=None):
    """failures ({board: {err, at}}) tells health.json why a board has no laptop read; job_scout reads only boards."""
    tmp = Path(str(SNAPSHOT) + ".tmp")
    body = {"generated_at": stamp(), "boards": boards, "failures": failures or {}}
    tmp.write_bytes(gzip.compress(json.dumps(body).encode("utf-8")))
    os.replace(tmp, SNAPSHOT)


def note_failure(failures, name, err, now=None):
    """Keeps each board's last failure for FAILURE_KEEP_HOURS; a complete read (err None) clears it."""
    if err is None:
        failures.pop(name, None)
    else:
        failures[name] = {"err": str(err)[:200], "at": stamp(now)}
    cut = stamp((now or datetime.now(timezone.utc)) - timedelta(hours=FAILURE_KEEP_HOURS))
    for n in [n for n, f in failures.items() if not isinstance(f, dict) or f.get("at", "") < cut]:
        failures.pop(n)
    return failures


def cut_short(reused, err, complete, challenged):
    """A fresh read that Cloudflare challenged partway: the rest of its pages failed without a request, so the board
    guard never saw them. It is a refusal for retries and rests, though the rows it did get are real."""
    return not reused and err is None and complete is False and bool(challenged)


def keep_entry(old, jobs, cut, now=None):
    """The snapshot row to keep after a cut-short read: a complete read still inside KEEP_HOURS stays, since a partial
    one would stop the run from closing postings on that board; with no such read the partial rows are better than none."""
    fresh = old and old.get("complete") and old.get("err") is None and old.get("read_at", "") >= stamp(
        (now or datetime.now(timezone.utc)) - timedelta(hours=KEEP_HOURS))
    return old if cut and fresh else None


def prune(boards, now=None):
    cut = stamp((now or datetime.now(timezone.utc)) - timedelta(hours=KEEP_HOURS))
    return {n: r for n, r in boards.items() if r.get("read_at", "") >= cut}


def schedule_retry(retries, tries, c, err, pinned_names, now=None):
    """Queues a refused board for a later try in this pass; returns the wait in hours, or None."""
    name = c["name"]
    if err is None or "429" not in str(err) or name in pinned_names:  # pinned boards already come back on their own
        return None
    n = tries.get(name, 0)
    if n >= len(RETRY_AFTER_HOURS):
        return None
    tries[name] = n + 1
    retries[name] = (stamp((now or datetime.now(timezone.utc)) + timedelta(hours=RETRY_AFTER_HOURS[n])), c)
    return RETRY_AFTER_HOURS[n]


def pass_order(ordered, fresh, mirrored, pinned_names, tried=(), seed=None):
    """Boards with no read still in the snapshot go first, unmirrored before mirrored (a career site already covers a
    mirrored one), so a restart or a long rest does not read the same small boards again while others wait. A pinned
    board leads only when it is due; one tried recently waits at the end, and next_board brings it back when due."""
    def key(c):
        pinned = c["name"] in pinned_names
        return (1 if not pinned else 2 if c["name"] in tried else 0, c["name"] in fresh, c["name"] in mirrored)
    out = sorted(ordered, key=key)
    if seed is None:
        return out
    pick, start = random.Random(seed), 0
    for i in range(1, len(out) + 1):  # each group starts at a random point, so restarts do not open on the same boards
        if i == len(out) or key(out[i]) != key(out[start]):
            cut = pick.randrange(i - start)
            out[start:i] = out[start + cut:i] + out[start:start + cut]
            start = i
    return out


def drop_read_today(queue, read_ok, now=None):
    """Leaves out a daily board that was read successfully in the last DAILY_EVERY_HOURS; a failed one stays due."""
    cut = stamp((now or datetime.now(timezone.utc)) - timedelta(hours=DAILY_EVERY_HOURS))
    return [c for c in queue if c["name"] not in DAILY_BOARDS or read_ok.get(c["name"], "") < cut]


def covered_boards(report, mirrored, read_ok, now=None):
    """Boards that need no listing read here: read in full by GitHub's runs (health.json) or, for a mirrored board
    (GitHub reads its career site, not Workday), read by this loop, within COVERED_HOURS."""
    now = now or datetime.now(timezone.utc)
    cut = stamp(now - timedelta(hours=COVERED_HOURS))
    out = {n for n in mirrored if read_ok.get(n, "") >= cut}
    if (report.get("generated_at") or "") < stamp(now - timedelta(hours=HEALTH_MAX_AGE_HOURS)):
        return out
    out |= {n for n, t in (report.get("last_success") or {}).items() if n not in mirrored and (t or "") >= cut}
    groups, fetched = report.get("companies") or {}, report.get("last_fetch_ok") or {}
    empty = set(groups.get("zero_results") or ()) - set(groups.get("incomplete") or ()) - set(mirrored)
    return out | {n for n in empty if (fetched.get(n) or "") >= cut}  # last_success counts only boards with postings


def due_boards(queue, covered, times, pinned_names, now=None):
    """The pass's boards: not pinned (next_board brings those), not covered and not tried within TRIED_HOURS."""
    cut = stamp((now or datetime.now(timezone.utc)) - timedelta(hours=TRIED_HOURS))
    return [c for c in queue if c["name"] not in pinned_names and c["name"] not in covered and times.get(c["name"], "") < cut]


def description_boards(queue, covered, times, pinned_names, queue_rows, boards, sent, now=None):
    """Covered boards that still have postings without a description, each at most once per COVERED_HOURS."""
    cut = stamp((now or datetime.now(timezone.utc)) - timedelta(hours=COVERED_HOURS))
    return [c for c in queue if c["name"] in covered and c["name"] not in pinned_names and times.get(c["name"], "") < cut
            and detail_targets(c["name"], [], queue_rows, (boards.get(c["name"]) or {}).get("details") or {}, sent)]


def add_details(boards, name, found, now=None):
    """Puts descriptions read without a listing into the snapshot, beside a listing already there or in a DETAILS_ONLY row."""
    row = boards.get(name)
    if row is None:
        row = boards[name] = dict(jobs=[], complete=False, err=DETAILS_ONLY, details={})
    if row.get("err") is not None:
        row["read_at"] = stamp(now)
    row["details"] = {**(row.get("details") or {}), **found}


def recently_checked(mirrored, read_ok, now=None):
    """Mirrored boards whose own Workday listing was read lately; only these may wait at the back of a pass."""
    cut = stamp((now or datetime.now(timezone.utc)) - timedelta(hours=DAILY_EVERY_HOURS))
    return {n for n in mirrored if read_ok.get(n, "") >= cut}


def first_pages(js, c):
    """[[site, total, first page paths]] at one request a site; None when it cannot show whether the board changed."""
    mark = []
    for site in c["site"] if isinstance(c["site"], list) else [c["site"]]:
        try:
            d = js.http(f"https://{c['host']}/wday/cxs/{c['tenant']}/{site}/jobs",
                        data={"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""})
        except Exception:  # noqa: BLE001  the full read that follows reports the failure
            return None
        total = d.get("total")
        if not isinstance(total, int) or total >= TOTAL_CAP:
            return None
        mark.append([site, total, [p.get("externalPath") for p in d.get("jobPostings") or []]])
    return mark


def unchanged(entry, mark, now=None):
    """True when the board's total and first page match its last whole read, and that read is recent enough."""
    cut = stamp((now or datetime.now(timezone.utc)) - timedelta(hours=FULL_EVERY_HOURS))
    return bool(entry and mark and entry.get("mark") == mark and entry.get("full_at", "") >= cut)


def read_pages():
    try:
        return json.loads(gzip.decompress(PAGES.read_bytes()))
    except (OSError, ValueError, EOFError):
        return {}


def write_pages(pages):
    tmp = Path(str(PAGES) + ".tmp")
    tmp.write_bytes(gzip.compress(json.dumps(pages).encode("utf-8"), 3))
    os.replace(tmp, PAGES)


def next_board(queue, pinned, times, now=None, retries=None, extra=()):
    """The pinned board that has gone unread longest past PINNED_EVERY_HOURS, else the non-Workday board (`extra`)
    tried longest ago past EXTRA_EVERY_HOURS, else a refused board whose retry is due, else the next board of the pass."""
    cut = stamp((now or datetime.now(timezone.utc)) - timedelta(hours=PINNED_EVERY_HOURS))
    due = sorted((c for c in pinned if times.get(c["name"], "") < cut), key=lambda c: times.get(c["name"], ""))
    if due:
        queue[:] = [c for c in queue if c["name"] != due[0]["name"]]
        return due[0]
    cut = stamp((now or datetime.now(timezone.utc)) - timedelta(hours=EXTRA_EVERY_HOURS))
    due = sorted((c for c in extra if times.get(c["name"], "") < cut), key=lambda c: (times.get(c["name"], ""), c["name"]))
    if due:
        return due[0]
    ready = sorted((due_at, n) for n, (due_at, _) in (retries or {}).items() if due_at <= stamp(now))
    if ready:
        return retries.pop(ready[0][1])[1]
    return queue.pop(0) if queue else None


class Refused(Exception):
    """Raised before a request once the current board is mostly refused, so one tenant cannot burn the loop's time."""


class BoardGuard:
    def __init__(self):
        self.lock = threading.Lock()
        self.streak = 0  # refused boards in a row
        self.good, self.level = 0, -1  # boards read since the last rest; step on RESTS
        self.start()

    def start(self):
        self.requests = self.refusals = 0
        self.dropped = False

    def request(self):
        with self.lock:
            if self.requests >= REFUSED_MIN and self.refusals / self.requests > REFUSED_SHARE:
                self.dropped = True
            if self.dropped:
                raise Refused(f"HTTP 429 on {self.refusals} of {self.requests} requests, board dropped")
            self.requests += 1

    def refusal(self):
        with self.lock:
            self.refusals += 1

    def finish(self, err, pinned=False):
        """True when this board makes REFUSED_BOARDS refused ones in a row: time to rest. A refused pinned board is
        left out of the count: the two largest are refused on their own, which says little about the next board."""
        refused = self.dropped or (err is not None and "429" in str(err))
        if refused and pinned:
            return False
        self.streak = self.streak + 1 if refused else 0
        self.good += err is None and not refused
        if self.streak >= REFUSED_BOARDS:
            self.streak = 0
            return True
        return False

    def rest_seconds(self):
        """The shortest rest after a good run; one step longer each time the refusals come back quickly."""
        self.since = self.good
        self.level = 0 if self.good >= GOOD_RUN or self.level < 0 else min(self.level + 1, len(RESTS) - 1)
        self.good = 0
        return RESTS[self.level]


def detail_targets(name, new_jobs, queue_rows, have, sent):
    """Postings of one board that need a description: new matches, then queue rows whose description failed (newest
    first: their sponsorship, experience and salary are unchecked until one is read), then rows shown and either
    recent, undated or still dated by the listing's "Posted N Days Ago" estimate (the detail read carries the exact
    startDate, which the scout then stores in place of the estimate or the blank). A row with its description and an
    exact date is finished."""
    out = {str(j["id"]): j for j in new_jobs}
    rows = [e for e in queue_rows if e.get("company") == name and not e.get("closed_on") and e["id"] not in sent
            and (e.get("description_status") == "failed"
                 or (e.get("state") in ("new", "opt_only")
                     and not (e.get("description_status") == "ok" and e.get("posted") and e.get("posted_source") != "approx")
                     and (e.get("first_seen", "") >= BACKFILL_SINCE or not e.get("posted")
                          or e.get("posted_source") == "approx")))]
    rows.sort(key=lambda e: e.get("first_seen", ""), reverse=True)
    rows.sort(key=lambda e: e.get("description_status") != "failed")  # stable: failed rows first, each part newest first
    for e in rows:
        jid = e["id"].split(":", 1)[1]
        out.setdefault(jid, dict(id=jid, url=e.get("link"), site=e.get("site"), title=e.get("role"), location=e.get("location", "")))
    return [j for i, j in out.items() if i not in have][:DETAIL_MAX]


def read_details(js, c, targets, guard, tally=None):
    """Descriptions read for these postings. `tally`, when given, counts the reads that raised ("failed", with the
    first error kept as "first_error") or came back empty ("empty"), so the log shows why a pass read few."""
    found = {}
    tally = {} if tally is None else tally
    tally.update(failed=0, empty=0)
    for j in targets:
        if STOP.exists() or guard.dropped:
            break
        job = dict(j)  # describe() may rewrite the location
        try:
            text, posted, source = js.describe(c, job)
        except Exception as exc:  # noqa: BLE001  one posting's failure must not end the pass
            tally["failed"] += 1
            tally.setdefault("first_error", f"{type(exc).__name__}: {str(exc)[:80]}")
            continue
        if not text:
            tally["empty"] += 1
        else:
            found[str(j["id"])] = dict(text=text, posted=posted, posted_source=source, location=job.get("location", ""),
                                       closes=job.get("closes", ""))
    return found


def describe_misses(tally):
    """Log suffix naming the description reads that failed or came back empty, blank when none did."""
    parts = [f"{tally[k]} {k}" for k in ("failed", "empty") if tally.get(k)]
    if not parts:
        return ""
    first = f", first: {tally['first_error']}" if tally.get("first_error") else ""
    return f" ({', '.join(parts)}{first})"


def publish():
    """One-commit orphan branch, force-pushed, so the repo history does not grow with every snapshot."""
    blob = git("hash-object", "-w", str(SNAPSHOT))
    tree = git("mktree", inp=f"100644 blob {blob}\t{FILE}\n")
    commit = git("commit-tree", tree, "-m", f"Workday snapshot {stamp()}")
    git("push", "-q", "-f", "origin", f"{commit}:refs/heads/{BRANCH}")


def request_merge():
    """Asks GitHub for a laptop-only run (queue update and page deploy) when no run is active; an active or later
    hourly run merges the snapshot anyway, and dispatching over one would replace the single pending run."""
    def gh(*args):
        return subprocess.run(["gh", *args], cwd=REPO, capture_output=True, text=True, check=True, timeout=120,
                              creationflags=NO_WINDOW).stdout
    try:
        runs = json.loads(gh("run", "list", "--workflow", "job-scout", "--limit", "5", "--json", "status"))
        if any(r["status"] != "completed" for r in runs):
            say("a job-scout run is active; it or the next one merges this snapshot")
            return False
        gh("workflow", "run", "job-scout", "--ref", "main", "-f", "local_only=true")
        say("asked GitHub to merge the snapshot into the queue and redeploy")
        return True
    except (subprocess.SubprocessError, OSError, ValueError) as e:
        say(f"merge request failed, the hourly run will merge: {str(getattr(e, 'stderr', e))[:200]}")
        return False


def wait_out(began, clock=time.monotonic, sleep=time.sleep):
    """Keeps short passes PASS_MIN_SECONDS apart. It runs in the pass, since the parent process keeps its old code for days."""
    while not STOP.exists() and clock() - began < PASS_MIN_SECONDS:
        sleep(10)


def one_pass(max_boards, push):
    began = time.monotonic()
    sys.path.insert(0, str(REPO))
    import job_scout as js
    cfg = js.load_json(js.HOME / "config.json", None)
    js._load_title_terms(cfg)
    js._WORKDAY_GATE.set_rate(RATE)
    js.USE_MIRRORS = False
    guard = BoardGuard()
    real_wait, real_pause = js._RateGate.wait, js._RateGate.pause

    def wait(gate):
        if gate is js._WORKDAY_GATE:
            guard.request()
        real_wait(gate)

    def pause(gate, seconds):
        if gate is js._WORKDAY_GATE:
            guard.refusal()
        real_pause(gate, seconds)
    js._RateGate.wait, js._RateGate.pause = wait, pause

    workday = [c for c in cfg["companies"] if c.get("ats") == "workday"]
    extra = [c for c in cfg["companies"] if c.get("ats") in js.LOCAL_EXTRA_ATS]
    report = js.load_json(js.HEALTH_PATH, {})
    times = read_json(TIMES, {})
    read_ok = read_json(DAILY, {})
    mirrored = {c["name"] for c in workday if c.get("mirror")}  # their hosted read is the career site, not Workday
    last = {n: t for n, t in (report.get("last_fetch_ok") or {}).items() if n not in mirrored}
    last.update({n: t for n, t in times.items() if t > (last.get(n) or "")})
    queue = js._fetch_order(workday, last, report.get("slow_boards") or ())
    pinned = [c for c in workday if c["name"] in js.WORKDAY_PINNED]
    state = js.load_json(js.HOME / "state.json", {})
    boards = prune(read_snapshot())
    failures = note_failure(read_snapshot("failures"), "", None)  # "" is no board: this only drops old entries
    pages = read_pages()
    queue_rows = js.load_json(js.HOME / "queue.json", [])
    old = stamp(datetime.now(timezone.utc) - timedelta(days=SENT_DAYS))
    sent = {i: t for i, t in read_json(SENT, {}).items() if t >= old}
    dirty, published, done = False, time.time(), 0
    retries, tries, pinned_names = {}, {}, {c["name"] for c in pinned}
    recent = stamp(datetime.now(timezone.utc) - timedelta(hours=PINNED_EVERY_HOURS))
    seed = random.randrange(10000)
    covered = covered_boards(report, mirrored, read_ok)
    describe = description_boards(queue, covered, times, pinned_names, queue_rows, boards, sent)
    describe_names, listed_total = {c["name"] for c in describe}, len(queue)
    queue = drop_read_today(due_boards(queue, covered, times, pinned_names), read_ok)
    queue = pass_order(queue, {n for n, r in boards.items() if r.get("err") is None}, recently_checked(mirrored, read_ok), pinned_names,
                       {n for n, t in times.items() if t >= recent}, seed) + describe
    say(f"pass start: {len(queue) - len(describe)} of {listed_total} Workday boards to read ({len(covered)} read by GitHub or"
        f" today), {len(describe)} for descriptions only, at {RATE} requests a second, start seed {seed};"
        f" {len(extra)} iCIMS, Jibe and Rippling boards every {EXTRA_EVERY_HOURS} h")
    while not STOP.exists() and (max_boards is None or done < max_boards):
        c = next_board(queue, pinned, times, retries=retries, extra=extra)
        if c is None:  # retries not yet due are left to a later pass
            break
        is_workday = c.get("ats") == "workday"
        js.clear_challenged(keep=("icims",))  # its WAF refuses this machine too, about 68 s a board
        guard.start()
        if c["name"] in describe_names:
            name, tally = c["name"], {}
            targets = detail_targets(name, [], queue_rows, (boards.get(name) or {}).get("details") or {}, sent)
            found = read_details(js, c, targets, guard, tally)
            done += 1
            times[name] = stamp()
            write_json(TIMES, times)
            if found:
                add_details(boards, name, found)
                sent.update({f"{name}:{i}": stamp() for i in found})
                write_json(SENT, sent)
                dirty = True
            refused = f"HTTP 429 on {guard.refusals} of {guard.requests} requests, board dropped" if guard.dropped else None
            say(f"DESCRIBED {name}: {len(found)}/{len(targets)} descriptions{describe_misses(tally)} [{done}, {len(queue)} left]")
        else:
            started, mark = time.monotonic(), first_pages(js, c) if is_workday else None
            kept = pages.get(c["name"])
            reused = unchanged(kept, mark)
            if reused:  # incomplete on purpose: a reused listing may add postings and never closes one
                name, jobs, complete, err, took = c["name"], kept["jobs"], False, None, time.monotonic() - started
                if kept.get("live") is not None:
                    js.LIVE_TOTALS[name] = kept["live"]
            else:
                name, jobs, complete, err, took = js._timed_fetch(c)
                if err is None and complete and mark and not guard.dropped:
                    pages[name] = dict(mark=mark, jobs=jobs, full_at=stamp(), live=js.LIVE_TOTALS.get(name))
                elif err is None:
                    pages.pop(name, None)
            if guard.dropped:  # a partial read after dropping must never count as the board's listing
                jobs, complete, err = None, None, f"HTTP 429 on {guard.refusals} of {guard.requests} requests, board dropped"
            cut = cut_short(reused, err, complete, js._CHALLENGED)
            refused = CUT_SHORT if cut else err  # what the retry queue and the rest count see
            done += 1
            times[name] = stamp()  # tried: a refused pinned board must not be retried back to back
            write_json(TIMES, times)
            if err is None:
                if (name in DAILY_BOARDS or name in mirrored) and not cut:
                    read_ok[name] = stamp()
                    write_json(DAILY, read_ok)
                seen = js.seen_state.SeenIds(state.get(name))  # raw list or packed hashes, same `in` either way
                new = [j for j in jobs if str(j["id"]) not in seen and js.matches(j, cfg["filters"])]
                listed = {str(j["id"]) for j in jobs}
                details = {i: d for i, d in ((boards.get(name) or {}).get("details") or {}).items() if i in listed}
                targets = [] if cut else detail_targets(name, new, queue_rows, details, sent)  # the host is challenging
                tally = {}
                found = read_details(js, c, targets, guard, tally)
                details.update(found)
                sent.update({f"{name}:{i}": stamp() for i in found})
                write_json(SENT, sent)
                kept_old = keep_entry(boards.get(name), jobs, cut)
                if kept_old is None:
                    boards[name] = dict(jobs=jobs, complete=complete, err=None, read_at=stamp(), details=details,
                                        **({"live": js.LIVE_TOTALS[name]} if name in js.LIVE_TOTALS else {}))
                if cut or complete:
                    note_failure(failures, name, refused)
                dirty = True
                say(f"OK {name}: {len(jobs)} jobs in {took:.0f}s, {len(new)} new matching"
                    f"{' (unchanged)' if reused else '' if complete else ' (incomplete)'}"
                    f"{f', {len(found)}/{len(targets)} descriptions' if targets else ''}{describe_misses(tally)}"
                    f" [{done}, {len(queue)} left]")
                for j in new[:8]:
                    say(f"   NEW {name} | {j['title']} | {j.get('location', '')}")
                if cut:
                    wait_hours = schedule_retry(retries, tries, c, refused, pinned_names) if is_workday else None
                    say(f"CUT SHORT {name}: bot challenge after {len(jobs)} rows"
                        f"{', kept the earlier complete read' if kept_old else ''}"
                        f"{f', retry in {wait_hours} h' if wait_hours else ''}")
            else:
                note_failure(failures, name, err)
                wait_hours = schedule_retry(retries, tries, c, err, pinned_names) if is_workday else None  # extras: next round
                say(f"FAIL {name}: {str(err)[:120]} [{done}, {len(queue)} left]"
                    f"{f', retry in {wait_hours} h' if wait_hours else ''}")
        boards = prune(boards)
        if dirty and time.time() - published >= PUBLISH_EVERY:
            write_snapshot(boards, failures)
            write_pages(pages)
            if push:
                try:
                    publish()
                    say(f"published {len(boards)} boards to {BRANCH}")
                    dirty = False
                    request_merge()
                except subprocess.SubprocessError as e:
                    say(f"publish failed, will retry: {str(getattr(e, 'stderr', e))[:200]}")
            published = time.time()
        if is_workday and guard.finish(refused, c["name"] in pinned_names):  # rests are for Workday's refusals
            rest, read = guard.rest_seconds(), guard.since
            say(f"{REFUSED_BOARDS} boards in a row refused after {read} read: resting {rest // 60} min")
            if dirty and push:  # nothing read waits out the rest
                try:
                    write_snapshot(boards, failures)
                    write_pages(pages)
                    publish()
                    dirty = False
                    request_merge()
                except subprocess.SubprocessError as e:
                    say(f"publish failed, will retry: {str(getattr(e, 'stderr', e))[:200]}")
            for _ in range(rest // 10):
                if STOP.exists():
                    break
                time.sleep(10)
    if dirty:
        write_snapshot(boards, failures)
        write_pages(pages)
        if push:
            publish()
            say(f"published {len(boards)} boards to {BRANCH}")
            request_merge()
    if max_boards is None:
        wait_out(began)
    sys.stdout.flush()
    os._exit(0)


def update_code(tries=UPDATE_TRIES, wait=UPDATE_WAIT_S):
    """Moves the loop to the newest main; True when it did."""
    for left in reversed(range(tries)):
        try:
            git("fetch", "-q", "origin", "main")
            git("checkout", "-q", "-f", "--detach", "origin/main")
            return True
        except subprocess.SubprocessError as e:  # another pull in the shared repo can hold the ref lock
            error = str(getattr(e, "stderr", None) or e)[:200]
        if not left or STOP.exists():
            break
        say(f"update failed, trying again in {wait} s: {error}")
        time.sleep(wait)
    say(f"update failed, using current code: {error}")
    return False


def supervise():
    """Holds the single-instance lock and runs one pass per child process, on the newest code and state."""
    lock = open(LOCK, "a+")
    if os.name == "nt":
        import msvcrt
        try:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            say("another loop is already running")
            return
    STOP.unlink(missing_ok=True)
    say(f"loop start (pid {os.getpid()})")
    while not STOP.exists():
        update_code()
        child = subprocess.run([sys.executable, "-X", "utf8", str(REPO / "workday_local.py"), "--pass"],
                               stdout=sys.stdout, stderr=sys.stdout, creationflags=NO_WINDOW)
        if child.returncode:
            say(f"pass exited {child.returncode}, retrying in 5 min")
            time.sleep(300)
    say("loop stopped")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--stop", action="store_true")
    ap.add_argument("--pass", dest="single", action="store_true", help="one pass in this process")
    ap.add_argument("--max", type=int, help="stop after this many boards")
    ap.add_argument("--no-push", action="store_true")
    args = ap.parse_args()
    if args.stop:
        STOP.write_text("stop", encoding="utf-8")
        print("the loop stops after the current board")
        return
    if args.single or args.max:
        one_pass(args.max, not args.no_push)
    if sys.stdout is None or os.path.basename(sys.executable).lower().startswith("pythonw"):
        sys.stdout = sys.stderr = open(LOG, "a", encoding="utf-8", buffering=1)
    supervise()


if __name__ == "__main__":
    main()
