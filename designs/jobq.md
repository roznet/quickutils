# jobq

> Queue for heavy commands (xcodebuild first) on a Mac, so that many agents can work in parallel

## Intent
Many Claude sessions build and test different apps, or worktrees of the same app, at the same time. On 2026-12-28 that
went wrong in two ways:

- **Same app, same simulator**: every project's docs say `name=iPhone 17`, so the runs shared one simulator. The second
  run replaced the app the first was testing: "Test crashed with signal kill before establishing connection". It looks
  like a failing test, not like a collision.
- **Load**: with a simulator per session instead, the load average passed 500 on 18 cores, mostly simulators booting.
  Memory was not the limit.

So: few jobs at a time, each with its own simulator, and asynchronous, because a queued job can outlast the 10 minutes
of an agent's command.

## Usage
`jobq -h` is the reference. `bin/jobq` installs to `~/.local/bin/jobq` (`.syncfiles`). It is one file
without dependencies, so copying it works too.

## How it works
- State in `~/.local/state/jobq` (`$JOBQ_STATE`): `jobs/<n>/` (`job.json`, `log`, `result.xcresult`, `runner.log`),
  `slot-<n>.lock`, `slots` (the count). Finished jobs are deleted after 7 days, at the next submit.
- **No server.** `jobq xcode|run` starts a detached runner process per job. Every 2 seconds the runners look, under
  `queue.lock`, whether it is their turn.
- **Locks are `flock`**, released by the system when a process dies. A runner holds `jobs/<n>/alive`: an active job
  whose lock is free is `lost`. If the command outlived its runner, its slot stays taken until the command ends.
- **Order**: first come, first served, except that a job whose key is in use lets the next ones pass. The key is the
  build folder (or the project) for `xcode`, the current folder for `run`, or `--lock NAME`: two builds in one build
  folder fail with "database is locked".
- **`jobq status` says why each job waits** (`waiting_for`): the running and earlier queued jobs with its key, or a free
  slot. It reuses `may_start`, so a change to the order rules must keep the two in step.
- **Each status line has the kind of job** (`kind`): the xcodebuild action, or the start of the command for `run`.
  passed/failed is the command's exit code; test counts come from the result bundle for `xcode`, from the log for `run`.
- **The first status line has CPU idle and memory free** (`machine`), and swap once 100 MB is used, not the load average: load counts waiting threads, so
  two jobs starting simulators show 140 on 18 cores while the CPU is half idle. Idle is a 1 second `iostat` sample, so
  `jobq status` takes a second longer. Memory free is the
  percentage of `memory_pressure`. Worrying: idle near 0% for many minutes, memory under 10-20%, or swap that grows.
- **Several jobs of one checkout run one after the other**, as they share a build folder: submit the short ones first. A
  job with its own `-derivedDataPath` can run next to a long one, but compiles everything again. `jobq status` gives this
  hint (`parallel_hint`) when a slot is free and only the build folder holds an xcode job back.
- **Simulators**: `jobq-<slot> <device>`, created when first needed, on the newest iOS that has the device. They stay
  booted (the next job starts in seconds instead of a boot) until the slot needs another device. Apps of earlier jobs
  are uninstalled before each job; the keychain and settings stay unless `--erase`.
- Tests get `-maximum-parallel-testing-workers 2` unless the command sets its own: parallel testing clones the
  simulator, so one job could start five.
- Files changed between submit and end give a WARNING on the job: the result may not be of the code submitted. Another
  repo inside the checkout (a worktree in `.claude/worktrees`) doesn't count.
- **Skipped tests are listed with their reason**, and a test job where none passed or failed gets a WARNING and
  `NO TEST RAN`. It still counts as passed (exit 0), as for xcodebuild: a job may skip everything on purpose.

## Decisions
- **One set of slots for every kind of job**, since they compete for the same CPU. Add separate pools only when a kind
  of job needs one.
- **Builds queue too**: compiling uses all cores.
- **Named by device, never by id**: with an id two jobs could share a simulator again, so it is refused.

## With Claude Code
Project docs usually show plain `xcodebuild`, so agents need a push: a PreToolUse hook that denies direct builds and tests
and answers with the `jobq` command. That hook is part of the Claude config, not of this repo.

## Gotchas
- Android emulators are shared by all slots, and the default key of `run` is the folder, so two worktrees could test on
  one emulator at once. Gradle's `connected...Test` tasks get `--lock android-emulator` automatically (`EMULATOR_TASK`);
  other commands that use an emulator must give it.
- `run` has no result bundle: its failures are the log lines that match `ERROR_LINE` and its test counts the last
  lines that match `TALLY_LINES` (swift, pytest, Kotlin and Gradle). Another tool's format needs its pattern there.
  Gradle prints a count only when a test failed.
- A script that picks its own simulator: `jobq run --device 'iPhone 17' -- cmd --device {udid}`.
- Tests: `uv run --with pytest --no-project python -m pytest -q tests/test_jobq.py`
