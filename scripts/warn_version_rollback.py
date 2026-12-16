from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Optional

from tools.packaging_automation.common_validations import parse_citus_source_tag
from tools.packaging_automation.docker_release_policy import parse_dockerfile_release

POSTGRES_KEY_PATTERN = re.compile(r"^postgres_[1-9]\d*_version$", re.ASCII)
POSTGRES_MINOR_PATTERN = re.compile(r"^(\d+)\.(\d+)$", re.ASCII)


def read_file_at_ref(repo_dir: Path, ref: str, path: str) -> str:
    result = subprocess.run(
        ["git", "show", f"{ref}:{path}"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


def parse_postgres_minor(raw: str) -> Optional[tuple[int, int]]:
    match = POSTGRES_MINOR_PATTERN.fullmatch(raw)
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))


def parse_pkgvars(text: str) -> dict[str, str]:
    versions: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = (part.strip() for part in stripped.split("=", 1))
        if POSTGRES_KEY_PATTERN.fullmatch(key):
            versions[key] = value
    return versions


def find_citus_rollbacks(base_dockerfile: str, head_dockerfile: str) -> list[str]:
    base_version, base_revision = parse_dockerfile_release(base_dockerfile)
    head_version, head_revision = parse_dockerfile_release(head_dockerfile)

    base_parsed = parse_citus_source_tag(f"v{base_version}")
    head_parsed = parse_citus_source_tag(f"v{head_version}")
    base_key = (base_parsed.release_tuple, base_parsed.prerelease is None)
    head_key = (head_parsed.release_tuple, head_parsed.prerelease is None)

    if head_key < base_key:
        return [
            f"Dockerfile Citus version moved backwards: {base_version} -> {head_version}"
        ]
    if head_parsed.version == base_parsed.version and head_revision < base_revision:
        return [
            f"Dockerfile package revision moved backwards for Citus {head_version}: "
            f"citus-{base_revision} -> citus-{head_revision}"
        ]
    return []


def find_postgres_rollbacks(base_pkgvars: str, head_pkgvars: str) -> list[str]:
    base = parse_pkgvars(base_pkgvars)
    head = parse_pkgvars(head_pkgvars)
    rollbacks: list[str] = []
    for key in sorted(head):
        if key not in base:
            continue
        base_ver = parse_postgres_minor(base[key])
        head_ver = parse_postgres_minor(head[key])
        if base_ver is not None and head_ver is not None and head_ver < base_ver:
            rollbacks.append(
                f"pkgvars {key} moved backwards: {base[key]} -> {head[key]}"
            )
    return rollbacks


def find_version_rollbacks(repo_dir: Path, base_ref: str) -> list[str]:
    base_dockerfile = read_file_at_ref(repo_dir, base_ref, "Dockerfile")
    head_dockerfile = (repo_dir / "Dockerfile").read_text(encoding="utf-8")
    base_pkgvars = read_file_at_ref(repo_dir, base_ref, "pkgvars")
    head_pkgvars = (repo_dir / "pkgvars").read_text(encoding="utf-8")
    return [
        *find_citus_rollbacks(base_dockerfile, head_dockerfile),
        *find_postgres_rollbacks(base_pkgvars, head_pkgvars),
    ]


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Warn when a PR moves Dockerfile or pkgvars versions backwards."
    )
    parser.add_argument("--repo-dir", default=".")
    parser.add_argument("--base-ref", required=True)
    parser.add_argument(
        "--step-summary",
        default=os.environ.get("GITHUB_STEP_SUMMARY", ""),
    )
    args = parser.parse_args(argv)

    try:
        rollbacks = find_version_rollbacks(Path(args.repo_dir), args.base_ref)
        messages = [f"This PR looks like a rollback: {item}." for item in rollbacks]
        for message in messages:
            print(f"::warning::{message}")
        if messages and args.step_summary:
            with Path(args.step_summary).open("a", encoding="utf-8") as handle:
                for message in messages:
                    handle.write(f"- Warning: {message}\n")
    except subprocess.CalledProcessError as exc:
        detail = " ".join(((exc.stderr or "").strip() or str(exc)).splitlines())
        print(f"::warning::Could not compare release versions: {detail}")
    except (OSError, ValueError) as exc:
        detail = " ".join(str(exc).splitlines())
        print(f"::warning::Could not compare release versions: {detail}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
