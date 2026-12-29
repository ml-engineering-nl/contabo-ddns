#!/usr/bin/env python3
"""Print the release-note sections that GitHub's generated notes leave out.

Compares a release with the previous one in the same channel (stable or beta)
and lists commits without a pull request, Rust crates, the Rust toolchain,
container images, and builder packages.

Usage: release-notes.py <tag> <commit>
       release-notes.py --previous <tag>
"""

import re
import subprocess
import sys
import tomllib

TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)(?:-beta\.(\d+))?$")
# Already covered by the sections below, or only bookkeeping.
SKIPPED_COMMITS = re.compile(
    r"^chore: (bump patch version to |update dependencies \(automated(, major)?\)$)"
)
# Squash and merge commits both end in the pull request number.
PULL_REQUEST = re.compile(r"\(#\d+\)$")
PROMOTION = "chore: promote dev to main"


def git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def show(ref, path):
    """File content at ref, or an empty string when the file does not exist there."""
    if not git("ls-tree", "--name-only", ref, "--", path).strip():
        return ""
    return git("show", f"{ref}:{path}")


def tag_key(tag):
    match = TAG.match(tag)
    return tuple(int(part or 0) for part in match.groups()) if match else None


def previous_tag(tag):
    """Newest older tag in the same channel, so stable follows stable and beta follows beta."""
    current = tag_key(tag)
    if current is None:
        raise SystemExit(f"unexpected release tag: {tag}")
    older = [
        other
        for other in git("tag", "--list", "v*").split()
        if tag_key(other) and ("-" in other) == ("-" in tag) and tag_key(other) < current
    ]
    return max(older, key=tag_key, default=None)


def version_key(version):
    return [(0, int(p), "") if p.isdigit() else (1, 0, p) for p in re.split(r"[.+-]", version)]


def compatible(version):
    """Cargo's semver-compatible range: 1.x, 0.23.x."""
    parts = version.split(".")
    return tuple(parts[:2]) if parts[0] == "0" else tuple(parts[:1])


def crates(ref):
    """Registry crates in Cargo.lock. One crate can be locked at several versions."""
    found = {}
    for package in tomllib.loads(show(ref, "Cargo.lock")).get("package", []):
        if "source" in package:
            found.setdefault(package["name"], set()).add(package["version"])
    return found


def direct_crates(ref):
    names = set()

    def collect(table):
        for kind in ("dependencies", "dev-dependencies", "build-dependencies"):
            for name, spec in table.get(kind, {}).items():
                names.add(spec.get("package", name) if isinstance(spec, dict) else name)

    manifest = tomllib.loads(show(ref, "Cargo.toml"))
    collect(manifest)
    for target in manifest.get("target", {}).values():
        collect(target)
    return names


def version_changes(old, new):
    """Pair old and new versions of one crate. None marks an added or removed version."""
    gone = sorted(old - new, key=version_key)
    added = sorted(new - old, key=version_key)
    pairs = []
    for before in list(gone):
        after = next((v for v in added if compatible(v) == compatible(before)), None)
        if after:
            pairs.append((before, after))
            gone.remove(before)
            added.remove(after)
    while gone and added:
        pairs.append((gone.pop(0), added.pop(0)))
    return pairs + [(v, None) for v in gone] + [(None, v) for v in added]


def crate_rows(old_ref, new_ref):
    old, new = crates(old_ref), crates(new_ref)
    direct = direct_crates(old_ref) | direct_crates(new_ref)
    rows = {True: [], False: []}
    for name in sorted(old.keys() | new.keys()):
        for before, after in version_changes(old.get(name, set()), new.get(name, set())):
            link = f"[{name}](https://crates.io/crates/{name}/{after or before})"
            rows[name in direct].append(
                (link, f"`{before}`" if before else "added", f"`{after}`" if after else "removed")
            )
    return rows[True], rows[False]


def toolchain(ref):
    return tomllib.loads(show(ref, "rust-toolchain.toml") or "").get("toolchain", {}).get("channel")


def images(ref):
    """Base images as {repository: (tag, digest)}."""
    pattern = r"^FROM\s+(?:--\S+\s+)*([^\s:@]+):([^\s@]+)(?:@sha256:([0-9a-f]+))?"
    return {
        repo: (tag, digest)
        for repo, tag, digest in re.findall(pattern, show(ref, "Dockerfile"), re.MULTILINE)
    }


def apt_packages(ref):
    pattern = r"^\s+([a-z0-9][a-z0-9.+-]*)=(\S+)\s*\\?$"
    return dict(re.findall(pattern, show(ref, "Dockerfile"), re.MULTILINE))


def build_rows(old_ref, new_ref):
    rows = []

    def add(label, before, after):
        if before != after:
            rows.append((label, f"`{before}`" if before else "added", f"`{after}`" if after else "removed"))

    add("Rust toolchain", toolchain(old_ref), toolchain(new_ref))

    old, new = images(old_ref), images(new_ref)
    for repo in sorted(old.keys() | new.keys()):
        before, after = old.get(repo), new.get(repo)
        if before and after and before[0] == after[0]:
            # Same tag, rebuilt image: only the digest tells them apart.
            before, after = (f"{tag}@{digest[:12]}" if digest else tag for tag, digest in (before, after))
        else:
            before, after = before and before[0], after and after[0]
        add(f"Image `{repo}`", before, after)

    old, new = apt_packages(old_ref), apt_packages(new_ref)
    for name in sorted(old.keys() | new.keys()):
        add(f"Builder package `{name}`", old.get(name), new.get(name))
    return rows


def merged_commits(old_ref, new_ref):
    """Commits that arrived through a merged pull request."""
    found = set()
    for line in git("log", "--merges", "--format=%H %s", f"{old_ref}..{new_ref}").splitlines():
        sha, _, subject = line.partition(" ")
        # A promotion also carries commits that were pushed straight to dev.
        if PULL_REQUEST.search(subject) and not subject.startswith(PROMOTION):
            found.update(git("rev-list", f"{sha}^1..{sha}^2").split())
    return found


def commit_lines(old_ref, new_ref):
    # GitHub's generated notes already list pull requests.
    in_pull_request = merged_commits(old_ref, new_ref)
    lines = []
    for line in git("log", "--no-merges", "--format=%H %s", f"{old_ref}..{new_ref}").splitlines():
        sha, _, subject = line.partition(" ")
        if (
            sha not in in_pull_request
            and not SKIPPED_COMMITS.match(subject)
            and not PULL_REQUEST.search(subject)
        ):
            lines.append(f"- {subject} ({sha})")
    return lines


def table(header, rows):
    lines = [f"| {header} | From | To |", "| --- | --- | --- |"]
    return "\n".join(lines + [f"| {' | '.join(row)} |" for row in rows])


def notes(old_ref, new_ref):
    sections = []
    if commits := commit_lines(old_ref, new_ref):
        sections.append("## Commits\n\n" + "\n".join(commits))

    direct, indirect = crate_rows(old_ref, new_ref)
    if direct or indirect:
        parts = ["## Updated packages"]
        if direct:
            parts.append(table("Package", direct))
        if indirect:
            parts.append(
                f"<details>\n<summary>Indirect dependencies ({len(indirect)})</summary>\n\n"
                f"{table('Package', indirect)}\n\n</details>"
            )
        sections.append("\n\n".join(parts))

    if build := build_rows(old_ref, new_ref):
        sections.append("## Build and base images\n\n" + table("Component", build))
    return "\n\n".join(sections)


def main(args):
    if len(args) != 2:
        raise SystemExit(__doc__)
    if args[0] == "--previous":
        print(previous_tag(args[1]) or "")
        return
    tag, commit = args
    if previous := previous_tag(tag):
        print(notes(previous, commit))


if __name__ == "__main__":
    main(sys.argv[1:])
