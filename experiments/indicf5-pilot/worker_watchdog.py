"""Independent idle-progress watchdog; this is not a total runtime limit."""

import time
import subprocess


def wait_for_worker(
    process, marker, timeout_seconds, *, clock=time.time, sleep=time.sleep
):
    started = clock()
    while process.poll() is None:
        activity = marker.stat().st_mtime if marker.exists() else started
        if clock() - activity > timeout_seconds:
            process.terminate()
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
            raise TimeoutError(
                "Training made no measurable progress within the configured interval"
            )
        sleep(5)
    return process.returncode
