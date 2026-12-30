#!/usr/bin/env bash
# Succeeds only when everything between two refs is an automated update of packages, so it may go to
# main without anyone looking at it. Whatever else waits on dev needs a pull request.
# Usage: only-automated-updates.sh <main> <dev>
set -euo pipefail

base="$1"
head="$2"
bot='ml-engineering-pipeline[bot]@users.noreply.github.com'

refuse() {
  echo "Not only automated updates: $1"
  exit 1
}

[ "$(git rev-list --count "$base..$head")" -gt 0 ] || refuse 'there is nothing new'

# A merge brings the work of a pull request.
merges="$(git rev-list --merges "$base..$head")"
[ -z "$merges" ] || refuse 'there is a merged pull request'

while IFS= read -r commit; do
  # One read per field: a subject can hold any character.
  author="$(git show -s --format=%ae "$commit")"
  subject="$(git show -s --format=%s "$commit")"
  [ "$author" = "$bot" ] || refuse "commit ${commit:0:8} is not made by the pipeline"
  if [ "$subject" != 'chore: update dependencies (automated)' ] &&
    [[ ! "$subject" =~ ^chore:\ bump\ patch\ version\ to\ [0-9.]+(\ \[skip\ ci\])?$ ]]; then
    refuse "commit ${commit:0:8} is something else"
  fi
  # Author and subject are only text; the files show what it does.
  files="$(git diff-tree --root --no-commit-id --name-only -r "$commit")"
  while IFS= read -r file; do
    case "$file" in
      '' | Cargo.toml | Cargo.lock | Dockerfile | rust-toolchain.toml) ;;
      .github/workflows/ci.yml | .github/workflows/deploy.yml | .github/workflows/dependency-updates.yml) ;;
      *) refuse "commit ${commit:0:8} changes another file" ;;
    esac
  done <<<"$files"
done < <(git rev-list "$base..$head")

echo 'Only automated updates.'
