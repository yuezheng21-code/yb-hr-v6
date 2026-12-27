"""Shared pytest set-up.

岗前准备 (services/prestart): the first clock-in of an own site worker waits for the onboarding papers, trainings and
PPE. The tests written before that gate file people and clock them in straight away — they stand for people who already
work — so the gate (and the one for the statutory entry steps) is off for them. A test module that checks the gate sets ``PRESTART_GATE = True``.

到点必须下班 (services/shift_limits): nobody is dispatched once the day's 10 h are reached or before the 11 h rest is over.
Older tests put a person 「on site」 with a clock-in at 00:00:01 of the real day, whatever the time the suite runs at, so
the dispatch refusal is off for them too. A test module that checks it sets ``SHIFT_LIMIT_GATE = True``."""
from unittest import mock

import pytest


@pytest.fixture(autouse=True)
def _prestart_gate(request):
    if getattr(request.module, "PRESTART_GATE", False):
        yield
        return
    with mock.patch("backend.services.prestart.gate_enabled", return_value=False), \
            mock.patch("backend.services.prestart.statutory_gate_enabled", return_value=False):
        yield


@pytest.fixture(autouse=True)
def _shift_limit_gate(request):
    if getattr(request.module, "SHIFT_LIMIT_GATE", False):
        yield
        return
    with mock.patch("backend.services.shift_limits.gate_enabled", return_value=False):
        yield
