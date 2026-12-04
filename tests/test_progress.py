"""run_with_progress: one log line per finished host, same results as nr.run()."""

import io
import logging
import os
import threading
import time

import pytest
from nornir.core import Nornir
from nornir.core.configuration import Config
from nornir.core.inventory import Defaults, Groups, Host, Hosts, Inventory
from nornir.core.task import PartialResult
from nornir.plugins.runners import SerialRunner, ThreadedRunner

from nornir_sot.discovery import run_with_progress
from nornir_sot.helpers import ProgressConsole
from nornir_sot.tasks.report import log_run_timing


def make_nr(runner, *names):
    return Nornir(
        inventory=Inventory(
            hosts=Hosts({n: Host(name=n) for n in names}), groups=Groups(), defaults=Defaults()
        ),
        runner=runner,
        config=Config(),
    )


@pytest.mark.parametrize("runner", [SerialRunner(), ThreadedRunner(num_workers=2)])
def test_logs_every_host_and_returns_results(runner, caplog):
    def task(task):
        if task.host.name == "r2":
            raise ValueError("boom")
        return "ok"

    durations = {}
    with caplog.at_level(logging.INFO, logger="discovery"):
        results = run_with_progress(make_nr(runner, "r1", "r2"), task=task, durations=durations)

    assert results["r1"][0].result == "ok"
    assert results["r2"][0].failed
    assert durations.keys() == {"r1", "r2"}
    lines = [r.getMessage() for r in caplog.records if r.name == "discovery"]
    assert [line.split(":")[0] for line in lines] == ["Progress 1/2", "Progress 2/2"]
    assert {line.split(": ", 1)[1] for line in lines} == {"[R1] done", "[R2] failed"}


def test_an_interrupt_returns_what_finished_and_fails_the_rest():
    # Ctrl-C / Stop in the web UI: the caller must still get results, to close
    # its sink and write the report.
    def on_event(event):
        if event["state"] == "done":
            raise KeyboardInterrupt

    def task(task):
        if task.host.name != "r1":
            time.sleep(0.2)  # still running when the interrupt arrives
        return "ok"

    nr = make_nr(ThreadedRunner(num_workers=1), "r1", "r2", "r3", "r4")
    results = run_with_progress(nr, task=task, durations={}, on_event=on_event)

    assert results["r1"][0].result == "ok"
    assert results["r4"][0].failed and "cancelled" in str(results["r4"][0].result)


def test_each_running_host_gets_a_bar_above_the_total(monkeypatch, caplog):
    drawn, events = [], []
    monkeypatch.setattr("nornir_sot.discovery._console.progress", drawn.append)

    def task(task):
        yield PartialResult(task.host, "facts", progress=0.5)
        return "ok"

    durations = {}
    with caplog.at_level(logging.INFO, logger="discovery"):
        results = run_with_progress(
            make_nr(SerialRunner(), "r1", "r2"), task=task, durations=durations, on_event=events.append
        )

    assert results["r2"][0].result == "ok"
    assert durations.keys() == {"r1", "r2"}
    # A partial result is not a finished host.
    assert [r.getMessage().split(":")[0] for r in caplog.records if r.name == "discovery"] == [
        "Progress 1/2", "Progress 2/2",
    ]
    assert drawn[0] == [
        "R1    [############------------]  50%  facts",
        "TOTAL [######------------------]  25%  0/2 hosts, 1 running",
    ]
    # A finished host gives its line back.
    assert drawn[1] == ["TOTAL [############------------]  50%  1/2 hosts, 0 running"]
    assert drawn[-1] == []  # erased when the run ends
    assert events[0] == {
        "host": "r1", "state": "running", "step": "facts", "progress": 0.5,
        "done": 0, "failed": 0, "total": 2, "running": 1,
    }
    assert [(e["host"], e["state"]) for e in events[1::2]] == [("r1", "done"), ("r2", "done")]


def test_hosts_running_in_parallel_are_drawn_together(monkeypatch):
    drawn = []
    monkeypatch.setattr("nornir_sot.discovery._console.progress", drawn.append)
    both_started = threading.Barrier(2, timeout=5)

    def task(task):
        yield PartialResult(task.host, "facts", progress=0.0)
        both_started.wait()
        return "ok"

    run_with_progress(make_nr(ThreadedRunner(num_workers=2), "r1", "r2"), task=task, durations={})
    assert any(len(lines) == 3 and lines[-1].endswith("0/2 hosts, 2 running") for lines in drawn)


def test_log_lines_are_written_above_the_bars():
    class Terminal(io.StringIO):
        def isatty(self):
            return True

    console = ProgressConsole(Terminal())
    console.progress(["R1 [#-]", "TOTAL [--]"])
    console.emit(logging.LogRecord("t", logging.INFO, "", 0, "hello", (), None))
    block = "R1 [#-]\nTOTAL [--]"
    # Drawn; then erased (up one row, clear down), the record, and drawn again.
    assert console.stream.getvalue() == block + "\r\033[1A\033[J" + "hello\n" + block
    console.progress([])
    assert console.stream.getvalue().endswith("\r\033[1A\033[J")

    piped = ProgressConsole(io.StringIO())
    piped.progress(["R1 [#-]"])
    piped.emit(logging.LogRecord("t", logging.INFO, "", 0, "hello", (), None))
    assert piped.stream.getvalue() == "hello\n"


def test_more_bars_than_rows_keeps_the_total(monkeypatch):
    class Terminal(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.setattr("shutil.get_terminal_size", lambda: os.terminal_size((10, 4)))
    console = ProgressConsole(Terminal())
    console.progress(["r1", "r2", "r3", "a-very-long-total-line"])
    assert console.block == "r3\na-very-lo"


def test_line_is_logged_before_slow_hosts_finish(monkeypatch):
    logged = threading.Event()
    monkeypatch.setattr("nornir_sot.discovery.logger.info", lambda msg: logged.set())

    def task(task):
        return task.host.name == "fast" or logged.wait(5)

    results = run_with_progress(make_nr(ThreadedRunner(num_workers=2), "slow", "fast"), task=task, durations={})
    assert results["slow"][0].result is True


@pytest.mark.parametrize("level", [logging.INFO, logging.DEBUG])
def test_task_arguments_never_reach_a_log(level, caplog):
    def task(task, settings):
        assert settings["netbox_token"] == "s3cr3t-token"
        raise ValueError("boom")

    with caplog.at_level(level):
        run_with_progress(
            make_nr(SerialRunner(), "r1"),
            task=task,
            durations={},
            settings={"netbox_token": "s3cr3t-token"},
        )
    assert "Running task 'task'" in caplog.text
    assert "s3cr3t-token" not in caplog.text


def test_run_timing_lists_the_five_slowest_first(caplog):
    with caplog.at_level(logging.INFO):
        log_run_timing(9.04, {f"r{n}": float(n) for n in range(1, 8)})
    header, *rows = caplog.messages[0].splitlines()
    assert header == "Run took 9.0s for 7 device(s). Slowest:"
    assert [row.split()[1:] for row in rows] == [[f"R{n}", f"{n}.0s"] for n in (7, 6, 5, 4, 3)]
