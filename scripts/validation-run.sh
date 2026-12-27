#!/usr/bin/env bash
# The release's full HIL validation behind a commit: the newest successful hil.yml run on BRANCH (default main) whose
# `full validation` job passed, whose commit is in REF's history and differs from REF only in docs, *.md and
# VERSION (a code change after the validation means validating again). Prints "RUN_ID SHA URL" and exits 0.
#
# Only a run with the whole release set has that job pass: every target and board, every profile with --bench, the
# full observer matrix, the arm64 set, no test filter, the default library (hil.yml's plan decides; RELEASE.md). The
# Monday schedule and a push to main that changes VERSION run it; so can a dispatch with those inputs.
#
#   scripts/validation-run.sh [--fallback] [--branch main] [--repo OWNER/NAME] REF
#
#   --fallback  no run covers REF: print the newest full validation in REF's history anyway (exit 0), for a caller
#               that reports what changed since (release.yml's "Tested on" for a tag cut with --skip-hil-check).
#
# Exit 1: no such run. Exit 2: usage, or gh failed. Run from a checkout holding REF's history. Used by
# scripts/release.sh --tag and release.yml.
set -euo pipefail

usage() { sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'; }

fallback=false branch=main repo=${GITHUB_REPOSITORY:-}
while [[ $# -gt 0 ]]; do
  case $1 in
    --fallback) fallback=true; shift ;;
    --branch) branch=${2:?--branch needs a value}; shift 2 ;;
    --repo) repo=${2:?--repo needs a value}; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    -*) echo "error: unknown option $1" >&2; usage >&2; exit 2 ;;
    *) break ;;
  esac
done
[[ $# -eq 1 ]] || { usage >&2; exit 2; }
ref=$1
git rev-parse --verify -q "$ref^{commit}" >/dev/null || { echo "error: $ref isn't a commit here" >&2; exit 2; }
[[ -n "$repo" ]] || repo=$(gh repo view --json nameWithOwner -q .nameWithOwner) || exit 2

# A run whose `full validation` job passed (its latest attempt).
is_full() {
  local n
  n=$(gh api "repos/$repo/actions/runs/$1/jobs?per_page=100" \
    --jq '[.jobs[] | select(.name == "full validation" and .conclusion == "success")] | length') || return 1
  [[ "$n" -gt 0 ]]
}

# Newest first. Every push to main leaves a run (most reuse an earlier one and test nothing), hence the long list. The
# walk stops at the first run past a code change, so it looks up jobs only for runs that could cover REF -- except
# with --fallback, which may look up every run back to the newest full validation.
runs=$(gh run list -R "$repo" --workflow hil.yml --branch "$branch" --status success --limit 200 \
  --json databaseId,headSha,url --jq '.[] | "\(.databaseId) \(.headSha) \(.url)"') || exit 2

while read -r id sha url; do
  [[ -n "$id" ]] || continue
  git merge-base --is-ancestor "$sha" "$ref" 2>/dev/null || continue
  if [[ -z "$(git diff --name-only "$sha" "$ref" -- . ':(exclude)VERSION' ':(exclude)*.md' ':(exclude)docs/**')" ]]; then
    if is_full "$id"; then
      echo "$id $sha $url"
      exit 0
    fi
  elif ! $fallback; then
    exit 1  # code changed after this run's commit, so after every older one's too: none covers REF
  elif is_full "$id"; then
    echo "$id $sha $url"
    exit 0
  fi
done <<<"$runs"
exit 1
