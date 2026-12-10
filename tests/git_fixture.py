"""Shared helpers for Git fixtures and cross-process locks."""

import os
import subprocess


def lock_file(handle):
    """Use an OS-owned lock so a test can observe another process exiting."""
    if os.name == "nt":
        import msvcrt
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


def make_repo(path, files=None, next_files=None):
    def git(*args, data=None):
        subprocess.run(["git", *args], cwd=path, input=data, capture_output=True, check=True)

    git("init", "-q", "-b", "main")
    history = bytearray()
    for branch, changes in (("main", files or {}), ("next", next_files)):
        if changes is None:
            continue
        history.extend(f"commit refs/heads/{branch}\n".encode())
        history.extend(b"committer Fixture <fixture@example.org> 1234567890 +0000\ndata 4\ntest\n")
        if branch == "next":
            history.extend(b"from refs/heads/main\n")
        for name, value in changes.items():
            data = value.encode()
            history.extend(f"M 100644 inline {name}\ndata {len(data)}\n".encode() + data + b"\n")
        history.extend(b"\n")
    git("fast-import", "--quiet", data=history)
    git("reset", "--hard", "HEAD")
