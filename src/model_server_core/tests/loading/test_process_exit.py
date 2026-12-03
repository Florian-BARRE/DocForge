# ====== Code Summary ======
# Behaviour of ProcessExit: after a failed model build, the process ends with a non-zero code (so the
# container's restart policy retries the build), after saying so in the logs. `os._exit` is replaced by
# a recorder: the real one would end the test run.

# ====== Standard Library Imports ======
import os

# ====== Third-Party Library Imports ======
import pytest
from loggerplusplus.testing import capture

# ====== Internal Project Imports ======
from model_server_core import BUILD_FAILED_EXIT_CODE, ProcessExit


@pytest.fixture
def exits(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The codes `os._exit` was called with, instead of ending the process."""
    codes: list[int] = []
    monkeypatch.setattr(os, "_exit", codes.append)
    return codes


def test_the_process_exits_with_a_non_zero_code_after_logging_it(exits: list[int]) -> None:
    with capture(level="ERROR") as logs:
        ProcessExit()()

    assert exits == [BUILD_FAILED_EXIT_CODE] and BUILD_FAILED_EXIT_CODE != 0
    assert f"Exiting with code {BUILD_FAILED_EXIT_CODE}" in logs


def test_the_exit_code_is_injectable(exits: list[int]) -> None:
    ProcessExit(exit_code=3)()

    assert exits == [3]
