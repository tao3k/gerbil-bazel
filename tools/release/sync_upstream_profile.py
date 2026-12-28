#!/usr/bin/env python3
"""Synchronize tools/toolchain/profile.json with the latest upstream Gerbil + Gambit revisions."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
GITHUB_URL_RE = re.compile(r"^https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?$")


def parse_github_repo(upstream_url: str) -> str | None:
    match = GITHUB_URL_RE.fullmatch(upstream_url.strip())
    return match.group(1) if match else None


def resolve_branch_head(upstream_url: str, branch: str) -> str:
    ref = f"refs/heads/{branch}"
    result = subprocess.run(
        ["git", "ls-remote", "--heads", upstream_url, ref],
        text=True,
        capture_output=True,
    )
    if result.returncode != 0:
        raise ValueError(f"git ls-remote failed for {upstream_url} {ref}: {result.stderr.strip()}")
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if len(lines) != 1:
        raise ValueError(f"Expected exactly 1 head for {upstream_url} {ref}, got {len(lines)}")
    sha = lines[0].split()[0]
    if not HEX40_RE.fullmatch(sha):
        raise ValueError(f"Invalid branch head SHA: {sha!r}")
    return sha


def resolve_gambit_gitlink_via_gh(repo_slug: str, gerbil_rev: str) -> str | None:
    result = subprocess.run(
        [
            "gh",
            "api",
            f"repos/{repo_slug}/contents/src/gambit?ref={gerbil_rev}",
            "--jq",
            ".sha",
        ],
        text=True,
        capture_output=True,
    )
    if result.returncode != 0:
        return None
    sha = result.stdout.strip()
    return sha if HEX40_RE.fullmatch(sha) else None


def resolve_gambit_gitlink_via_git(upstream_url: str, gerbil_rev: str) -> str:
    with tempfile.TemporaryDirectory(prefix="gerbil-sync-") as tmp:
        subprocess.run(["git", "init", "-q", tmp], check=True)
        subprocess.run(["git", "-C", tmp, "remote", "add", "origin", upstream_url], check=True)
        fetch = subprocess.run(
            ["git", "-C", tmp, "fetch", "--depth=1", "origin", gerbil_rev],
            text=True,
            capture_output=True,
        )
        if fetch.returncode != 0:
            raise ValueError(
                f"git fetch failed for {upstream_url} {gerbil_rev}: {fetch.stderr.strip()}"
            )
        tree = subprocess.run(
            ["git", "-C", tmp, "ls-tree", "FETCH_HEAD", "src/gambit"],
            text=True,
            capture_output=True,
        )
        if tree.returncode != 0:
            raise ValueError(f"git ls-tree failed for src/gambit at {gerbil_rev}")
        parts = tree.stdout.strip().split()
        if len(parts) < 4 or parts[0] != "160000" or parts[1] != "commit":
            raise ValueError(f"src/gambit is not a gitlink submodule at {gerbil_rev}: {tree.stdout!r}")
        sha = parts[2]
        if not HEX40_RE.fullmatch(sha):
            raise ValueError(f"Invalid src/gambit gitlink SHA: {sha!r}")
        return sha


def resolve_gambit_gitlink(upstream_url: str, gerbil_rev: str) -> str:
    slug = parse_github_repo(upstream_url)
    if slug is not None:
        sha = resolve_gambit_gitlink_via_gh(slug, gerbil_rev)
        if sha is not None:
            return sha
    return resolve_gambit_gitlink_via_git(upstream_url, gerbil_rev)


def write_github_outputs(outputs: dict[str, str]) -> None:
    output_file = os.environ.get("GITHUB_OUTPUT")
    if not output_file:
        return
    with Path(output_file).open("a", encoding="utf-8") as handle:
        for key, value in outputs.items():
            handle.write(f"{key}={value}\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Sync tools/toolchain/profile.json with the latest upstream Gerbil production branch."
    )
    parser.add_argument(
        "--profile",
        type=Path,
        default=Path("tools/toolchain/profile.json"),
        help="Path to tools/toolchain/profile.json",
    )
    parser.add_argument(
        "--branch",
        default=None,
        help="Optional upstream branch override (defaults to profile.json branch)",
    )
    parser.add_argument(
        "--gerbil-rev",
        default=None,
        help="Optional explicit 40-hex Gerbil commit SHA instead of branch HEAD",
    )
    parser.add_argument(
        "--gambit-rev",
        default=None,
        help="Optional explicit 40-hex Gambit commit SHA instead of resolving src/gambit gitlink",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit non-zero if profile.json differs from upstream without writing",
    )
    args = parser.parse_args(argv)

    if not args.profile.is_file():
        raise ValueError(f"Profile file does not exist: {args.profile}")

    profile = json.loads(args.profile.read_text(encoding="utf-8"))
    upstream = profile.get("upstream")
    branch = args.branch or profile.get("branch")
    if not isinstance(upstream, str) or not upstream:
        raise ValueError("profile.json missing upstream URL")
    if not isinstance(branch, str) or not branch:
        raise ValueError("profile.json missing branch name")

    if args.gerbil_rev:
        gerbil_rev = args.gerbil_rev.strip()
        if not HEX40_RE.fullmatch(gerbil_rev):
            raise ValueError(f"Invalid --gerbil-rev (expected 40 lowercase hex chars): {gerbil_rev!r}")
    else:
        gerbil_rev = resolve_branch_head(upstream, branch)

    if args.gambit_rev:
        gambit_rev = args.gambit_rev.strip()
        if not HEX40_RE.fullmatch(gambit_rev):
            raise ValueError(f"Invalid --gambit-rev (expected 40 lowercase hex chars): {gambit_rev!r}")
    else:
        gambit_rev = resolve_gambit_gitlink(upstream, gerbil_rev)

    changed = (
        profile.get("branch") != branch
        or profile.get("gerbilRevision") != gerbil_rev
        or profile.get("gambitRevision") != gambit_rev
    )

    write_github_outputs(
        {
            "changed": "true" if changed else "false",
            "branch": branch,
            "gerbil_revision": gerbil_rev,
            "gambit_revision": gambit_rev,
        }
    )

    if not changed:
        print(f"UPSTREAM-PROFILE-UP-TO-DATE {branch} {gerbil_rev[:7]} {gambit_rev[:7]}")
        return 0

    if args.check:
        print(
            f"UPSTREAM-PROFILE-DRIFT {branch} {profile.get('gerbilRevision', '')[:7]}->{gerbil_rev[:7]} "
            f"{profile.get('gambitRevision', '')[:7]}->{gambit_rev[:7]}",
            file=sys.stderr,
        )
        return 1

    profile["branch"] = branch
    profile["gerbilRevision"] = gerbil_rev
    profile["gambitRevision"] = gambit_rev
    args.profile.write_text(json.dumps(profile, indent=2) + "\n", encoding="utf-8")
    print(f"UPSTREAM-PROFILE-UPDATED {branch} {gerbil_rev[:7]} {gambit_rev[:7]}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1)
