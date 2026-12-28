"""Console output of tasks that run at the same time comes out whole.

``task_output.whole_task_output`` collects what each task prints and
writes it in one piece when the task ends, so two comparisons of a
meta-test no longer mix their lines.
"""
from __future__ import annotations

import sys
import threading

import pytest

from commander_builder.task_output import whole_task_output

WAIT = 10  # seconds; a test that needs it has already failed


def _run_threads(*targets):
    errors = []

    def guarded(fn):
        def run():
            try:
                fn()
            except Exception as exc:  # noqa: BLE001 - reported by the test
                errors.append(exc)
        return run

    threads = [threading.Thread(target=guarded(t)) for t in targets]
    for t in threads:
        t.start()
    for t in threads:
        t.join(WAIT)
    return errors


def test_two_tasks_printing_in_turns_come_out_one_block_each(capsys):
    a_printed, b_printed, a_done = (threading.Event() for _ in range(3))

    def task_a():
        print("a1")
        a_printed.set()
        assert b_printed.wait(WAIT)
        print("a2")

    def task_b():
        assert a_printed.wait(WAIT)
        print("b1")
        b_printed.set()
        assert a_done.wait(WAIT)
        print("b2")

    with whole_task_output() as whole:
        def run_a():
            whole(task_a)()
            a_done.set()

        errors = _run_threads(run_a, whole(task_b))

    assert errors == []
    # Printed in the order a1, b1, a2, b2; written as two whole blocks.
    assert capsys.readouterr().out == "a1\na2\nb1\nb2\n"


def test_wrapped_task_passes_arguments_and_returns_its_result(capsys):
    def task(x, y=0):
        print(f"sum of {x} and {y}")
        return x + y

    with whole_task_output() as whole:
        assert whole(task)(2, y=3) == 5
    assert capsys.readouterr().out == "sum of 2 and 3\n"


def test_output_of_a_task_that_raises_is_still_written(capsys):
    def task():
        print("before the error")
        raise OSError("disk went away")

    with whole_task_output() as whole:
        with pytest.raises(OSError, match="disk went away"):
            whole(task)()
    assert capsys.readouterr().out == "before the error\n"


def test_output_outside_a_task_is_written_at_once_and_stdout_is_restored(capsys):
    before = sys.stdout
    with whole_task_output():
        assert sys.stdout is not before
        print("not in a task")
        assert capsys.readouterr().out == "not in a task\n"
    assert sys.stdout is before


def test_stdout_is_restored_when_the_block_raises():
    before = sys.stdout
    with pytest.raises(ValueError):
        with whole_task_output():
            raise ValueError("boom")
    assert sys.stdout is before
