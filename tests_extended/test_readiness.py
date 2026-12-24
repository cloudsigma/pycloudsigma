import unittest

from cloudsigma.readiness import (
    ReadinessTimeout, TerminalStateError, wait_until,
)


class FakeTime:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def clock(self):
        return self.now

    def sleep(self, delay):
        self.sleeps.append(delay)
        self.now += delay


class ReadinessTests(unittest.TestCase):
    def test_bounded_success_after_transition(self):
        timer = FakeTime()
        states = iter(("starting", "starting", "running"))
        result = wait_until(lambda: next(states), lambda state: state == "running",
                            timeout=5, interval=1, max_attempts=4,
                            clock=timer.clock, sleep=timer.sleep)
        self.assertEqual(result, "running")
        self.assertEqual(timer.sleeps, [1, 1])

    def test_terminal_state_is_explicit(self):
        with self.assertRaises(TerminalStateError) as caught:
            wait_until(lambda: {"state": "failed", "detail": "private"},
                       lambda x: x["state"] == "done",
                       terminal=lambda x: x["state"] == "failed")
        self.assertEqual(caught.exception.attempts, 1)
        self.assertNotIn("private", str(caught.exception))

    def test_timeout_message_does_not_disclose_observation(self):
        timer = FakeTime()
        with self.assertRaises(ReadinessTimeout) as caught:
            wait_until(lambda: {"state": "pending", "token": "secret-value"},
                       lambda x: False, timeout=1, interval=0.4,
                       max_attempts=9, clock=timer.clock, sleep=timer.sleep)
        self.assertEqual(caught.exception.attempts, 3)
        self.assertNotIn("secret-value", str(caught.exception))
        self.assertAlmostEqual(timer.now, 1)

    def test_attempt_limit_is_independent_of_clock(self):
        calls = []
        with self.assertRaises(ReadinessTimeout) as caught:
            wait_until(lambda: calls.append(1) or False, bool, timeout=100,
                       interval=0.1, max_attempts=2,
                       clock=lambda: 0.0, sleep=lambda delay: None)
        self.assertEqual(len(calls), 2)
        self.assertEqual(caught.exception.attempts, 2)

    def test_fetch_error_propagates_without_suppression(self):
        marker = RuntimeError("upstream")
        with self.assertRaises(RuntimeError) as caught:
            wait_until(lambda: (_ for _ in ()).throw(marker), bool)
        self.assertIs(caught.exception, marker)

    def test_ready_checked_before_terminal(self):
        self.assertEqual(wait_until(lambda: "done", lambda x: x == "done",
                                    terminal=lambda x: True), "done")

    def test_late_reply_is_evaluated_without_another_read(self):
        for status in ("running", "stopped", "starting"):
            with self.subTest(status=status):
                timer = FakeTime()

                def fetch():
                    timer.now += 3
                    return {"status": status}

                def poll():
                    return wait_until(fetch, lambda obj: obj["status"] == "running",
                                      terminal=lambda obj: obj["status"] == "stopped",
                                      timeout=2, clock=timer.clock, sleep=timer.sleep)

                if status == "running":
                    self.assertEqual(poll(), {"status": status})
                else:
                    error = TerminalStateError if status == "stopped" else ReadinessTimeout
                    with self.assertRaises(error) as caught:
                        poll()
                    self.assertEqual(caught.exception.attempts, 1)
                self.assertEqual(timer.now, 3)
                self.assertEqual(timer.sleeps, [])

    def test_invalid_bounds(self):
        for kwargs in ({"timeout": 0}, {"timeout": float("nan")},
                       {"interval": -1}, {"interval": True},
                       {"max_attempts": 0}, {"max_attempts": 1.5}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                wait_until(lambda: None, lambda _: False, **kwargs)

    def test_noncallable_predicates(self):
        with self.assertRaises(TypeError):
            wait_until(lambda: None, None)


if __name__ == "__main__":
    unittest.main()
