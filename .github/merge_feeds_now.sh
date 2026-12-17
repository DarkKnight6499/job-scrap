#!/usr/bin/env bash
# Starts a merge-only job-scout run (local_only: no board fetches) so rows a feed just pushed reach queue.json and the
# page now, not at the next hourly run. Skipped when a job-scout run is already waiting to start, because that run
# merges the feeds anyway and a new dispatch would take its place in the concurrency queue. Needs GH_TOKEN with
# actions: write. The feeds' own workflow_run trigger sees a fresh read_at after this run and stops at its first step.
set -euo pipefail
waiting=0
for s in queued pending waiting requested; do
  n=$(gh api "repos/$GITHUB_REPOSITORY/actions/workflows/scout.yml/runs?status=$s&per_page=1" --jq '.total_count')
  waiting=$((waiting + n))
done
if [ "$waiting" -gt 0 ]; then
  echo "a job-scout run is already waiting; it will merge the feed"
  exit 0
fi
gh workflow run scout.yml --repo "$GITHUB_REPOSITORY" --ref main -f local_only=true
echo "started a merge-only job-scout run"
