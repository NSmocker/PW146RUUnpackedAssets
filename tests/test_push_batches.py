"""Integration checks using disposable local Git repositories; never contact GitHub."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "push_batches.py"


class BatchUploadTests(unittest.TestCase):
    def setUp(self):
        self.temp_root = Path(os.environ.get("BATCH_TEST_TMPDIR", tempfile.gettempdir())).resolve()
        self.root = Path(tempfile.mkdtemp(prefix="pw-batch-test-", dir=self.temp_root)).resolve()
        self.addCleanup(self.clean_temporary_tree)
        self.work = self.root / "work"
        self.remote = self.root / "remote.git"
        self.env = os.environ.copy()
        self.env.update({
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_AUTHOR_NAME": "Batch test",
            "GIT_AUTHOR_EMAIL": "batch@example.invalid",
            "GIT_COMMITTER_NAME": "Batch test",
            "GIT_COMMITTER_EMAIL": "batch@example.invalid",
        })
        for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
            self.env.pop(key, None)
        self.command("git", "init", "--bare", "--initial-branch=main", str(self.remote))
        self.command("git", "init", "--initial-branch=main", str(self.work))
        (self.work / "modify.txt").write_text("before\n")
        (self.work / "delete.txt").write_text("delete me\n")
        self.git("add", ".")
        self.git("commit", "-m", "Initial")
        self.git("remote", "add", "origin", str(self.remote))
        self.git("push", "-u", "origin", "main")
        self.initial = self.git("rev-parse", "HEAD").stdout.strip()
        hook = self.remote / "hooks" / "post-receive"
        hook.write_text('#!/bin/sh\nwhile read old new ref; do\n  printf "%s\\n" "$new" >> "$GIT_DIR/pushes.log"\ndone\n', newline="\n")
        hook.chmod(0o755)

    def clean_temporary_tree(self):
        # Only remove the exact temporary tree created by this test.
        resolved = self.root.resolve()
        assert resolved.parent == self.temp_root and resolved.name.startswith("pw-batch-test-")
        def writable_retry(function, path, error):
            os.chmod(path, 0o700)
            function(path)
        shutil.rmtree(resolved, onerror=writable_retry)

    def command(self, *args, check=True):
        result = subprocess.run(args, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if check and result.returncode:
            self.fail(f"Command failed: {args!r}\n{result.stdout!r}\n{result.stderr!r}")
        return result

    def git(self, *args):
        return self.command("git", "-C", str(self.work), *args)

    def run_script(self, *args, check=True):
        return self.command(sys.executable, str(SCRIPT), "--repo", str(self.work), *args, check=check)

    def test_1001_changes_pushed_in_three_batches(self):
        (self.work / "modify.txt").write_text("after\n")
        (self.work / "delete.txt").unlink()
        for number in range(996):
            (self.work / f"asset-{number:04}.txt").write_text(str(number))
        for name in ("space name.txt", "[literal].txt", "текст-中文.txt"):
            (self.work / name).write_text("content\n", encoding="utf-8")
        before = (self.work / ".git" / "index").read_bytes()
        preview = self.run_script("--dry-run")
        self.assertIn(b"1001 changed file paths; 3 batches", preview.stdout)
        self.assertEqual(before, (self.work / ".git" / "index").read_bytes())
        self.assertFalse((self.remote / "pushes.log").exists())
        self.run_script()
        pushed = (self.remote / "pushes.log").read_text().splitlines()
        self.assertEqual(len(pushed), 3)
        sizes = [len(self.git("diff-tree", "--no-commit-id", "--name-only", "--no-renames", "-r", "-z", oid).stdout.split(b"\0")) - 1 for oid in pushed]
        self.assertEqual(sizes, [500, 500, 1])
        self.assertEqual(self.git("status", "--porcelain").stdout, b"")
        self.assertEqual(self.git("rev-parse", "HEAD").stdout, self.command("git", "--git-dir", str(self.remote), "rev-parse", "main").stdout)

    def test_failed_push_stops_and_rerun_resumes(self):
        for number in range(3):
            (self.work / f"new-{number}.txt").write_text("new\n")
        hook = self.remote / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n", newline="\n")
        hook.chmod(0o755)
        failed = self.run_script("--batch-size", "2", check=False)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn(b"Push failed", failed.stderr)
        self.assertEqual(self.git("rev-list", "--count", "origin/main..HEAD").stdout.strip(), b"1")
        self.assertEqual(len(self.git("ls-files", "--others", "--exclude-standard", "-z").stdout.split(b"\0")) - 1, 1)
        hook.unlink()
        resumed = self.run_script("--batch-size", "2")
        self.assertIn(b"Retrying the previous batch", resumed.stdout)
        self.assertEqual(len((self.remote / "pushes.log").read_text().splitlines()), 2)
        self.assertEqual(self.git("status", "--porcelain").stdout, b"")

    def test_staged_changes_are_preserved(self):
        (self.work / "modify.txt").write_text("staged\n")
        self.git("add", "modify.txt")
        before = self.git("diff", "--cached", "--binary").stdout
        failed = self.run_script(check=False)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn(b"staged changes", failed.stderr)
        self.assertEqual(before, self.git("diff", "--cached", "--binary").stdout)
        self.assertEqual(self.initial, self.git("rev-parse", "HEAD").stdout.strip())

    def test_remote_changes_stop_before_staging(self):
        other = self.root / "other"
        self.command("git", "clone", str(self.remote), str(other))
        (other / "remote.txt").write_text("remote change\n")
        for args in (("add", "."), ("commit", "-m", "Remote change"), ("push",)):
            self.command("git", "-C", str(other), *args)
        (self.work / "local.txt").write_text("local change\n")
        failed = self.run_script(check=False)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn(b"Local HEAD differs", failed.stderr)
        self.assertEqual(self.initial, self.git("rev-parse", "HEAD").stdout.strip())
        self.assertEqual(self.git("diff", "--cached", "--name-only").stdout, b"")

    def test_oversized_file_stops_before_committing(self):
        with (self.work / "large.bin").open("wb") as stream:
            stream.truncate(100 * 1024 * 1024 + 1)
        failed = self.run_script(check=False)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn(b"100 MiB limit", failed.stderr)
        self.assertEqual(self.initial, self.git("rev-parse", "HEAD").stdout.strip())
        self.assertFalse((self.remote / "pushes.log").exists())


if __name__ == "__main__":
    unittest.main()
