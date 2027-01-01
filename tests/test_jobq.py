"""Tests for jobq: the queue with real processes (plain commands, no simulator).

    uv run --with pytest --no-project python -m pytest -q tests/test_jobq.py
"""
import importlib.machinery
import importlib.util
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "jobq"
loader = importlib.machinery.SourceFileLoader("jobq", str(SCRIPT))
jobq = importlib.util.module_from_spec(importlib.util.spec_from_loader("jobq", loader))
sys.dont_write_bytecode = True
loader.exec_module(jobq)


class Box:
    def __init__(self, tmp):
        self.tmp, self.state = tmp, tmp / "state"
        self.env = {k: v for k, v in os.environ.items() if k != "JOBQ_JOB"}
        self.env.update(JOBQ_STATE=str(self.state), JOBQ_POLL="0.1")

    def __call__(self, *args, cwd=None, code=0):
        r = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True,
                           env=self.env, cwd=cwd or self.tmp, timeout=60)
        assert code is None or r.returncode == code, r.stdout + r.stderr
        return r.stdout + r.stderr

    def submit(self, shell, folder="a", *options, git=False):
        cwd = self.tmp / folder
        cwd.mkdir(exist_ok=True)
        out = self("run", *options, "--", "sh", "-c", shell, cwd=cwd)
        return int(out.split()[1])

    def job(self, i):
        return json.loads(self("status", str(i), "--json"))

    def until(self, i, *states):
        for _ in range(150):
            job = self.job(i)
            if job["state"] in states:
                return job
            time.sleep(0.1)
        raise AssertionError(f"job {i} is {job['state']}, not {states}")


@pytest.fixture
def box(tmp_path):
    b = Box(tmp_path)
    yield b
    if (b.state / "jobs").is_dir():
        for p in (b.state / "jobs").iterdir():
            (p / "cancel").touch()


@pytest.mark.parametrize("me, queued, running, free, expected", [
    (3, [(3, "a")], set(), 1, True),
    (3, [(3, "a")], set(), 0, False),
    (3, [(2, "b"), (3, "a")], set(), 1, False),         # first come, first served
    (3, [(2, "b"), (3, "a")], set(), 2, True),
    (3, [(3, "a")], {"a"}, 1, False),                   # its build folder is in use
    (3, [(2, "b"), (3, "a")], {"b"}, 1, True),          # 2 has to wait, 3 passes
    (3, [(2, "a"), (3, "a")], set(), 2, False),         # same folder as an earlier job
])
def test_may_start(me, queued, running, free, expected):
    assert jobq.may_start(me, queued, running, free) is expected


def test_result_log_and_exit_codes(box):
    good, bad = box.submit("echo hello"), box.submit("echo 'x: error: broken'; exit 3", "b")
    assert "passed" in box("wait", str(good))
    assert "x: error: broken" in box("wait", str(bad), code=1)
    assert box.job(bad)["exit"] == 3
    assert "hello" in box("log", str(good))
    assert "hello" not in box("log", str(good), "--errors")
    assert "no job 99" in box("status", "99", code=2)


def test_two_at_a_time_in_order(box):
    ids = [box.submit(f"echo {n} start >> ../order; sleep 1; echo {n} end >> ../order", f"d{n}") for n in range(4)]
    box("wait", *map(str, ids))
    now = most = 0
    starts = []
    for line in (box.tmp / "order").read_text().splitlines():
        n, what = line.split()
        now += 1 if what == "start" else -1
        most = max(most, now)
        if what == "start":
            starts.append(int(n))
    assert most == 2
    assert set(starts[:2]) == {0, 1} and set(starts[2:]) == {2, 3}


def test_same_folder_never_together(box):
    ids = [box.submit("mkdir lock && sleep 0.5 && rmdir lock") for _ in range(3)]
    box("wait", *map(str, ids))     # mkdir fails when two overlap


def test_lock_across_folders(box):
    ids = [box.submit("mkdir ../lock && sleep 0.5 && rmdir ../lock", d, "--lock", "db") for d in "abc"]
    box("wait", *map(str, ids))


def test_why_a_job_waits(box):
    first = box.submit("sleep 20", "a")
    box.until(first, "running")
    second, third = box.submit("true", "a"), box.submit("true", "a")
    assert f"waiting for job {first} (same folder)" in box("status", str(second))
    assert f"waiting for jobs {first}, {second} (same folder)" in box("status", str(third))
    locked = box.submit("sleep 20", "b", "--lock", "db")
    box.until(locked, "running")        # passes the two that wait for their folder
    same_lock, other = box.submit("true", "c", "--lock", "db"), box.submit("true", "d")
    text = box("status")
    assert f"waiting for job {locked} (same --lock db)" in box("status", str(same_lock))
    assert text.count("waiting for a free slot") == 1
    assert "waiting for a free slot" in box("status", str(other))


def test_parallel_hint(monkeypatch):
    def job(i, state, kind="xcode", key="/a"):
        return {"id": i, "state": state, "kind": kind, "key": key}
    monkeypatch.setattr(jobq, "slot_count", lambda: 2)
    running, same = job(1, "running"), job(2, "queued")
    assert "-derivedDataPath" in jobq.parallel_hint([same], [running, same])
    full = [running, job(3, "running", key="/b"), same]
    assert jobq.parallel_hint([same], full) == ""               # no slot for it anyway
    for other in (job(2, "queued", key="/c"), job(2, "queued", key="lock db"), job(2, "queued", kind="run")):
        first = dict(running, key=other["key"], kind=other["kind"]) if other["key"] != "/c" else running
        assert jobq.parallel_hint([other], [first, other]) == ""


@pytest.mark.parametrize("how, cmd, expected", [
    ("xcode", ["-scheme", "A", "-destination", "platform=macOS", "test"], "test"),
    ("xcode", ["-scheme", "A", "build"], "build"),
    ("xcode", ["-scheme", "A"], "build"),
    ("xcode", ["clean", "archive", "-scheme", "A"], "archive"),
    ("xcode", ["clean", "-scheme", "A"], "clean"),
    ("xcode", ["-exportArchive", "-archivePath", "a"], "export"),
    ("run", ["swift", "test"], "run: swift test"),
    ("run", ["sh", "-c", "echo a\n" + "b" * 60], "run: sh -c echo a " + "b" * 24 + "..."),
])
def test_kind(how, cmd, expected):
    assert jobq.kind({"kind": how, "cmd": cmd}) == expected


@pytest.mark.parametrize("line, shown", [
    ("FAILED tests/test_x.py::test_bad - AssertionError: wrong", True),
    ("ERROR tests/test_x.py - ImportError: no module", True),
    ("e: file:///x/app/src/Foo.kt:12:5 Unresolved reference 'bar'.", True),
    ("> Task :app:compileDebugKotlin FAILED", True),
    ("FooTest > gradesRed FAILED", True),
    ("Foo.swift:3:1: error: cannot find 'x' in scope", True),
    ("** TEST FAILED **", True),
    ("> Task :app:testDebugUnitTest", False),
    ("FooTest > gradesRed PASSED", False),
    ("ERROR    root:x.py:3 a log line that pytest captured", False),
    ("w: file:///x/app/src/Foo.kt:12:5 unused variable", False),
])
def test_error_lines(line, shown):
    assert bool(jobq.ERROR_LINE.search(line)) == shown


def test_failures_of_run_in_status(box):
    i = box.submit("echo 'FAILED tests/test_x.py::test_bad - wrong'; echo '1 failed, 2 passed'; exit 1")
    assert "FAILED tests/test_x.py::test_bad" in box("wait", str(i), code=1)


@pytest.mark.parametrize("log, expected", [
    ("2 failed, 1 passed in 0.04s", "2 failed, 1 passed"),
    ("===== 5000 passed, 3 skipped in 45.10s =====", "5000 passed, 3 skipped"),
    ("212 tests completed, 1 failed", "212 tests completed, 1 failed"),
    ("\t Executed 3 tests, with 0 failures (0 unexpected) in 1.0 (1.1) seconds\n"
     "\t Executed 9 tests, with 1 failure (0 unexpected) in 1.0 (1.1) seconds\n"
     "Test run with 0 tests in 0 suites passed after 0.001 seconds.", "Executed 9 tests, with 1 failure"),
    ("Test run with 12 tests in 2 suites passed after 0.1 seconds.", "Test run with 12 tests in 2 suites passed"),
    ("copied 3 files", None),
])
def test_tally(monkeypatch, tmp_path, log, expected):
    monkeypatch.setattr(jobq, "JOBS", tmp_path)
    (tmp_path / "1").mkdir()
    (tmp_path / "1" / "log").write_text(log + "\n")
    assert jobq.tally(1) == expected


def test_tally_in_status(box):
    i = box.submit("echo '7 passed in 0.10s'")
    assert "7 passed" in box("wait", str(i))


@pytest.mark.parametrize("task, options, lock", [
    (":app:connectedDebugAndroidTest", [], "lock android-emulator"),
    ("connectedCheck", [], "lock android-emulator"),
    (":app:connectedDebugAndroidTest", ["--lock", "mine"], "lock mine"),
    (":app:testDebugUnitTest", [], None),
])
def test_emulator_lock(box, task, options, lock):
    i = int(box("run", *options, "--", "true", task).split()[1])
    assert box.job(i)["key"] == (lock or os.path.realpath(box.tmp))


def test_kind_in_status(box):
    i = box.submit("true", "a", "--label", "mine")
    box("wait", str(i))
    assert ": [run: sh -c true] mine" in box("status")


IOSTAT = """      cpu    load average
 us sy id   1m   5m   15m
 10  6 84  69.81 94.69 61.03
 21 11 {idle}  69.81 94.69 61.03
"""
SWAP = "total = 3072.00M  used = {}M  free = 1536.00M  (encrypted)\n"


@pytest.mark.parametrize("iostat, memory, swap, expected", [
    (IOSTAT.format(idle=69), "67\n", SWAP.format("0.25"), ", CPU 69% idle, memory 67% free"),   # the second sample
    (IOSTAT.format(idle=" 0"), "8\n", SWAP.format("1536.00"), ", CPU 0% idle, memory 8% free, swap 1.5 GB"),
    ("", "67\n", "", ", memory 67% free"),
    (None, None, None, ""),                                             # no such commands
])
def test_machine(monkeypatch, iostat, memory, swap, expected):
    def run(cmd, **_):
        out = {"iostat": iostat, "kern.memorystatus_level": memory, "vm.swapusage": swap}[
            cmd[0] if cmd[0] == "iostat" else cmd[-1]]
        if out is None:
            raise FileNotFoundError(cmd[0])
        return subprocess.CompletedProcess(cmd, 0, out, "")
    monkeypatch.setattr(jobq.subprocess, "run", run)
    assert jobq.machine() == expected


def test_wait_timeout(box):
    i = box.submit("sleep 20")
    assert "not finished yet" in box("wait", str(i), "--timeout", "0.5", code=75)


def test_cancel(box):
    box("slots", "1")
    running, queued = box.submit("sleep 30; echo no"), box.submit("echo no", "b")
    box.until(running, "running")
    assert "--force" in box("cancel", str(running), code=2)      # from another folder
    box("cancel", str(queued), cwd=box.tmp / "b")
    assert box.job(queued)["state"] == "cancelled"
    pid = box.until(running, "running")
    box("cancel", str(running), "--force")
    assert box.job(running)["state"] == "cancelled"
    assert not jobq.still_runs(pid)


def test_max_minutes(box):
    i = box.submit("sleep 30", "a", "--max-minutes", "0.01")
    assert "--max-minutes" in box("wait", str(i), code=1)


def test_killed_runner(box):
    """The slot stays taken while the command still runs, then is free again."""
    box("slots", "1")
    first = box.submit("sleep 4")
    for _ in range(50):
        if box.job(first).get("pid"):
            break
        time.sleep(0.1)
    runner = subprocess.run(["pgrep", "-f", f"{SCRIPT} _run {first} "], capture_output=True, text=True).stdout.split()
    mine = [int(p) for p in runner
            if str(box.state) in subprocess.run(["ps", "-Eww", "-o", "command=", "-p", p],
                                                capture_output=True, text=True).stdout] or [int(p) for p in runner]
    assert len(mine) == 1
    os.kill(mine[0], signal.SIGKILL)
    assert box.until(first, "lost")["was"] == "running"
    second = box.submit("true", "b")
    time.sleep(0.7)
    assert box.job(second)["state"] == "queued"
    assert "passed" in box("wait", str(second))


def test_changed_source(box):
    repo = box.tmp / "repo"
    repo.mkdir()
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.hooksPath=/dev/null"]
    (repo / "f").write_text("1")
    for args in (["init", "-q"], ["add", "f"], ["commit", "-qm", "x"]):
        subprocess.run([*git, *args], cwd=repo, check=True)
    same = box.submit("sleep 0.3", "repo")
    assert "WARNING" not in box("wait", str(same))
    changed = box.submit("sleep 0.5; echo 2 > f", "repo")
    assert "WARNING" in box("wait", str(changed))


def test_another_repo_inside_is_not_a_change(box):
    repo = box.tmp / "repo"
    repo.mkdir()
    git = "git -c user.name=t -c user.email=t@t -c core.hooksPath=/dev/null"
    subprocess.run(f"{git} init -q && echo 1 > f && {git} add f && {git} commit -qm x", shell=True, cwd=repo, check=True)
    worktree = box.submit("sleep 0.3; git worktree add -q --detach .claude/worktrees/w && touch .claude/worktrees/w/new",
                          "repo")
    assert "WARNING" not in box("wait", str(worktree))
    new_file = box.submit("sleep 0.3; mkdir -p .claude/x && touch .claude/x/new", "repo")
    assert "WARNING" in box("wait", str(new_file))


def fake_xcresulttool(monkeypatch, tests):
    monkeypatch.setattr(jobq.subprocess, "run",
                        lambda cmd, **_: subprocess.CompletedProcess(cmd, 0, json.dumps(tests), ""))


def test_skip_reasons(monkeypatch):
    def case(name, result, *children):
        return {"nodeType": "Test Case", "nodeIdentifier": name, "name": name, "result": result, "children": children}
    message = {"nodeType": "Skip Message", "name": "Test skipped - Signed in on this simulator"}
    suite = {"nodeType": "Test Suite", "name": "S", "result": "Passed", "children": [
        case("S/a()", "Skipped", message), case("S/b()", "Passed"), case("S/c()", "Skipped")]}
    fake_xcresulttool(monkeypatch, {"testNodes": [{"nodeType": "Test Plan", "children": [suite]}]})
    assert jobq.skips("x") == [["S/a()", "Signed in on this simulator"], ["S/c()", ""]]


@pytest.mark.parametrize("state, passed, failed, skips, warns", [
    ("passed", 0, 0, [["S/a()", "Signed in"]], True),
    ("passed", 0, 0, [], True),
    ("passed", 3, 0, [["S/a()", "Signed in"]], False),
    ("failed", 0, 0, [], False),            # a build that failed says so itself
])
def test_a_run_of_nothing_is_not_a_quiet_pass(monkeypatch, tmp_path, state, passed, failed, skips, warns):
    monkeypatch.setattr(jobq, "JOBS", tmp_path)
    (tmp_path / "7").mkdir()
    (tmp_path / "7" / "log").write_text("")
    job = {"id": 7, "state": state, "kind": "xcode", "cmd": ["test"], "label": "A", "ended": 0, "cwd": "/a",
           "summary": {"passed": passed, "failed": failed, "skipped": len(skips), "skips": skips, "failures": []}}
    text = jobq.details(job)
    assert ("WARNING: no test ran" in text) == ("NO TEST RAN" in text) == warns
    assert ("SKIPPED S/a(): Signed in" in text) == bool(skips)
    del job["summary"]["skips"]             # a job recorded by an older version
    assert "SKIPPED" not in jobq.details(job)


def test_no_job_inside_a_job(box):
    i = box.submit(f"{sys.executable} {SCRIPT} run -- true")
    assert box.job(i) and "already inside" in box("wait", str(i), code=1) + box("log", str(i))


# -- the xcodebuild command, with a made up list of simulators

@pytest.fixture
def sims(monkeypatch):
    monkeypatch.setattr(jobq, "simulators", lambda: [{"udid": "SIM-1", "name": "mine"}])


def test_destination_is_replaced(sims):
    cmd = ["-scheme", "A", "-destination", "platform=iOS Simulator,name=iPhone 17,OS=latest", "test"]
    devices, tests = jobq.check_xcodebuild(cmd)
    assert (devices, tests) == (["iPhone 17"], True)
    job = {"kind": "xcode", "cmd": cmd, "tests": tests, "devices": devices, "bundle": "/r"}
    built = jobq.build_command(job, {"iPhone 17": "U"})
    assert built[0] == "xcodebuild"
    assert "platform=iOS Simulator,id=U" in built and not any("name=" in a for a in built)
    assert built[built.index("-resultBundlePath") + 1] == "/r"
    assert built[built.index("-maximum-parallel-testing-workers") + 1] == "2"


@pytest.mark.parametrize("destination", ["platform=macOS", "generic/platform=iOS Simulator", "id=PHONE"])
def test_destination_is_kept(sims, destination):
    cmd = ["-destination", destination, "build"]
    devices, tests = jobq.check_xcodebuild(cmd)
    assert (devices, tests) == ([], False)
    assert jobq.build_command({"kind": "xcode", "cmd": cmd, "tests": False, "devices": []}, {}) \
        == ["xcodebuild", *cmd]


@pytest.mark.parametrize("cmd", [["-scheme", "A", "test"], ["-destination", "id=SIM-1", "test"], ["xcodebuild", "test"],
                                 ["-destination", "platform=iOS Simulator,name=iPhone 17,OS=18.0", "test"]])
def test_refused(sims, cmd):
    with pytest.raises(jobq.Problem):
        jobq.check_xcodebuild(cmd)


def test_split_command():
    assert jobq.split_command(["xcode", "--label", "x", "-scheme", "A", "test"]) \
        == (["xcode", "--label", "x"], ["-scheme", "A", "test"])
    assert jobq.split_command(["run", "--device", "iPhone 17", "--", "ls", "--all"]) \
        == (["run", "--device", "iPhone 17"], ["ls", "--all"])


def test_build_key():
    assert jobq.build_key(["-project", "A.xcodeproj"], "/w1") != jobq.build_key(["-project", "A.xcodeproj"], "/w2")
    assert jobq.build_key(["-project", "A", "-derivedDataPath", "/dd"], "/w1") \
        == jobq.build_key(["-project", "B", "-derivedDataPath", "/dd"], "/w2")
