from __future__ import annotations

import io
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Optional
from unittest import mock

from scripts import tag_release


def run_git(repo_dir: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo_dir,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def run_git_bare(bare_repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "--git-dir", str(bare_repo), *args],
        cwd=bare_repo.parent,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def dockerfile_for(version: str, revision: int = 1) -> str:
    return (
        "FROM postgres:18.7\n"
        f"ARG VERSION={version}\n"
        f"ENV CITUS_VERSION=${{VERSION}}.citus-{revision}\n"
    )


def commit_file(repo_dir: Path, filename: str, content: str, message: str) -> str:
    (repo_dir / filename).write_text(content, encoding="utf-8")
    run_git(repo_dir, "add", filename)
    run_git(repo_dir, "commit", "-m", message)
    return run_git(repo_dir, "rev-parse", "HEAD")


def create_annotated_tag(repo_dir: Path, tag_name: str, commit_sha: str) -> None:
    run_git(repo_dir, "tag", "-a", tag_name, commit_sha, "-m", f"Release {tag_name}")


def read_github_output(output_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in output_path.read_text(encoding="utf-8").splitlines():
        key, value = line.split("=", 1)
        values[key] = value
    return values


class TagReleaseTest(unittest.TestCase):
    def create_repo(self) -> tuple[Path, Path, Path]:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name)
        origin = root / "origin.git"
        repo = root / "work"
        output_file = root / "github_output.txt"
        run_git(root, "init", "--bare", str(origin))
        run_git(root, "clone", str(origin), str(repo))
        run_git(repo, "config", "user.name", "Test User")
        run_git(repo, "config", "user.email", "test@example.com")
        return origin, repo, output_file

    def run_cli(
        self,
        repo: Path,
        commit_sha: str,
        output_file: Path,
        *,
        remote_head: str,
        drift_result: bool = False,
        drift_error: Optional[Exception] = None,
    ) -> tuple[int, str, str, mock.Mock]:
        if output_file.exists():
            output_file.unlink()
        stdout = io.StringIO()
        stderr = io.StringIO()
        drift_kwargs = (
            {"side_effect": drift_error}
            if drift_error is not None
            else {"return_value": drift_result}
        )
        patch_remote = mock.patch.object(
            tag_release, "resolve_remote_branch_head", return_value=remote_head
        )
        patch_drift = mock.patch.object(
            tag_release, "find_versioned_tag_drift", **drift_kwargs
        )
        with patch_remote, patch_drift as mock_drift:
            with redirect_stdout(stdout), redirect_stderr(stderr):
                exit_code = tag_release.main(
                    [
                        "--repo-dir",
                        str(repo),
                        "--commit-sha",
                        commit_sha,
                        "--github-output",
                        str(output_file),
                    ]
                )
        return exit_code, stdout.getvalue(), stderr.getvalue(), mock_drift

    def test_new_release_creates_annotated_tag_and_publishes(self) -> None:
        origin, repo, output_file = self.create_repo()
        commit_file(repo, "Dockerfile", dockerfile_for("15.0.0"), "Release Citus 15.0.0")
        commit_sha = commit_file(
            repo, "Dockerfile", dockerfile_for("15.1.0"), "Bump Citus to 15.1.0"
        )
        run_git(repo, "push", "origin", "HEAD")

        exit_code, _, stderr, mock_drift = self.run_cli(
            repo, commit_sha, output_file, remote_head=commit_sha, drift_result=True
        )

        self.assertEqual(exit_code, 0, stderr)
        self.assertEqual(
            read_github_output(output_file),
            {"should_publish": "true", "tag_name": "v15.1.0"},
        )
        mock_drift.assert_called_once_with(repo, "v15.1.0")
        tag_type = run_git_bare(origin, "cat-file", "-t", "refs/tags/v15.1.0")
        tagged_commit = run_git_bare(origin, "rev-parse", "refs/tags/v15.1.0^{commit}")
        self.assertEqual(tag_type, "tag")
        self.assertEqual(tagged_commit, commit_sha)

    def test_stale_commit_skips_tagging_and_versioned_publish(self) -> None:
        origin, repo, output_file = self.create_repo()
        stale_commit = commit_file(
            repo, "Dockerfile", dockerfile_for("15.1.0"), "Bump Citus to 15.1.0"
        )
        newer_tip = commit_file(
            repo, "Dockerfile", dockerfile_for("15.2.0"), "Bump Citus to 15.2.0"
        )
        run_git(repo, "push", "origin", "HEAD")
        run_git(repo, "checkout", stale_commit)

        exit_code, stdout, stderr, mock_drift = self.run_cli(
            repo, stale_commit, output_file, remote_head=newer_tip, drift_result=True
        )

        self.assertEqual(exit_code, 0, stderr)
        self.assertIn("Warning:", stdout)
        self.assertEqual(
            read_github_output(output_file),
            {"should_publish": "false", "tag_name": ""},
        )
        mock_drift.assert_not_called()
        self.assertEqual(run_git_bare(origin, "tag", "--list"), "")

    def test_lost_repackage_publishes_without_moving_existing_tag(self) -> None:
        origin, repo, output_file = self.create_repo()
        first_commit = commit_file(
            repo, "Dockerfile", dockerfile_for("15.1.0", 1), "Release Citus 15.1.0 citus-1"
        )
        create_annotated_tag(repo, "v15.1.0", first_commit)
        run_git(repo, "push", "origin", "HEAD", "refs/tags/v15.1.0")

        commit_file(
            repo, "Dockerfile", dockerfile_for("15.1.0", 2), "Bump Citus 15.1.0 to citus-2"
        )
        followup_commit = commit_file(
            repo, "README.md", "Docs update after failed repackage\n", "Update README"
        )
        run_git(repo, "push", "origin", "HEAD")

        exit_code, _, stderr, mock_drift = self.run_cli(
            repo, followup_commit, output_file, remote_head=followup_commit, drift_result=True
        )

        self.assertEqual(exit_code, 0, stderr)
        self.assertEqual(
            read_github_output(output_file),
            {"should_publish": "true", "tag_name": "v15.1.0"},
        )
        mock_drift.assert_called_once_with(repo, "v15.1.0")
        tagged_commit = run_git_bare(origin, "rev-parse", "refs/tags/v15.1.0^{commit}")
        self.assertEqual(tagged_commit, first_commit)

    def test_rollback_with_floating_tag_drift_publishes_without_moving_tag(self) -> None:
        origin, repo, output_file = self.create_repo()
        release_commit = commit_file(
            repo, "Dockerfile", dockerfile_for("15.1.0"), "Release Citus 15.1.0"
        )
        create_annotated_tag(repo, "v15.1.0", release_commit)
        newer_commit = commit_file(
            repo, "Dockerfile", dockerfile_for("15.1.1"), "Release Citus 15.1.1"
        )
        create_annotated_tag(repo, "v15.1.1", newer_commit)
        rollback_commit = commit_file(
            repo, "Dockerfile", dockerfile_for("15.1.0"), "Roll back to Citus 15.1.0"
        )
        run_git(repo, "push", "origin", "HEAD", "refs/tags/v15.1.0", "refs/tags/v15.1.1")

        # Docker Hub still has 15.1.1 on :15 and :15.1, so drift is True.
        exit_code, _, stderr, mock_drift = self.run_cli(
            repo, rollback_commit, output_file, remote_head=rollback_commit, drift_result=True
        )

        self.assertEqual(exit_code, 0, stderr)
        self.assertEqual(
            read_github_output(output_file),
            {"should_publish": "true", "tag_name": "v15.1.0"},
        )
        mock_drift.assert_called_once_with(repo, "v15.1.0")
        tagged_commit = run_git_bare(origin, "rev-parse", "refs/tags/v15.1.0^{commit}")
        self.assertEqual(tagged_commit, release_commit)

    def test_matching_docker_hub_skips_versioned_publish(self) -> None:
        origin, repo, output_file = self.create_repo()
        first_commit = commit_file(
            repo, "Dockerfile", dockerfile_for("15.1.0"), "Release Citus 15.1.0"
        )
        create_annotated_tag(repo, "v15.1.0", first_commit)
        docs_commit = commit_file(repo, "README.md", "Docs update\n", "Update README")
        run_git(repo, "push", "origin", "HEAD", "refs/tags/v15.1.0")

        exit_code, _, stderr, mock_drift = self.run_cli(
            repo, docs_commit, output_file, remote_head=docs_commit, drift_result=False
        )

        self.assertEqual(exit_code, 0, stderr)
        self.assertEqual(
            read_github_output(output_file),
            {"should_publish": "false", "tag_name": ""},
        )
        mock_drift.assert_called_once_with(repo, "v15.1.0")
        tagged_commit = run_git_bare(origin, "rev-parse", "refs/tags/v15.1.0^{commit}")
        self.assertEqual(tagged_commit, first_commit)

    def test_tag_outside_master_fails_only_when_images_need_publishing(self) -> None:
        origin, repo, output_file = self.create_repo()
        commit_file(repo, "Dockerfile", dockerfile_for("15.0.0"), "Release Citus 15.0.0")
        run_git(repo, "checkout", "-b", "side-branch")
        side_commit = commit_file(
            repo, "Dockerfile", dockerfile_for("15.1.0"), "Bump Citus on a side branch"
        )
        create_annotated_tag(repo, "v15.1.0", side_commit)
        run_git(repo, "checkout", "-")
        master_commit = commit_file(
            repo, "Dockerfile", dockerfile_for("15.1.0"), "Bump Citus to 15.1.0"
        )
        run_git(repo, "push", "origin", "HEAD", "refs/tags/v15.1.0")

        exit_code, _, stderr, _ = self.run_cli(
            repo, master_commit, output_file, remote_head=master_commit, drift_result=False
        )
        self.assertEqual(exit_code, 0, stderr)
        self.assertEqual(
            read_github_output(output_file),
            {"should_publish": "false", "tag_name": ""},
        )

        exit_code, _, stderr, _ = self.run_cli(
            repo, master_commit, output_file, remote_head=master_commit, drift_result=True
        )
        self.assertNotEqual(exit_code, 0)
        self.assertIn(f"Tag v15.1.0 points to {side_commit}", stderr)
        self.assertIn("not on master", stderr)
        self.assertFalse(output_file.exists())
        tagged_commit = run_git_bare(origin, "rev-parse", "refs/tags/v15.1.0^{commit}")
        self.assertEqual(tagged_commit, side_commit)

    def test_prerelease_version_skips_tagging_and_versioned_publish(self) -> None:
        for prerelease_version in ("15.1.0_beta1", "15.1.0-rc1"):
            with self.subTest(version=prerelease_version):
                origin, repo, output_file = self.create_repo()
                commit_sha = commit_file(
                    repo,
                    "Dockerfile",
                    dockerfile_for(prerelease_version),
                    f"Prepare Citus {prerelease_version}",
                )
                run_git(repo, "push", "origin", "HEAD")

                exit_code, _, stderr, mock_drift = self.run_cli(
                    repo, commit_sha, output_file, remote_head=commit_sha, drift_result=True
                )

                self.assertEqual(exit_code, 0, stderr)
                self.assertEqual(
                    read_github_output(output_file),
                    {"should_publish": "false", "tag_name": ""},
                )
                mock_drift.assert_not_called()
                self.assertEqual(run_git_bare(origin, "tag", "--list"), "")

    def test_docker_hub_error_exits_nonzero_without_creating_tag(self) -> None:
        origin, repo, output_file = self.create_repo()
        commit_sha = commit_file(
            repo, "Dockerfile", dockerfile_for("15.1.0"), "Bump Citus to 15.1.0"
        )
        run_git(repo, "push", "origin", "HEAD")

        exit_code, _, stderr, mock_drift = self.run_cli(
            repo,
            commit_sha,
            output_file,
            remote_head=commit_sha,
            drift_error=RuntimeError("Failed to inspect published image: 429 Too Many Requests"),
        )

        self.assertNotEqual(exit_code, 0)
        self.assertIn("429 Too Many Requests", stderr)
        mock_drift.assert_called_once_with(repo, "v15.1.0")
        self.assertFalse(output_file.exists())
        self.assertEqual(run_git_bare(origin, "tag", "--list"), "")

    def test_missing_arg_version_fails_without_tagging(self) -> None:
        origin, repo, output_file = self.create_repo()
        commit_sha = commit_file(
            repo,
            "Dockerfile",
            "FROM postgres:18.7\nENV CITUS_VERSION=${VERSION}.citus-1\n",
            "Dockerfile without ARG VERSION",
        )
        run_git(repo, "push", "origin", "HEAD")

        exit_code, _, stderr, mock_drift = self.run_cli(
            repo, commit_sha, output_file, remote_head=commit_sha, drift_result=True
        )

        self.assertNotEqual(exit_code, 0)
        self.assertIn("ARG VERSION", stderr)
        mock_drift.assert_not_called()
        self.assertFalse(output_file.exists())
        self.assertEqual(run_git_bare(origin, "tag", "--list"), "")


if __name__ == "__main__":
    unittest.main()
