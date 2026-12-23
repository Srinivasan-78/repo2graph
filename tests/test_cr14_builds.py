"""An interrupted build leaves no parse worker behind."""

import os
import signal
import subprocess
import sys
import time

from repo2graph import parsepool

_SCRIPT = """
import os, sys, time
from repo2graph import parsepool

def wait(folder):
    open(os.path.join(folder, str(os.getpid())), "w").close()
    time.sleep(45)

if __name__ == "__main__":
    parsepool.supervised_map(wait, [sys.argv[1]] * 2, 2, 0, parsepool.claim_slot)
"""


def test_killed_build_leaves_no_worker(tmp_path):
    script, started = tmp_path / "build.py", tmp_path / "started"
    script.write_text(_SCRIPT, encoding="utf8")
    started.mkdir()
    build = subprocess.Popen(
        [sys.executable, str(script), str(started)], stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    try:
        deadline = time.monotonic() + 30
        while not any(started.iterdir()) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert any(started.iterdir()), "no worker started"
        build.kill()
        # The workers hold the build's stderr: it only closes once they have exited.
        # They sleep for 45 s, so ending sooner means they noticed the kill.
        build.communicate(timeout=20)
    except subprocess.TimeoutExpired:
        for worker in started.iterdir():
            os.kill(int(worker.name), signal.SIGTERM)  # the failure must not leak them
        raise
    finally:
        build.kill()


def test_no_watcher_outside_a_worker():
    parsepool._exit_with_parent()  # in the parent itself: nothing to watch, nothing to exit
