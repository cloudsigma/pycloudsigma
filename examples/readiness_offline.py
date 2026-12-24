"""Runnable network-free examples for cloudsigma.readiness."""
from cloudsigma.readiness import ReadinessTimeout, wait_until


def bounded_success() -> str:
    states = iter(("starting", "starting", "running"))
    return wait_until(lambda: next(states), lambda status: status == "running",
                      timeout=5, interval=0.01, max_attempts=5)


def stopped_server_example() -> dict[str, str]:
    # Mirrors Server.get(uuid)'s documented status shape, without a network.
    reads = iter(({"status": "stopping"}, {"status": "stopped"}))
    return wait_until(lambda: next(reads), lambda obj: obj["status"] == "stopped",
                      timeout=2, interval=0.01, max_attempts=4)


def unmounted_drive_example() -> dict[str, str]:
    reads = iter(({"status": "mounted"}, {"status": "unmounted"}))
    return wait_until(lambda: next(reads), lambda obj: obj["status"] == "unmounted",
                      timeout=2, interval=0.01, max_attempts=4)


def ambiguous_action_reconciliation_example() -> tuple[dict[str, str], int]:
    """After a lost write reply, read state; never replay the write here."""
    action_calls = ["already-sent-once"]  # marker only; no action is invoked
    observations = iter(({"status": "running"},))
    current = wait_until(lambda: next(observations),
                         lambda obj: obj["status"] == "running",
                         timeout=1, interval=0.01, max_attempts=2)
    return current, len(action_calls)


def bounded_timeout_example() -> tuple[int, str]:
    try:
        wait_until(lambda: {"status": "pending", "detail": "do not disclose"},
                   lambda obj: obj["status"] == "running", timeout=0.03, interval=0.01,
                   max_attempts=10)
    except ReadinessTimeout as exc:
        return exc.attempts, str(exc)
    raise AssertionError("expected bounded timeout")


if __name__ == "__main__":
    assert bounded_success() == "running"
    assert stopped_server_example()["status"] == "stopped"
    assert unmounted_drive_example()["status"] == "unmounted"
    assert ambiguous_action_reconciliation_example() == ({"status": "running"}, 1)
    assert "do not disclose" not in bounded_timeout_example()[1]
    print("offline readiness examples passed")
