"""Remove queued rows whose title the current exclude rules reject. Dry run unless --apply is given."""
import argparse
import sys
from collections import Counter

import atomic_json
import job_scout

# config
__author__ = "Priyanshu Kundu"
QUEUE_PATH = job_scout.HOME / "queue.json"
CONFIG_PATH = job_scout.HOME / "config.json"
STATE_COLUMN = "state"
SOURCE_COLUMN = "source"
ROLE_COLUMN = "role"
SWEEP_STATES = ("new", "opt_only")  # states nobody has acted on
SWEEP_SOURCE = "job-scout"  # other sources have their own cleanup, e.g. _merge_handshake
TOP_TITLES = 20


def is_excluded(entry, filters):
    if entry.get(STATE_COLUMN) not in SWEEP_STATES or entry.get(SOURCE_COLUMN) != SWEEP_SOURCE:
        return False
    # title_filter_reason carries the intern lifting; location is left out so multi-site rescues are not re-judged
    return job_scout.title_filter_reason({"title": entry.get(ROLE_COLUMN) or ""}, filters) is not None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true", help="rewrite queue.json without the excluded rows")
    args = ap.parse_args(argv)
    filters = job_scout.load_json(CONFIG_PATH, {}).get("filters", {})
    queue = job_scout.load_json(QUEUE_PATH, [])
    keep, removed = [], []
    for entry in queue:
        (removed if is_excluded(entry, filters) else keep).append(entry)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # a cp1252 console must not crash on a title
    print(f"{len(removed)} of {len(queue)} rows match a title exclude rule")
    for title, n in Counter(e[ROLE_COLUMN] for e in removed).most_common(TOP_TITLES):
        print(f"{n:5}  {title}")
    if not args.apply:
        print("dry run: nothing written (use --apply)")
    elif removed:
        # no tombstone: intake and --recall both re-run the title rules, and a loosened rule should bring rows back
        atomic_json.write(str(QUEUE_PATH), keep)
        print(f"removed {len(removed)} rows from {QUEUE_PATH}")


if __name__ == "__main__":
    main()
