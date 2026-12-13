#!/bin/bash
mkdir -p probe_out
python -u recruiter_feeds.py --dry-run > probe_out/live.log 2>&1 || true
