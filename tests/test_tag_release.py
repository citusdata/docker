from __future__ import annotations

import io
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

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
        self, repo: Path, commit_sha: str, output_file: Path
    ) -> tuple[int, str, str]:
        if output_file.exists():
            output_file.unlink()
        stdout = io.StringIO()
        stderr = io.StringIO()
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
        return exit_code, stdout.getvalue(), stderr.getvalue()

    def assert_cli_outputs(
        self,
        repo: Path,
        commit_sha: str,
        output_file: Path,
        expected: dict[str, str],
    ) -> None:
        exit_code, _, stderr = self.run_cli(repo, commit_sha, output_file)
        self.assertEqual(exit_code, 0, stderr)
        self.assertEqual(read_github_output(output_file), expected)

    def test_release_commit_gets_annotated_tag_and_publishes(self) -> None:
        origin, repo, output_file = self.create_repo()
        commit_file(repo, "Dockerfile", dockerfile_for("15.0.0"), "Release Citus 15.0.0")
        commit_sha = commit_file(
            repo, "Dockerfile", dockerfile_for("15.1.0"), "Bump Citus to 15.1.0"
        )
        run_git(repo, "push", "origin", "HEAD")

        self.assert_cli_outputs(
            repo, commit_sha, output_file, {"should_publish": "true", "tag_name": "v15.1.0"}
        )
        tag_type = run_git_bare(origin, "cat-file", "-t", "refs/tags/v15.1.0")
        tagged_commit = run_git_bare(origin, "rev-parse", "refs/tags/v15.1.0^{commit}")
        self.assertEqual(tag_type, "tag")
        self.assertEqual(tagged_commit, commit_sha)

    def test_rerun_on_same_release_commit_still_publishes(self) -> None:
        for tag_kind, tag_args in (
            ("annotated", ("-a", "v15.1.0", "-m", "Release v15.1.0")),
            ("lightweight", ("v15.1.0",)),
        ):
            with self.subTest(tag_kind=tag_kind):
                _, repo, output_file = self.create_repo()
                commit_file(
                    repo, "Dockerfile", dockerfile_for("15.0.0"), "Release Citus 15.0.0"
                )
                commit_sha = commit_file(
                    repo, "Dockerfile", dockerfile_for("15.1.0"), "Bump Citus to 15.1.0"
                )
                run_git(repo, "push", "origin", "HEAD")
                run_git(repo, "tag", *tag_args)
                run_git(repo, "push", "origin", "refs/tags/v15.1.0")

                self.assert_cli_outputs(
                    repo,
                    commit_sha,
                    output_file,
                    {"should_publish": "true", "tag_name": "v15.1.0"},
                )

    def test_untagged_version_on_master_gets_tagged_on_unrelated_push(self) -> None:
        origin, repo, output_file = self.create_repo()
        commit_file(
            repo, "Dockerfile", dockerfile_for("15.0.0", 2), "Release Citus 15.0.0 citus-2"
        )
        catchup_commit = commit_file(
            repo, "README.md", "Unrelated docs change\n", "Update README"
        )
        run_git(repo, "push", "origin", "HEAD")

        self.assert_cli_outputs(
            repo,
            catchup_commit,
            output_file,
            {"should_publish": "true", "tag_name": "v15.0.0"},
        )
        tagged_commit = run_git_bare(origin, "rev-parse", "refs/tags/v15.0.0^{commit}")
        self.assertEqual(tagged_commit, catchup_commit)

        next_unrelated = commit_file(
            repo, "README.md", "Another docs change\n", "Update README again"
        )
        run_git(repo, "push", "origin", "HEAD")
        self.assert_cli_outputs(
            repo, next_unrelated, output_file, {"should_publish": "false", "tag_name": ""}
        )

    def test_failed_release_run_still_gets_tagged_on_followup_commit(self) -> None:
        origin, repo, output_file = self.create_repo()
        first_commit = commit_file(
            repo, "Dockerfile", dockerfile_for("15.0.0"), "Release Citus 15.0.0"
        )
        create_annotated_tag(repo, "v15.0.0", first_commit)
        commit_file(
            repo, "Dockerfile", dockerfile_for("15.1.0"), "Bump Citus to 15.1.0"
        )
        followup_commit = commit_file(
            repo, "README.md", "Fix typo after failed release run\n", "Fix typo"
        )
        run_git(repo, "push", "origin", "HEAD", "refs/tags/v15.0.0")

        self.assert_cli_outputs(
            repo,
            followup_commit,
            output_file,
            {"should_publish": "true", "tag_name": "v15.1.0"},
        )
        tagged_commit = run_git_bare(origin, "rev-parse", "refs/tags/v15.1.0^{commit}")
        self.assertEqual(tagged_commit, followup_commit)

        # Re-running the workflow on that follow-up commit still publishes versioned tags.
        self.assert_cli_outputs(
            repo,
            followup_commit,
            output_file,
            {"should_publish": "true", "tag_name": "v15.1.0"},
        )

    def test_non_release_commit_skips_tagging_and_versioned_publish(self) -> None:
        origin, repo, output_file = self.create_repo()
        first_commit = commit_file(
            repo, "Dockerfile", dockerfile_for("15.1.0"), "Bump Citus to 15.1.0"
        )
        create_annotated_tag(repo, "v15.1.0", first_commit)
        second_commit = commit_file(repo, "README.md", "Docs update\n", "Update README")
        run_git(repo, "push", "origin", "HEAD", "refs/tags/v15.1.0")

        self.assert_cli_outputs(
            repo, second_commit, output_file, {"should_publish": "false", "tag_name": ""}
        )
        tagged_commit = run_git_bare(origin, "rev-parse", "refs/tags/v15.1.0^{commit}")
        self.assertEqual(tagged_commit, first_commit)

    def test_repackaged_release_updates_version_tags_without_moving_git_tag(self) -> None:
        origin, repo, output_file = self.create_repo()
        first_commit = commit_file(
            repo, "Dockerfile", dockerfile_for("15.1.0", 1), "Release Citus 15.1.0 citus-1"
        )
        create_annotated_tag(repo, "v15.1.0", first_commit)
        run_git(repo, "push", "origin", "HEAD", "refs/tags/v15.1.0")

        repackaged_commit = commit_file(
            repo, "Dockerfile", dockerfile_for("15.1.0", 2), "Bump Citus 15.1.0 to citus-2"
        )
        run_git(repo, "push", "origin", "HEAD")

        self.assert_cli_outputs(
            repo,
            repackaged_commit,
            output_file,
            {"should_publish": "true", "tag_name": "v15.1.0"},
        )
        tagged_commit = run_git_bare(origin, "rev-parse", "refs/tags/v15.1.0^{commit}")
        self.assertEqual(tagged_commit, first_commit)

    def test_unrelated_push_after_repackaged_release_does_not_republish(self) -> None:
        origin, repo, output_file = self.create_repo()
        first_commit = commit_file(
            repo, "Dockerfile", dockerfile_for("15.1.0", 1), "Release Citus 15.1.0 citus-1"
        )
        create_annotated_tag(repo, "v15.1.0", first_commit)
        commit_file(
            repo, "Dockerfile", dockerfile_for("15.1.0", 2), "Bump Citus 15.1.0 to citus-2"
        )
        unrelated_commit = commit_file(
            repo, "README.md", "Docs update after repackage\n", "Update README"
        )
        run_git(repo, "push", "origin", "HEAD", "refs/tags/v15.1.0")

        self.assert_cli_outputs(
            repo, unrelated_commit, output_file, {"should_publish": "false", "tag_name": ""}
        )
        tagged_commit = run_git_bare(origin, "rev-parse", "refs/tags/v15.1.0^{commit}")
        self.assertEqual(tagged_commit, first_commit)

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

                self.assert_cli_outputs(
                    repo,
                    commit_sha,
                    output_file,
                    {"should_publish": "false", "tag_name": ""},
                )
                tags = run_git_bare(origin, "tag", "--list")
                self.assertEqual(tags, "")

    def test_missing_arg_version_fails_without_tagging(self) -> None:
        origin, repo, output_file = self.create_repo()
        commit_sha = commit_file(
            repo,
            "Dockerfile",
            "FROM postgres:18.7\nENV CITUS_VERSION=${VERSION}.citus-1\n",
            "Dockerfile without ARG VERSION",
        )
        run_git(repo, "push", "origin", "HEAD")

        exit_code, _, stderr = self.run_cli(repo, commit_sha, output_file)

        self.assertNotEqual(exit_code, 0)
        self.assertIn("ARG VERSION", stderr)
        self.assertFalse(output_file.exists())
        self.assertEqual(run_git_bare(origin, "tag", "--list"), "")


if __name__ == "__main__":
    unittest.main()
