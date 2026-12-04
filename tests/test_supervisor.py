"""`sqreader supervise`: what systemd does for the Linux agent, on Windows.

Real child processes throughout: the point is how restarts, the stop file,
output capture and (on Windows) priority and the CPU cap behave for an
actual process, which a fake would only restate.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from sqreader import cli, supervisor

PY = sys.executable
REPO = Path(__file__).resolve().parent.parent


class Lines:
    """A log that keeps its lines in memory."""

    def __init__(self):
        self.lines: list[str] = []

    def write_line(self, text):
        self.lines.append(text)

    def close(self):
        pass

    def find(self, prefix):
        return [ln for ln in self.lines if ln.startswith(prefix)]


def _stop_after(stop, n_sleeps):
    """A sleep() that requests the stop on its n-th call."""
    calls = {"n": 0}

    def fake(seconds):
        calls["n"] += 1
        if calls["n"] >= n_sleeps:
            supervisor.request_stop(stop)
    return fake


def test_a_failing_child_is_restarted_with_backoff(tmp_path):
    stop = tmp_path / "sqreader.stop"
    log = Lines()
    delays = []

    def fake_sleep(seconds):
        delays.append(seconds)
        if len(log.find("[supervisor] child exited")) >= 5:
            supervisor.request_stop(stop)

    rc = supervisor.run([PY, "-c", "raise SystemExit(3)"], stop_file=stop,
                        log=log, sleep=fake_sleep)
    assert rc == 0
    restarts = [ln.split()[-1] for ln in log.find("[supervisor] restarting in")]
    assert restarts[:5] == ["5s", "10s", "20s", "30s", "30s"]
    assert all("code 3" in ln for ln in log.find("[supervisor] child exited"))
    assert not stop.exists(), "the stop file is consumed on the way out"


def test_a_healthy_run_resets_the_backoff(tmp_path):
    stop = tmp_path / "sqreader.stop"
    log = Lines()
    ticks = iter(range(0, 10_000, 200))      # every run "lasts" 200 s

    rc = supervisor.run([PY, "-c", "pass"], stop_file=stop, log=log,
                        sleep=_stop_after(stop, 20),
                        clock=lambda: next(ticks))
    assert rc == 0
    restarts = log.find("[supervisor] restarting in")
    assert restarts and all(ln.endswith(" 5s") for ln in restarts)


_WAITS_FOR_STOP = """
import os, sys, time
print("child up", flush=True)
print("to stderr", file=sys.stderr, flush=True)
stop = os.environ["SQREADER_STOP_FILE"]
while not os.path.exists(stop):
    time.sleep(0.02)
print("clean exit", flush=True)
"""


def test_the_stop_file_stops_the_child_cleanly_then_the_supervisor(tmp_path):
    stop = tmp_path / "sqreader.stop"
    stop.write_text("stale\n")                 # a leftover must not stop us
    log = Lines()
    timer = threading.Timer(1.0, supervisor.request_stop, [stop])
    timer.start()
    try:
        rc = supervisor.run([PY, "-c", _WAITS_FOR_STOP], stop_file=stop, log=log)
    finally:
        timer.cancel()
    assert rc == 0
    assert "child up" in log.lines and "to stderr" in log.lines
    assert "clean exit" in log.lines, "the child left through its own path"
    assert log.lines[-1] == "[supervisor] stopped"
    assert len(log.find("[supervisor] child running")) == 1, "no restart"
    assert not stop.exists()


def test_the_log_is_timestamped_and_rotated(tmp_path):
    path = tmp_path / "logs" / "sqreader.log"
    log = supervisor.RotatingLog(path, max_bytes=200, keep=2)
    for i in range(30):
        log.write_line(f"line {i:02d} " + "x" * 20)
    log.close()
    assert path.exists()
    assert (tmp_path / "logs" / "sqreader.log.1").exists()
    assert (tmp_path / "logs" / "sqreader.log.2").exists()
    assert not (tmp_path / "logs" / "sqreader.log.3").exists(), "keep=2"
    last = path.read_text(encoding="utf-8").splitlines()[-1]
    assert last.endswith("line 29 " + "x" * 20)
    assert last[:4].isdigit() and last[19] == "Z", last   # 2026-11-19 10:00:00Z


def test_the_log_file_is_echoed_to_the_console(tmp_path, capsys):
    path = tmp_path / "sqreader.log"
    log = supervisor.RotatingLog(path)
    log.write_line("[supervisor] started")
    log.write_line("Ünal killed Çağrı")          # not every console is UTF-8
    log.close()
    shown = capsys.readouterr().out.splitlines()
    kept = path.read_text(encoding="utf-8").splitlines()
    assert shown == kept and len(kept) == 2
    assert kept[1].endswith("Ünal killed Çağrı")


def test_the_console_echo_can_be_left_out(tmp_path, capsys):
    log = supervisor.RotatingLog(tmp_path / "sqreader.log", echo=False)
    log.write_line("only in the file")
    log.close()
    assert capsys.readouterr().out == ""


def test_a_console_that_is_gone_does_not_stop_the_log(tmp_path, monkeypatch):
    class Gone:
        encoding = "utf-8"

        def write(self, s):
            raise OSError(22, "Invalid argument")

        def flush(self):
            pass
    monkeypatch.setattr(sys, "stdout", Gone())
    path = tmp_path / "sqreader.log"
    log = supervisor.RotatingLog(path)
    log.write_line("one")
    log.write_line("two")
    log.close()
    assert len(path.read_text(encoding="utf-8").splitlines()) == 2


_SILENT_UNTIL_STOP = """
import os, sys, time
print("child up", flush=True)
stop = os.environ["SQREADER_STOP_FILE"]
while not os.path.exists(stop):
    time.sleep(0.05)
print("clean exit", flush=True)
"""


def test_a_signal_is_acted_on_while_the_child_is_silent(tmp_path):
    # How a hosting panel stops it: Ctrl+Break to the supervisor, whose
    # handler writes the stop file. Python runs that handler on the main
    # thread only, so a main thread stuck reading a quiet child's output
    # never ran it, and the panel timed out and killed everything.
    stop = tmp_path / "sqreader.stop"
    log = Lines()
    sig = signal.SIGINT
    old = signal.signal(sig, lambda s, f: supervisor.request_stop(stop))
    timer = threading.Timer(1.5, signal.raise_signal, [sig])
    # Should the handler never run, stop anyway, so the test fails, not hangs.
    backstop = threading.Timer(20.0, supervisor.request_stop, [stop])
    timer.start()
    backstop.start()
    try:
        t0 = time.monotonic()
        rc = supervisor.run([PY, "-c", _SILENT_UNTIL_STOP], stop_file=stop,
                            log=log)
        took = time.monotonic() - t0
    finally:
        timer.cancel()
        backstop.cancel()
        signal.signal(sig, old)
    assert rc == 0
    assert "clean exit" in log.lines
    assert took < 10, f"stopped {took:.1f}s after start (signal at 1.5s)"


_PRINTS_LIKE_A_FROZEN_BUILD = """
import os, sys, time
sys.path.insert(0, sys.argv[1])
from sqreader import cli
cli._write_lines_for_the_supervisor()
print("enrolled \\u2026 ok \\u2014 done")      # no flush, as cmd_enroll prints
stop = os.environ["SQREADER_STOP_FILE"]
while not os.path.exists(stop):
    time.sleep(0.05)
"""


def test_a_frozen_child_s_lines_arrive_whole_and_at_once(tmp_path):
    # A PyInstaller / Nuitka build ignores PYTHONIOENCODING and
    # PYTHONUNBUFFERED, as `python -E` does. On a live server its `…` reached
    # the log as U+FFFD, and an enrolment's lines turned up 20 hours late,
    # when the child exited. The child sets both up itself now.
    stop = tmp_path / "sqreader.stop"
    log = Lines()
    seen_while_running = threading.Event()
    want = "enrolled … ok — done"

    class Watch(Lines):
        def write_line(self, text):
            log.write_line(text)
            if text == want and not stop.exists():
                seen_while_running.set()
                supervisor.request_stop(stop)

    backstop = threading.Timer(15.0, supervisor.request_stop, [stop])
    backstop.start()
    try:
        rc = supervisor.run([PY, "-E", "-c", _PRINTS_LIKE_A_FROZEN_BUILD,
                             str(REPO)], stop_file=stop, log=Watch())
    finally:
        backstop.cancel()
    assert rc == 0
    assert want in log.lines, log.lines
    assert seen_while_running.is_set(), "the line only came when the child ended"


def test_the_control_folder_is_created_if_missing(tmp_path):
    # A fresh copy of the package has no state\ folder; the first Ctrl+Break
    # must still be able to write the stop file there.
    stop = tmp_path / "state" / "sqreader.stop"
    log = Lines()
    timer = threading.Timer(1.0, supervisor.request_stop, [stop])
    timer.start()
    try:
        rc = supervisor.run([PY, "-c", _WAITS_FOR_STOP], stop_file=stop, log=log)
    finally:
        timer.cancel()
    assert rc == 0 and "clean exit" in log.lines


def test_notes_are_logged_at_start(tmp_path):
    stop = tmp_path / "sqreader.stop"
    log = Lines()
    stops_itself = "import os; open(os.environ['SQREADER_STOP_FILE'], 'w').close()"
    supervisor.run([PY, "-c", stops_itself], stop_file=stop, log=log,
                   notes=["SeDebugPrivilege: not held"])
    assert "[supervisor] SeDebugPrivilege: not held" in log.lines


def test_cli_refuses_to_supervise_nothing():
    assert cli.main(["supervise"]) == 2


def test_cli_runs_the_subcommand_under_this_program(tmp_path, monkeypatch):
    seen = {}

    def fake_run(argv, **kw):
        seen["argv"], seen["kw"] = argv, kw
        return 0
    monkeypatch.setattr(supervisor, "run", fake_run)
    monkeypatch.setattr(cli, "_install_stop_handlers", lambda h: None)
    rc = cli.main(["supervise", "--cpu-limit", "50", "--stop-file",
                   str(tmp_path / "s"), "--", "serve", "--hz", "2"])
    assert rc == 0
    assert seen["argv"] == [*cli._self_command(), "serve", "--hz", "2"]
    assert seen["kw"]["cpu_percent_of_one_core"] == 50.0


# ------------------------------------------------------- serve's side of it


def test_serve_sees_the_stop_file_only_when_supervised(tmp_path, monkeypatch):
    stop = tmp_path / "sqreader.stop"
    monkeypatch.delenv("SQREADER_STOP_FILE", raising=False)
    stop.write_text("x")
    assert not cli._stop_requested(), "no env var: a Linux unit is unaffected"
    monkeypatch.setenv("SQREADER_STOP_FILE", str(stop))
    assert cli._stop_requested()


def test_the_long_degraded_wait_is_cut_short_by_a_stop(tmp_path, monkeypatch):
    stop = tmp_path / "sqreader.stop"
    monkeypatch.setenv("SQREADER_STOP_FILE", str(stop))
    monkeypatch.setattr(cli.time, "sleep", lambda s: stop.write_text("x"))
    with pytest.raises(SystemExit) as ei:
        cli._sleep_unless_stopping(300)
    assert ei.value.code == 0


# -------------------------------------------------------------- Windows only

_PROBE = """
import ctypes, json, os, time
k32 = ctypes.WinDLL("kernel32")
k32.GetCurrentProcess.restype = ctypes.c_void_p
k32.GetPriorityClass.argtypes = [ctypes.c_void_p]
prio = k32.GetPriorityClass(k32.GetCurrentProcess())
t0, c0 = time.perf_counter(), time.process_time()
while time.perf_counter() - t0 < 1.5:
    pass
ratio = (time.process_time() - c0) / (time.perf_counter() - t0)
print("PROBE " + json.dumps({"priority": prio, "cpu_ratio": ratio}), flush=True)
open(os.environ["SQREADER_STOP_FILE"], "w").close()
"""

_HOST = """
import sys
from pathlib import Path
from sqreader import supervisor
class L:
    def write_line(self, t): print(t, flush=True)
    def close(self): pass
supervisor.run([sys.executable, "-c", sys.argv[1]], stop_file=Path(sys.argv[2]),
               log=L(), cpu_percent_of_one_core=float(sys.argv[3]) or None)
"""


def _probe(tmp_path, cap):
    """Run the probe under a supervisor in a process of its own, so the job
    object (one per process) is that process's, not pytest's."""
    out = subprocess.run(
        [PY, "-c", _HOST, _PROBE, str(tmp_path / f"stop{cap}"), str(cap)],
        capture_output=True, text=True, timeout=60,
        env=dict(os.environ, PYTHONPATH=str(REPO)))
    line = next(ln for ln in out.stdout.splitlines() if ln.startswith("PROBE "))
    return json.loads(line[len("PROBE "):])


@pytest.mark.skipif(sys.platform != "win32", reason="Windows priority classes")
def test_the_child_runs_below_normal_priority(tmp_path):
    assert _probe(tmp_path, 0)["priority"] == 0x4000      # BELOW_NORMAL


@pytest.mark.skipif(sys.platform != "win32", reason="Windows job CPU rate")
def test_the_cpu_cap_holds_a_busy_child_down(tmp_path):
    free = _probe(tmp_path, 0)["cpu_ratio"]
    capped = _probe(tmp_path, 25)["cpu_ratio"]
    assert free > 0.8, f"uncapped spin should use a whole core, got {free:.2f}"
    assert capped < 0.45, f"capped at 25% of a core, used {capped:.2f}"


_SLEEPER = "import time; time.sleep(120)"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows job objects")
def test_ending_the_task_ends_everything_below_it(tmp_path):
    """Task Scheduler's "End" is TerminateProcess on the supervisor: nothing
    of ours may keep running on the game server after it."""
    from sqreader import procinfo, winproc
    host = subprocess.Popen(
        [PY, "-c", _HOST, _SLEEPER, str(tmp_path / "stop"), "0"],
        stdout=subprocess.PIPE, text=True,
        env=dict(os.environ, PYTHONPATH=str(REPO)))
    try:
        child = None
        for line in host.stdout:
            if "[supervisor] child running (pid " in line:
                child = int(line.rsplit("pid ", 1)[1].rstrip(")\n"))
                break
        assert child and procinfo.pid_alive(child)
        time.sleep(0.5)                       # let the venv stub start its child
        below = [e.pid for e in winproc.list_processes() if e.ppid == child]
        host.kill()                           # TerminateProcess, no clean path
        host.wait(timeout=10)
        deadline = time.time() + 10
        alive = lambda: [p for p in [child, *below] if procinfo.pid_alive(p)]  # noqa: E731
        while alive() and time.time() < deadline:
            time.sleep(0.1)
        assert not alive(), f"left running: {alive()}"
    finally:
        if host.poll() is None:
            host.kill()


# ------------------------------------------------ restart and enrol files

_SERVE_LIKE = """
import os, sys, time
print("env " + " ".join(sorted(k for k in os.environ if k.startswith("SQREADER_"))), flush=True)
r, s = os.environ["SQREADER_RESTART_FILE"], os.environ["SQREADER_STOP_FILE"]
while not (os.path.exists(r) or os.path.exists(s)):
    time.sleep(0.02)
print("leaving: " + ("restart" if os.path.exists(r) else "stop"), flush=True)
"""


def test_the_restart_file_restarts_at_once_without_stopping(tmp_path):
    stop = tmp_path / "sqreader.stop"
    restart = tmp_path / supervisor.RESTART_FILE_NAME
    log = Lines()
    restart.write_text("stale")                    # cleared at start, not obeyed

    def control():
        while not log.find("env "):
            time.sleep(0.02)
        restart.write_text("x")                    # owner asks for a restart
        while len(log.find("[supervisor] child running")) < 2:
            time.sleep(0.02)
        supervisor.request_stop(stop)
    t = threading.Thread(target=control)
    t.start()
    rc = supervisor.run([PY, "-c", _SERVE_LIKE], stop_file=stop, log=log,
                        sleep=lambda s: pytest.fail("a restart must not back off"))
    t.join()
    assert rc == 0
    assert log.find("[supervisor] restart requested")
    assert "leaving: restart" in log.lines and "leaving: stop" in log.lines
    assert len(log.find("[supervisor] child running")) == 2
    assert not restart.exists()
    env = log.find("env ")[0]
    for name in ("SQREADER_ENROLL_FILE", "SQREADER_RESTART_FILE",
                 "SQREADER_STOP_FILE"):
        assert name in env


def test_serve_leaves_on_a_restart_request_too(tmp_path, monkeypatch):
    restart = tmp_path / "sqreader.restart"
    monkeypatch.delenv("SQREADER_STOP_FILE", raising=False)
    monkeypatch.setenv("SQREADER_RESTART_FILE", str(restart))
    assert cli._shutdown_requested() is None
    restart.write_text("x")
    assert cli._shutdown_requested() == "restart"
    with pytest.raises(SystemExit) as ei:
        cli._sleep_unless_stopping(300)
    assert ei.value.code == 0


@pytest.fixture
def drop(tmp_path, monkeypatch):
    """A token file named by SQREADER_ENROLL_FILE, and a fake enrol."""
    path = tmp_path / supervisor.ENROLL_FILE_NAME
    monkeypatch.setenv("SQREADER_ENROLL_FILE", str(path))
    calls = []

    def fake_enroll(args):
        calls.append(args.token)
        return 0 if args.token != "bad" else 1
    monkeypatch.setattr(cli, "cmd_enroll", fake_enroll)
    from sqreader import agent_creds
    monkeypatch.setattr(agent_creds, "load", lambda: {})
    return path, calls


def test_a_dropped_token_is_redeemed_and_removed(drop):
    path, calls = drop
    path.write_text("tok-123\n")
    cli._enroll_from_drop_file()
    assert calls == ["tok-123"] and not path.exists()


def test_a_pasted_install_line_works_too(drop):
    path, calls = drop
    path.write_text("curl -fsSL https://squadreader.com/install.sh | sudo bash -s -- tok-456\n")
    cli._enroll_from_drop_file()
    assert calls == ["tok-456"]


def test_a_failed_enrolment_is_kept_aside(drop):
    path, calls = drop
    path.write_text("bad")
    cli._enroll_from_drop_file()
    assert not path.exists()
    assert path.with_name(path.name + ".failed").read_text() == "bad"


def test_an_enrolled_machine_is_never_re_enrolled(drop, monkeypatch):
    path, calls = drop
    from sqreader import agent_creds
    monkeypatch.setattr(agent_creds, "load", lambda: {"SQREADER_AGENT_ID": "a1"})
    path.write_text("tok-789")
    cli._enroll_from_drop_file()
    assert calls == []
    assert path.with_name(path.name + ".ignored").exists()


def test_an_empty_token_file_fails_without_calling_central(drop):
    path, calls = drop
    path.write_text("  \n")
    cli._enroll_from_drop_file()
    assert calls == [] and path.with_name(path.name + ".failed").exists()


def test_no_token_file_no_enrolment(drop, monkeypatch):
    path, calls = drop
    cli._enroll_from_drop_file()                  # file absent
    monkeypatch.delenv("SQREADER_ENROLL_FILE")
    cli._enroll_from_drop_file()                  # not supervised (Linux)
    assert calls == []


# ------------------------------- self-contained: retention and address cache

_WAIT_FOR_STOP = """
import os, time
print("cache " + os.environ.get("SQR_ADDR_CACHE", "-"), flush=True)
while not os.path.exists(os.environ["SQREADER_STOP_FILE"]):
    time.sleep(0.02)
"""


def _run_until(log, stop, predicate, **kw):
    """supervisor.run on _WAIT_FOR_STOP, stopped once predicate() holds."""
    def control():
        deadline = time.monotonic() + 20
        while not predicate() and time.monotonic() < deadline:
            time.sleep(0.02)
        supervisor.request_stop(stop)
    t = threading.Thread(target=control)
    t.start()
    rc = supervisor.run([PY, "-c", _WAIT_FOR_STOP], stop_file=stop, log=log,
                        **kw)
    t.join()
    return rc


def test_retention_runs_on_a_thread_until_the_stop(tmp_path):
    stop = tmp_path / "sqreader.stop"
    log = Lines()
    runs = []

    def job(say):
        runs.append(time.monotonic())
        say(f"[retention] run {len(runs)}")
    rc = _run_until(log, stop, lambda: len(runs) >= 3, retention=job,
                    retention_first=0.01, retention_every=0.05)
    assert rc == 0
    assert len(runs) >= 3
    assert "[retention] run 1" in log.lines
    after = len(runs)
    time.sleep(0.2)
    assert len(runs) == after, "no clean-up runs once the supervisor stopped"


def test_a_failing_retention_is_logged_and_tried_again(tmp_path):
    stop = tmp_path / "sqreader.stop"
    log = Lines()
    calls = []

    def job(say):
        calls.append(1)
        raise OSError("disk went away")
    rc = _run_until(log, stop, lambda: len(calls) >= 2, retention=job,
                    retention_first=0.01, retention_every=0.05)
    assert rc == 0
    assert any("disk went away" in ln for ln in log.find("[retention] failed"))
    assert log.find("[supervisor] stopped")


def test_no_retention_unless_asked(tmp_path):
    stop = tmp_path / "sqreader.stop"
    log = Lines()
    _run_until(log, stop, lambda: log.find("cache "))
    assert not log.find("[supervisor] retention")


def test_the_address_cache_lives_beside_the_control_files(tmp_path, monkeypatch):
    monkeypatch.delenv("SQR_ADDR_CACHE", raising=False)
    stop = tmp_path / "state" / "sqreader.stop"
    stop.parent.mkdir()
    log = Lines()
    _run_until(log, stop, lambda: log.find("cache "))
    assert log.find("cache ")[0] == \
        "cache " + str(stop.with_name(supervisor.ADDR_CACHE_NAME))


def test_an_address_cache_set_by_the_owner_is_kept(tmp_path, monkeypatch):
    mine = tmp_path / "elsewhere.json"
    monkeypatch.setenv("SQR_ADDR_CACHE", str(mine))
    stop = tmp_path / "sqreader.stop"
    log = Lines()
    _run_until(log, stop, lambda: log.find("cache "))
    assert log.find("cache ")[0] == f"cache {mine}"


def test_cli_wires_retention_to_the_recordings_policy(tmp_path, monkeypatch):
    seen = {}

    def fake_run(argv, **kw):
        seen.update(kw)
        return 0
    monkeypatch.setattr(supervisor, "run", fake_run)
    monkeypatch.setattr(cli, "_install_stop_handlers", lambda h: None)
    rec = tmp_path / "recordings"
    rec.mkdir()
    old = rec / "old.sqrx"
    old.write_bytes(b"x")
    when = time.time() - 100 * 86400
    os.utime(old, (when, when))
    (rec / "new.sqrx").write_bytes(b"x")
    rc = cli.main(["supervise", "--stop-file", str(tmp_path / "s"),
                   "--retention-dir", str(rec), "--retention-every-hours", "6",
                   "--retention-min-keep", "0", "--", "serve"])
    assert rc == 0
    assert seen["retention_every"] == 6 * 3600
    said = []
    seen["retention"](said.append)
    assert not old.exists() and (rec / "new.sqrx").exists()
    assert "[retention] removing old.sqrx" in said


def test_cli_has_no_retention_without_a_dir(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(supervisor, "run", lambda argv, **kw: seen.update(kw) or 0)
    monkeypatch.setattr(cli, "_install_stop_handlers", lambda h: None)
    assert cli.main(["supervise", "--stop-file", str(tmp_path / "s"),
                     "--", "serve"]) == 0
    assert seen["retention"] is None


def test_cli_refuses_a_zero_retention_interval(tmp_path):
    assert cli.main(["supervise", "--stop-file", str(tmp_path / "s"),
                     "--retention-dir", str(tmp_path),
                     "--retention-every-hours", "0", "--", "serve"]) == 2
