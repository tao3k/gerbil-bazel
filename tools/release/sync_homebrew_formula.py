#!/usr/bin/env python3
"""Synchronize homebrew/Formula/gerbil-scheme@0.19.rb from a Darwin release receipt."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys


HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
TIMESTAMP_RE = re.compile(r"^[0-9]{14}$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

URL_RE = re.compile(r'^(  url ")([^"]+)(")$', re.MULTILINE)
VERSION_RE = re.compile(r'^(  version ")([^"]+)(")$', re.MULTILINE)
SHA256_RE = re.compile(r'^(  sha256 ")([0-9a-f]{64})(")$', re.MULTILINE)
ASSERT_REV_RE = re.compile(
    r'^(    assert_match ")([0-9a-f]{7,40})(", shell_output\("#\{bin\}/gxi -v 2>&1"\))$',
    re.MULTILINE,
)


def resolve_receipt_path(receipt: Path | None, release_dir: Path | None) -> Path:
    if (receipt is None) == (release_dir is None):
        raise ValueError("Specify exactly one of --receipt or --release-dir")
    if receipt is not None:
        if not receipt.is_file():
            raise ValueError(f"Receipt file does not exist: {receipt}")
        return receipt
    assert release_dir is not None
    if not release_dir.is_dir():
        raise ValueError(f"Release directory does not exist: {release_dir}")
    candidates = sorted(release_dir.glob("*.json"))
    if len(candidates) != 1:
        raise ValueError(
            f"Expected exactly one release receipt JSON in {release_dir}, found {len(candidates)}"
        )
    return candidates[0]


def validate_darwin_receipt(data: dict) -> dict[str, str]:
    if data.get("platform") != "darwin-aarch64":
        raise ValueError(
            f"Homebrew formula sync requires platform 'darwin-aarch64', got {data.get('platform')!r}"
        )
    if data.get("multipleVms") is not True or data.get("multipleThreadedVms") is not True:
        raise ValueError("Darwin receipt must declare multipleVms=true and multipleThreadedVms=true")

    tag = data.get("releaseTag")
    sha256 = data.get("archiveSha256")
    source_rev = data.get("sourceRevision")
    patchset = data.get("patchsetHash")

    if not isinstance(tag, str) or not tag.startswith("gerbil-v0.19-") or "darwin-aarch64" not in tag:
        raise ValueError(f"Invalid Darwin releaseTag: {tag!r}")
    if not isinstance(sha256, str) or not HEX64_RE.fullmatch(sha256):
        raise ValueError(f"Invalid archiveSha256: {sha256!r}")
    if not isinstance(source_rev, str) or not HEX40_RE.fullmatch(source_rev):
        raise ValueError(f"Invalid sourceRevision: {source_rev!r}")
    if not isinstance(patchset, str) or not HEX64_RE.fullmatch(patchset):
        raise ValueError(f"Invalid patchsetHash: {patchset!r}")

    patch_short = patchset[:12]
    if source_rev not in tag:
        raise ValueError(f"releaseTag {tag!r} does not contain sourceRevision {source_rev!r}")
    if f"patch{patch_short}" not in tag:
        raise ValueError(f"releaseTag {tag!r} does not contain patch{patch_short}")

    return {
        "tag": tag,
        "sha256": sha256,
        "short_rev": source_rev[:7],
        "patch_short": patch_short,
    }


def match_unique(pattern: re.Pattern[str], text: str, label: str) -> re.Match[str]:
    matches = list(pattern.finditer(text))
    if len(matches) != 1:
        raise ValueError(f"Expected exactly 1 {label} line in formula, found {len(matches)}")
    return matches[0]


def replace_unique(pattern: re.Pattern[str], text: str, new_value: str, label: str) -> str:
    match_unique(pattern, text, label)
    return pattern.sub(lambda m: f"{m.group(1)}{new_value}{m.group(3)}", text, count=1)


def sync_formula_text(
    formula_text: str,
    receipt_data: dict,
    repository: str,
    timestamp: str | None = None,
) -> tuple[str, bool, str, str]:
    if not REPO_RE.fullmatch(repository):
        raise ValueError(f"Invalid repository slug: {repository!r}")
    info = validate_darwin_receipt(receipt_data)
    expected_url = (
        f"https://github.com/{repository}/releases/download/"
        f"{info['tag']}/{info['tag']}.tar.gz"
    )
    expected_suffix = f".{info['short_rev']}.patch{info['patch_short']}"

    cur_url = match_unique(URL_RE, formula_text, "url").group(2)
    cur_version = match_unique(VERSION_RE, formula_text, "version").group(2)
    cur_sha256 = match_unique(SHA256_RE, formula_text, "sha256").group(2)
    cur_assert = match_unique(ASSERT_REV_RE, formula_text, "assert_match").group(2)

    if (
        cur_url == expected_url
        and cur_sha256 == info["sha256"]
        and cur_assert == info["short_rev"]
        and cur_version.startswith("0.19.")
        and cur_version.endswith(expected_suffix)
    ):
        return formula_text, False, info["tag"], cur_version

    ts = timestamp or datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    if not TIMESTAMP_RE.fullmatch(ts):
        raise ValueError(f"Invalid UTC timestamp (expected 14 digits YYYYMMDDHHMMSS): {ts!r}")
    new_version = f"0.19.{ts}{expected_suffix}"

    updated = replace_unique(URL_RE, formula_text, expected_url, "url")
    updated = replace_unique(VERSION_RE, updated, new_version, "version")
    updated = replace_unique(SHA256_RE, updated, info["sha256"], "sha256")
    updated = replace_unique(ASSERT_REV_RE, updated, info["short_rev"], "assert_match")
    return updated, True, info["tag"], new_version


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Sync homebrew/Formula/gerbil-scheme@0.19.rb from a Darwin release receipt."
    )
    parser.add_argument("--receipt", type=Path, help="Path to a Darwin release receipt JSON file")
    parser.add_argument(
        "--release-dir",
        type=Path,
        help="Directory containing a single packaged Darwin release receipt JSON",
    )
    parser.add_argument(
        "--formula",
        type=Path,
        default=Path("homebrew/Formula/gerbil-scheme@0.19.rb"),
        help="Path to the Homebrew v0.19 formula file",
    )
    parser.add_argument(
        "--repository",
        default=os.environ.get("GITHUB_REPOSITORY", "tao3k/gerbil-bazel"),
        help="GitHub owner/repo hosting the immutable Darwin release archive",
    )
    parser.add_argument(
        "--timestamp",
        default=None,
        help="Optional explicit 14-digit UTC timestamp (YYYYMMDDHHMMSS) for version ordering",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify the formula already matches the receipt without modifying it",
    )
    args = parser.parse_args(argv)

    receipt_path = resolve_receipt_path(args.receipt, args.release_dir)
    if not args.formula.is_file():
        raise ValueError(f"Formula file does not exist: {args.formula}")

    receipt_data = json.loads(receipt_path.read_text(encoding="utf-8"))
    original_text = args.formula.read_text(encoding="utf-8")
    updated_text, changed, tag, version = sync_formula_text(
        original_text,
        receipt_data,
        repository=args.repository,
        timestamp=args.timestamp,
    )

    if not changed:
        print(f"HOMEBREW-FORMULA-UP-TO-DATE {tag} {version}")
        return 0

    if args.check:
        print(f"HOMEBREW-FORMULA-DRIFT {tag} -> {version}", file=sys.stderr)
        return 1

    args.formula.write_text(updated_text, encoding="utf-8")
    print(f"HOMEBREW-FORMULA-UPDATED {tag} {version}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1)
