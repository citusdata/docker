from __future__ import annotations

import io
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import Optional

from scripts import warn_version_rollback

BASE_PKG_VERSIONS = {19: "19.0", 18: "18.7", 17: "17.12"}


def run_git(repo_dir: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args], cwd=repo_dir, check=True, capture_output=True, text=True
    )


def dockerfile_for(version: str, revision: int = 1) -> str:
    return (
        "FROM postgres:18.7\n"
        f"ARG VERSION={version}\n"
        f"ENV CITUS_VERSION=${{VERSION}}.citus-{revision}\n"
    )


def pkgvars_for(versions: dict[int, str]) -> str:
    return "".join(
        f"postgres_{major}_version={version}\n"
        for major, version in sorted(versions.items(), reverse=True)
    )


class WarnVersionRollbackTest(unittest.TestCase):
    def create_pr_repo(
        self,
        base_dockerfile: str,
        base_pkgvars: str,
        head_dockerfile: str,
        head_pkgvars: str,
    ) -> tuple[Path, Path]:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name)
        repo = root / "work"
        repo.mkdir()
        run_git(repo, "init", "-b", "master")
        run_git(repo, "config", "user.name", "Test User")
        run_git(repo, "config", "user.email", "test@example.com")

        (repo / "Dockerfile").write_text(base_dockerfile, encoding="utf-8")
        (repo / "pkgvars").write_text(base_pkgvars, encoding="utf-8")
        run_git(repo, "add", "Dockerfile", "pkgvars")
        run_git(repo, "commit", "-m", "Base release")
        run_git(repo, "checkout", "-b", "pr-branch")

        (repo / "Dockerfile").write_text(head_dockerfile, encoding="utf-8")
        (repo / "pkgvars").write_text(head_pkgvars, encoding="utf-8")
        return repo, root / "step_summary.md"

    def test_rollback_warning_scenarios(self) -> None:
        base_df = dockerfile_for("15.1.0", 2)
        base_pg = pkgvars_for(BASE_PKG_VERSIONS)
        cases: list[tuple[str, str, str, str, str, Optional[str], bool]] = [
            ("no change", base_df, base_pg, base_df, base_pg, None, False),
            (
                "Citus version backwards",
                dockerfile_for("15.1.0", 1),
                base_pg,
                dockerfile_for("15.0.0", 2),
                base_pg,
                "15.1.0 -> 15.0.0",
                True,
            ),
            (
                "package revision backwards on the same version",
                dockerfile_for("15.0.0", 2),
                base_pg,
                dockerfile_for("15.0.0", 1),
                base_pg,
                "citus-2 -> citus-1",
                True,
            ),
            (
                "PostgreSQL minor backwards",
                base_df,
                base_pg,
                base_df,
                pkgvars_for({19: "19.0", 18: "18.7", 17: "17.9"}),
                "17.12 -> 17.9",
                True,
            ),
            (
                "new PostgreSQL major added",
                base_df,
                base_pg,
                base_df,
                pkgvars_for({20: "20.0", 19: "19.0", 18: "18.7", 17: "17.12"}),
                None,
                False,
            ),
            (
                "unparseable value",
                base_df,
                base_pg,
                "FROM postgres:18.7\nARG VERSION=not-a-version\n",
                base_pg,
                "Could not compare",
                False,
            ),
        ]

        for name, b_df, b_pg, h_df, h_pg, expected_warning, expect_summary in cases:
            with self.subTest(name=name):
                repo, summary_file = self.create_pr_repo(b_df, b_pg, h_df, h_pg)
                stdout = io.StringIO()
                with redirect_stdout(stdout):
                    exit_code = warn_version_rollback.main(
                        [
                            "--repo-dir",
                            str(repo),
                            "--base-ref",
                            "master",
                            "--step-summary",
                            str(summary_file),
                        ]
                    )

                self.assertEqual(exit_code, 0)
                output = stdout.getvalue()
                if expected_warning is None:
                    self.assertNotIn("::warning::", output)
                else:
                    self.assertIn("::warning::", output)
                    self.assertIn(expected_warning, output)

                if expect_summary:
                    summary = summary_file.read_text(encoding="utf-8")
                    self.assertIn(expected_warning, summary)
                else:
                    self.assertFalse(summary_file.exists())


if __name__ == "__main__":
    unittest.main()
