"""Shared pytest set-up.

岗前准备 (services/prestart): the first clock-in of an own site worker waits for the onboarding papers, trainings and
PPE. The tests written before that gate file people and clock them in straight away — they stand for people who already
work — so the gate is off for them. A test module that checks the gate sets ``PRESTART_GATE = True``."""
from unittest import mock

import pytest


@pytest.fixture(autouse=True)
def _prestart_gate(request):
    if getattr(request.module, "PRESTART_GATE", False):
        yield
        return
    with mock.patch("backend.services.prestart.gate_enabled", return_value=False):
        yield
