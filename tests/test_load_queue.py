"""Queue behaviour while the machine is saturated, and once it recovers.

Usage: test_load_queue.py <root>
"""

import multiprocessing
import os
import sys
import tempfile
import threading
import time

os.environ["CLIPVAULT_STUDIO_DATA"] = tempfile.mkdtemp()
sys.path.insert(0, sys.argv[1])

from studio import config, jobs, load  # noqa: E402

# Memory headroom on the test machine is not under test here; processor load is.
load.MIN_FREE_RAM_GB = 0.0
# Fix the concurrency ceiling so the result does not depend on the host's cores.
config.JOB_WORKERS = 8

failures = []


def record(label, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + label + (f"   {detail}" if detail else ""))
    if not condition:
        failures.append(label)


def burn_cpu(deadline):
    while time.time() < deadline:
        sum(number * number for number in range(20000))


# The monitor has to report plausible live readings before any load is applied.
load.start()
time.sleep(2.5)
idle_state = load.state()
record("monitor reads the processor", 0 <= idle_state["cpu"] <= 100, str(idle_state))
record(
    "monitor reads free memory and disk",
    idle_state["ram_free_gb"] > 0.1 and idle_state["disk_free_gb"] > 0.1,
)

if __name__ == "__main__":
    burn_until = time.time() + 22
    burners = [
        multiprocessing.Process(target=burn_cpu, args=(burn_until,))
        for _ in range(os.cpu_count() or 4)
    ]
    for burner in burners:
        burner.start()
    time.sleep(18)
    loaded_state = load.state()
    record(
        "it sees a fully loaded processor",
        loaded_state["cpu"] > 80 and loaded_state["busy"],
        str(loaded_state),
    )
    for burner in burners:
        burner.join()

    recovery_started = time.time()
    while load.busy() and time.time() - recovery_started < 15:
        time.sleep(0.2)
    record(
        "it sees the load end within seconds",
        not load.busy(),
        f"{time.time() - recovery_started:.1f}s after the work stopped: {load.state()}",
    )

    # Four separate owners queue one job each while the server is forced busy.
    queue = jobs._FairQueue()
    started = []
    release_workers = threading.Event()

    def consume():
        while True:
            queued_item = queue.get()
            started.append((queued_item[1], time.time()))
            release_workers.wait()
            queue.done()

    load._force = True
    for owner in "abcd":
        queue.put(("job", "job-" + owner, None), user=owner)
    for _ in range(4):
        threading.Thread(target=consume, daemon=True).start()
    time.sleep(8)
    record(
        "server full: one video runs, the rest wait",
        len(started) == 1 and queue.held,
        f"started {len(started)}",
    )
    record(
        "waiting people are told their place",
        queue.ahead() == {"job-b": 0, "job-c": 1, "job-d": 2},
        str(queue.ahead()),
    )

    freed_at = time.time()
    load._force = False
    time.sleep(2.2)
    record(
        "server frees up: the next video starts at once",
        len(started) == 2,
        f"{started[1][1] - freed_at:.1f}s after it freed up"
        if len(started) > 1
        else f"started {len(started)}",
    )
    time.sleep(14)
    record(
        "the rest follow a few seconds apart, not all at once",
        len(started) == 4,
        f"gaps {[round(later[1] - earlier[1], 1) for earlier, later in zip(started, started[1:])]}",
    )
    release_workers.set()
    time.sleep(1.5)
    record("line is empty and nothing is held", queue.running == 0 and not queue.turn)
    print("\n%d failed" % len(failures) if failures else "\nALL PASSED")
