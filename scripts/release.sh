#!/usr/bin/env bash
# Cut a rig release in two steps, both from an up-to-date main (see RELEASE.md). main only takes changes through
# pull requests, so the release commit goes through one too, and the tag goes on main after it merges.
#
#   scripts/release.sh 0.2.0 [--pr]         # 1. on a new release-v0.2.0 branch: bump VERSION, roll the CHANGELOG
#                                           #    [Unreleased] section into [0.2.0] - <today>, commit "Release v0.2.0";
#                                           #    --pr pushes the branch and opens the pull request
#   scripts/release.sh 0.2.0 --tag [--push] # 2. once that PR has merged: tag main's head v0.2.0 (annotated);
#                                           #    --push pushes the tag, which starts .github/workflows/release.yml
#   scripts/release.sh 0.2.0 [--tag] --dry-run
#   RELEASE_VERSION=0.2.0 scripts/release.sh  # version via env
#
# Step 1 needs a clean tree, main checked out and not behind the remote's, and something under [Unreleased].
# Step 2 needs main checked out and equal to the remote's, VERSION and CHANGELOG already at the version, and a
# successful manual HIL run (`gh workflow run hil.yml`, RELEASE.md step 2) on a main commit that differs from the one
# being tagged only in docs, *.md and VERSION: the release's full validation. --skip-hil-check tags without one (say
# why in the release notes).
#
# --remote may be repeated (or RELEASE_REMOTE set to a space/comma-separated list) to push the tag to more than one
# remote, e.g. GitHub and a Gitea mirror: scripts/release.sh 0.2.0 --tag --push --remote origin --remote gitea. The
# first one is where main is checked and the pull request goes.
set -euo pipefail

usage() { sed -n '2,23p' "$0" | sed 's/^# \{0,1\}//'; }

mode=prepare
pr=false
push=false
dry_run=false
skip_hil=false
release_branch="${RELEASE_BRANCH:-main}"
version="${RELEASE_VERSION:-}"
# RELEASE_REMOTE may hold several remotes, space- or comma-separated.
remotes=()
[[ -n "${RELEASE_REMOTE:-}" ]] && read -r -a remotes <<< "${RELEASE_REMOTE//,/ }"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --pr) pr=true; shift ;;
    --tag) mode=tag; shift ;;
    --push) push=true; shift ;;
    --dry-run) dry_run=true; shift ;;
    --skip-hil-check) skip_hil=true; shift ;;
    --remote) remotes+=("${2:?--remote needs a value}"); shift 2 ;;
    --remote=*) remotes+=("${1#*=}"); shift ;;
    -h|--help) usage; exit 0 ;;
    -*) echo "unknown option: $1" >&2; usage >&2; exit 1 ;;
    *) version="$1"; shift ;;
  esac
done

[[ -n "$version" ]] || { echo "error: no version (arg or RELEASE_VERSION)" >&2; usage >&2; exit 1; }
if ! [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$ ]]; then
  echo "error: '$version' is not MAJOR.MINOR.PATCH[-prerelease]" >&2; exit 1
fi
[[ $mode == tag ]] && $pr && { echo "error: --pr is for step 1, not with --tag" >&2; exit 1; }
[[ $mode == prepare ]] && $push && { echo "error: --push is for step 2 (--tag); step 1 uses --pr" >&2; exit 1; }

cd "$(git rev-parse --show-toplevel)"
tag="v$version"
work_branch="release-$tag"

if [[ ${#remotes[@]} -eq 0 ]]; then
  remote="$(git rev-parse --abbrev-ref --symbolic-full-name '@{u}' 2>/dev/null | cut -d/ -f1 || true)"
  [[ -n "$remote" ]] || { grep -qx origin <<< "$(git remote)" && remote=origin; }
  [[ -n "$remote" ]] || { [[ "$(git remote | wc -l | tr -d ' ')" == 1 ]] && remote="$(git remote)"; }
  [[ -n "$remote" ]] && remotes=("$remote")
fi
if [[ ${#remotes[@]} -eq 0 ]]; then
  echo "error: no usable remote; pass --remote NAME. Have:" >&2; git remote -v >&2; exit 1
fi
for remote in "${remotes[@]}"; do
  grep -qx "$remote" <<< "$(git remote)" || {
    echo "error: unknown remote '$remote'. Have:" >&2; git remote -v >&2; exit 1
  }
done
remote="${remotes[0]}"

git rev-parse -q --verify "refs/tags/$tag" >/dev/null && { echo "error: tag $tag already exists here" >&2; exit 1; }
if git ls-remote --exit-code --tags "$remote" "refs/tags/$tag" >/dev/null 2>&1; then
  echo "error: tag $tag already exists on $remote" >&2; exit 1
fi
if [[ -n "$(git status --porcelain)" ]]; then
  echo "error: working tree not clean:" >&2; git status --short >&2; exit 1
fi
branch="$(git rev-parse --abbrev-ref HEAD)"
if [[ "$branch" != "$release_branch" ]]; then
  echo "error: on '$branch', not '$release_branch': both steps start from an up-to-date $release_branch" >&2; exit 1
fi
git fetch -q "$remote" "$release_branch" || { echo "error: couldn't fetch $remote/$release_branch" >&2; exit 1; }
behind="$(git rev-list --count "HEAD..FETCH_HEAD")"
ahead="$(git rev-list --count "FETCH_HEAD..HEAD")"
if [[ "$behind" -gt 0 ]]; then
  echo "error: $release_branch is $behind commit(s) behind $remote/$release_branch -- pull first" >&2; exit 1
fi
if [[ "$ahead" -gt 0 ]]; then
  echo "error: $release_branch is $ahead commit(s) ahead of $remote/$release_branch: those go to main by pull" \
    "request, not with a release" >&2
  exit 1
fi

if [[ $mode == prepare ]]; then
  if ! grep -q '^## \[Unreleased\]' CHANGELOG.md; then
    echo "error: CHANGELOG.md has no '## [Unreleased]' section" >&2; exit 1
  fi
  # require at least one bullet under [Unreleased]
  if ! awk '/^## \[Unreleased\]/{u=1;next} /^## \[/{u=0} u&&/^[-*] /{f=1} END{exit !f}' CHANGELOG.md; then
    echo "error: [Unreleased] is empty -- nothing to release" >&2; exit 1
  fi
  git rev-parse -q --verify "refs/heads/$work_branch" >/dev/null \
    && { echo "error: branch $work_branch already exists" >&2; exit 1; }

  current="$(cat VERSION)"
  today="$(date -u +%Y-%m-%d)"
  echo "Current: $current   New: $version   Branch: $work_branch   Remote: $remote"
  if $dry_run; then
    echo "(dry run) would: branch $work_branch, write VERSION, roll CHANGELOG [Unreleased] -> [$version] - $today," \
      "commit \"Release $tag\"$($pr && echo ', push it and open the pull request')"
    exit 0
  fi

  git switch -q -c "$work_branch"
  printf '%s\n' "$version" > VERSION
  python3 - "$version" "$today" <<'PY'
import re, sys
version, today = sys.argv[1], sys.argv[2]
t = open("CHANGELOG.md").read()
t = t.replace("## [Unreleased]\n",
              f"## [Unreleased]\n\n## [{version}] — {today}\n", 1)
# refresh link refs at the foot of the file
t = re.sub(r"\[Unreleased\]: .*/compare/.*\.\.\.HEAD",
           f"[Unreleased]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/compare/v{version}...HEAD\n"
           f"[{version}]: https://github.com/LeeNX/ESP32-BLE-Gamepad-HIL/releases/tag/v{version}",
           t, count=1)
open("CHANGELOG.md", "w").write(t)
PY
  git add VERSION CHANGELOG.md
  git commit -q -m "Release $tag"
  echo "Committed \"Release $tag\" on $work_branch."

  if $pr; then
    git push -q -u "$remote" "$work_branch"
    notes="$(awk -v v="$version" '$0 ~ "^## \\[" v "\\]"{f=1;next} /^## \[/{f=0} f' CHANGELOG.md)"
    gh pr create --base "$release_branch" --head "$work_branch" --title "Release $tag" --body "$(cat <<EOF
Release $tag: VERSION and the CHANGELOG's [$version] section. Merge with a merge commit, then tag main:
\`scripts/release.sh $version --tag --push\` (RELEASE.md step 4).
$notes
EOF
)"
  else
    echo "Next: git push -u $remote $work_branch, open a pull request to $release_branch, merge it, then"
    echo "      git switch $release_branch && git pull && scripts/release.sh $version --tag --push"
  fi
  exit 0
fi

# --- step 2: tag main once the release pull request has merged ------------------------------------------------
got="$(cat VERSION)"
[[ "$got" == "$version" ]] || {
  echo "error: VERSION is $got, not $version: merge the release pull request (step 1) first" >&2; exit 1
}
grep -q "^## \[$version\]" CHANGELOG.md || { echo "error: CHANGELOG.md has no [$version] section" >&2; exit 1; }
head_sha="$(git rev-parse HEAD)"

if $skip_hil; then
  echo "warning: --skip-hil-check: tagging $tag without a full HIL run behind it" >&2
else
  command -v gh >/dev/null || { echo "error: the HIL check needs gh (or --skip-hil-check)" >&2; exit 1; }
  # Manual HIL runs on main, newest first: the newest successful one whose commit is in this history and differs from
  # HEAD only in what HIL itself ignores (docs) plus VERSION.
  found=""
  while IFS=' ' read -r sha url; do
    [[ -n "$sha" ]] || continue
    git merge-base --is-ancestor "$sha" HEAD 2>/dev/null || continue
    if [[ -z "$(git diff --name-only "$sha" HEAD -- . ':(exclude)VERSION' ':(exclude)*.md' ':(exclude)docs/**')" ]]; then
      found="$sha $url"
      break
    fi
  done < <(gh run list --workflow hil.yml --branch "$release_branch" --event workflow_dispatch --status success \
    --limit 30 --json headSha,url --jq '.[] | "\(.headSha) \(.url)"')
  if [[ -z "$found" ]]; then
    {
      echo "error: no successful manual HIL run on $release_branch covers $(git rev-parse --short HEAD): run the full"
      echo "       validation (RELEASE.md step 2) and wait for it, or pass --skip-hil-check"
    } >&2
    exit 1
  fi
  echo "HIL: ${found#* } (at ${found:0:8}) -- check it was the full validation (every profile, bench, full matrix)"
fi

if $dry_run; then
  echo "(dry run) would: tag $(git rev-parse --short HEAD) $tag$($push && echo " and push it to ${remotes[*]}")"
  exit 0
fi
git tag -a "$tag" -m "$tag" "$head_sha"
echo "Tagged $(git rev-parse --short HEAD) $tag."
if $push; then
  for r in "${remotes[@]}"; do
    git push -q "$r" "$tag"
    echo "Pushed $tag to $r."
  done
  echo "release.yml will build + publish."
else
  for r in "${remotes[@]}"; do echo "Next: git push $r $tag"; done
fi
