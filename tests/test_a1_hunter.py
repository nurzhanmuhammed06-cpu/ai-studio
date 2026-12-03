"""The Oracle A1 hunter: in every zone it tries the sizes biggest first and takes the biggest that is free."""
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("oci_a1_retry", Path(__file__).resolve().parents[1] / "scripts" / "oci_a1_retry.py")
hunter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hunter)


class Err(Exception):
    def __init__(self, status, message=""):
        self.status, self.message = status, message


def test_ladder_and_error_kinds():
    assert hunter.ladder(4, 24) == [(4, 24), (3, 18), (2, 12), (1, 6)]
    assert hunter.ladder(4, 24, min_ocpus=2) == [(4, 24), (3, 18), (2, 12)]
    assert hunter.outcome(500, "Out of host capacity.") == "capacity"
    assert hunter.outcome(400, "Out of host capacity.") == "capacity"
    assert hunter.outcome(429, "") == "throttled"
    assert hunter.outcome(401, "NotAuthenticated") == "fatal"


def test_round_takes_the_biggest_free_size_in_any_zone():
    free = {("AD-2", 2)}  # only zone 2 has room, and only for 2 OCPU
    tried = []

    def launch(ad, ocpus, mem):
        tried.append((ad, ocpus))
        if (ad, ocpus) in free:
            return f"inst-{ad}-{ocpus}"
        raise Err(500, "Out of host capacity.")
    got = hunter.hunt_round(launch, ["AD-1", "AD-2", "AD-3"], hunter.ladder(4, 24),
                            lambda e, *a: hunter.outcome(e.status, e.message), sleep=lambda s: None)
    assert got == ("inst-AD-2-2", 2, 12, "AD-2")
    assert tried[:4] == [("AD-1", 4), ("AD-1", 3), ("AD-1", 2), ("AD-1", 1)] and tried[-1] == ("AD-2", 2)
    assert hunter.hunt_round(lambda *a: (_ for _ in ()).throw(Err(500, "capacity")), ["AD-1"], [(1, 6)],
                             lambda e, *a: "capacity", sleep=lambda s: None) is None
    with pytest.raises(Err):  # a real error (bad key, limits) stops the hunt instead of looping forever
        hunter.hunt_round(lambda *a: (_ for _ in ()).throw(Err(401, "NotAuthenticated")), ["AD-1"], [(1, 6)],
                          lambda e, *a: hunter.outcome(e.status, e.message))


def test_throttled_request_is_retried_not_skipped():
    calls, slept = [], []

    def launch(ad, ocpus, mem):
        calls.append(ocpus)
        if len(calls) == 1:
            raise Err(429, "TooManyRequests")
        return "inst"
    got = hunter.hunt_round(launch, ["AD-1"], hunter.ladder(4, 24), lambda e, *a: hunter.outcome(e.status, e.message),
                            sleep=slept.append)
    assert got[1] == 4 and calls == [4, 4]  # the biggest size was asked again after the pause, not skipped
    assert hunter.THROTTLE_WAIT_S in slept and hunter.PAUSE_S in slept
