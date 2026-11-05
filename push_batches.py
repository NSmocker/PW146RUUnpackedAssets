#!/usr/bin/env python3
"""Commit and push working-tree changes in batches (500 file paths by default)."""

import argparse
import os
from pathlib import Path
import stat
import subprocess
import sys


MIB = 1024 * 1024
BATCH_MARKER = "Batch-Upload-Script: push_batches.py"


class BatchError(Exception):
    pass


def git(repo, *args, data=None, capture=True, check=True):
    result = subprocess.run(
        ["git", "-C", str(repo), "--literal-pathspecs", *args],
        input=data,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
    )
    if check and result.returncode:
        detail = (result.stderr or b"").decode("utf-8", errors="replace").strip()
        raise BatchError(f"git {args[0]} failed ({result.returncode}). {detail}")
    return result


def changed_paths(repo):
    # NUL-delimited bytes preserve Unicode, spaces, and literal pathspec characters.
    entries = git(
        repo, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames"
    ).stdout.split(b"\0")
    paths = []
    for entry in filter(None, entries):
        status, path = entry[:2], entry[3:]
        if status != b"??" and status[:1] != b" ":
            raise BatchError(
                "The index contains staged changes or conflicts. Commit or unstage "
                "them yourself before running this script; the index was left intact."
            )
        if status not in (b"??", b" M", b" D", b" T"):
            raise BatchError(f"Unsupported working-tree status: {entry!r}")
        paths.append(path)
    return paths


def make_batches(repo, paths, batch_size, max_bytes):
    batches, batch, size = [], [], 0
    for path in paths:
        # Git for Windows emits UTF-8 paths, independent of the console code page.
        local_path = repo / path.decode("utf-8", errors="surrogateescape")
        try:
            metadata = local_path.lstat()
        except FileNotFoundError:
            metadata = None
        if metadata is None:
            file_size = 0  # Tracked deletion.
        elif stat.S_ISLNK(metadata.st_mode):
            file_size = len(os.fsencode(os.readlink(local_path)))
        elif stat.S_ISREG(metadata.st_mode):
            file_size = metadata.st_size
        else:
            raise BatchError(f"Nested repositories/submodules are not supported: {local_path}")
        if file_size > 100 * MIB:
            raise BatchError(
                f"File exceeds GitHub's 100 MiB limit: {local_path}. "
                "This script is for ordinary Git files; handle large files separately."
            )
        if batch and (len(batch) >= batch_size or size + file_size > max_bytes):
            batches.append(batch)
            batch, size = [], 0
        batch.append(path)
        size += file_size
    if batch:
        batches.append(batch)
    return batches


def ensure_clean_index(repo):
    result = git(repo, "diff", "--cached", "--quiet", check=False)
    if result.returncode:
        raise BatchError("The index is not empty. Stopping without changing it.")


def push(repo, remote, branch):
    result = git(
        repo, "push", "--no-follow-tags", remote, f"HEAD:refs/heads/{branch}",
        capture=False, check=False,
    )
    if result.returncode:
        raise BatchError(
            "Push failed. The local commit was kept and no next batch was started. "
            "Fix the connection/access or reconcile remote changes, then run this "
            "script again. It can retry its own single unpushed batch commit."
        )


def sync_remote(repo, remote, branch):
    git(repo, "fetch", "--no-tags", remote, f"refs/heads/{branch}", capture=False)
    remote_head = git(repo, "rev-parse", "FETCH_HEAD").stdout.strip()
    head = git(repo, "rev-parse", "HEAD").stdout.strip()
    if head == remote_head:
        return
    parents = git(repo, "rev-list", "--parents", "-n", "1", "HEAD").stdout.split()
    message = git(repo, "log", "-1", "--format=%B").stdout.splitlines()
    # A failed push leaves exactly one of our commits above the fetched main branch.
    if parents[1:] == [remote_head] and BATCH_MARKER.encode() in message:
        print("Retrying the previous batch push...", flush=True)
        push(repo, remote, branch)
        return
    raise BatchError(
        f"Local HEAD differs from {remote}/{branch}. Reconcile or push your existing "
        "commits manually first. This script does not pull, rebase, or force-push."
    )


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return number


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--remote", default="origin")
    parser.add_argument("--branch", default="main")
    parser.add_argument("--batch-size", type=positive_int, default=500)
    parser.add_argument(
        "--max-batch-mib", type=positive_int, default=512,
        help="also split batches at this approximate working-file size (default: 512 MiB)",
    )
    parser.add_argument("--dry-run", action="store_true", help="preview locally; no staging, commits, fetch, or push")
    args = parser.parse_args(argv)
    # Avoid Git's optional index refresh during a read-only dry run.
    os.environ["GIT_OPTIONAL_LOCKS"] = "0"
    repo = Path(git(args.repo, "rev-parse", "--show-toplevel").stdout.decode("utf-8").rstrip("\r\n"))
    branch = git(repo, "symbolic-ref", "--quiet", "--short", "HEAD").stdout.decode("utf-8").strip()
    if branch != args.branch:
        raise BatchError(f"Switch to {args.branch!r} first; the current branch is {branch!r}.")
    for operation in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "sequencer"):
        state_path = git(repo, "rev-parse", "--git-path", operation).stdout.decode("utf-8").strip()
        if (repo / state_path).exists():
            raise BatchError(f"Finish the Git operation ({operation}) before running this script.")
    git(repo, "remote", "get-url", args.remote)
    paths = changed_paths(repo)
    batches = make_batches(repo, paths, args.batch_size, args.max_batch_mib * MIB)
    print(
        f"{len(paths)} changed file paths; {len(batches)} batches of up to "
        f"{args.batch_size} files -> {args.remote}/{args.branch}.", flush=True,
    )
    if args.dry_run:
        print("Dry run only. Remote state/authentication and commit hooks were not checked.")
        return 0
    ensure_clean_index(repo)
    # Also retry an interrupted final push when no working-tree changes remain.
    sync_remote(repo, args.remote, args.branch)
    for number, batch in enumerate(batches, 1):
        ensure_clean_index(repo)
        print(f"Batch {number}/{len(batches)}: staging {len(batch)} files...", flush=True)
        git(repo, "add", "-A", "--pathspec-from-file=-", "--pathspec-file-nul", data=b"\0".join(batch) + b"\0")
        staged = git(repo, "diff", "--cached", "--name-only", "--no-renames", "-z").stdout
        staged_paths = set(filter(None, staged.split(b"\0")))
        if not staged_paths.issubset(set(batch)):
            raise BatchError("Unexpected staged paths appeared. Inspect the index before continuing.")
        if not staged_paths:
            print("Batch no longer contains changes; skipping.")
            continue
        git(
            repo, "-c", "status.showUntrackedFiles=no", "commit", "--quiet",
            "-m", f"Upload batch {number}/{len(batches)}: {len(staged_paths)} files",
            "-m", BATCH_MARKER, capture=False,
        )
        push(repo, args.remote, args.branch)
    print("Done. All batches from the initial snapshot have been pushed.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (BatchError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print("Stopped. Inspect git status before resuming; staged files/local commits are preserved.", file=sys.stderr)
        sys.exit(130)
