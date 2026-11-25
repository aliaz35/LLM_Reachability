"""Supervise one Linux verifier task and reap nested timeout processes."""

import ctypes
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time


def kill(pid, process_group=False):
    try:
        (os.killpg if process_group else os.kill)(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def reap_adopted_children():
    children = Path(f"/proc/self/task/{os.getpid()}/children")
    # Nested GNU timeout invocations create process groups of their own.
    # When a parent exits, its surviving children are adopted by this guard.
    while True:
        pids = [int(pid) for pid in children.read_text().split()]
        if not pids:
            return
        for pid in pids:
            kill(pid)
        for pid in pids:
            try:
                os.waitpid(pid, 0)
            except ChildProcessError:
                pass


def main():
    metadata, seconds, *command = sys.argv[1:]
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), "Could not make verifier guard a subreaper")
    start = time.monotonic()
    with subprocess.Popen(command, start_new_session=True) as proc:
        timeout = False
        try:
            proc.wait(float(seconds))
        except subprocess.TimeoutExpired:
            timeout = True
            kill(proc.pid, process_group=True)
            proc.wait()
        elapsed = round(time.monotonic() - start, 3)
        reap_adopted_children()
    Path(metadata).write_text(json.dumps({
        "timeout": timeout, "return_code": proc.returncode, "elapsed": elapsed,
    }))


if __name__ == "__main__":
    main()
