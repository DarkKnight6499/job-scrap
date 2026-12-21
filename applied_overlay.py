"""Applied overlay: queue ids you applied to, kept outside data/queue.json.

The n8n mail flow (n8n/README.md) reads application mail into a private Google Sheet and writes only the queue ids it
matched to `applied.json` on the `applied-ids` branch. The scout workflow copies that file in before a run and points
JOB_SCOUT_APPLIED at it; a local run reads data/applied.json if present. Rejections, interviews and dates never come
here: the file holds ids only.

File shape: {"ids": ["Company:job-id", ...], "updated": "2026-12-21"}. A plain list of ids is accepted too.
A missing or malformed file changes nothing and never breaks a run.
"""
import json
import os
from pathlib import Path

ENV = "JOB_SCOUT_APPLIED"


def load_applied_ids(path=None, home=None):
    """Return the set of queue ids in the overlay file (empty when it is missing or unreadable)."""
    if path is None:
        path = os.environ.get(ENV) or (Path(home) / "applied.json" if home else None)
    if not path:
        return set()
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    ids = data.get("ids") if isinstance(data, dict) else data
    if not isinstance(ids, list):
        return set()
    return {i.strip() for i in ids if isinstance(i, str) and i.strip()}


def apply_applied(queue, ids):
    """Set state "applied" on every row whose id is listed, and on rows sharing its lineage_root, so a repost of a
    job you applied to stays applied. Rows already applied are left alone. Returns the number of rows changed."""
    if not ids:
        return 0
    roots = set(ids)
    for e in queue:
        if e.get("id") in ids and e.get("lineage_root"):
            roots.add(e["lineage_root"])
    changed = 0
    for e in queue:
        if e.get("state") == "applied":
            continue
        if e.get("id") in roots or e.get("lineage_root") in roots:
            e["state"] = "applied"
            changed += 1
    if changed:
        print(f"applied overlay: marked {changed} rows applied")
    return changed
