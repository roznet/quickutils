# quickutils

Small command-line tools for managing Macs, config files and development. The two that matter most:

- **`bin/syncfiles.py`** copies config files between git repos and their live location, secrets included. Several
  machines depend on it.
- **`bin/jobq`** queues heavy commands (builds, tests) on a Mac shared by many agents. Design: `designs/jobq.md`.

The README documents each tool. Update it when a command or an option changes.

## Test

```bash
uv run --with pytest --no-project python -m pytest -q tests                   # all, about 30 s
uv run --with pytest --no-project python -m pytest -q tests/test_jobq.py      # one file
```

There is no CI, so run them before each commit. The encrypted-file tests are skipped without `sops` and `age`: say so if
they were.

## Things that bite

- **The tools that run are copies in `~/.local/bin`**, not this checkout. After a change is committed, install it from
  the repo root: `syncfiles.py push`, then again with `--execute`. Without `--execute` it only prints.
- **`syncfiles.py` overwrites live config files.** Keep the dry run as the default, and test on temporary folders, never
  on real config.
- **Never print a decrypted secret**, in output, errors or tests.
- **`jobq` is in use while you change it.** Other sessions have jobs running, so the files in its state folder must stay
  readable by the old and the new version. Tests use their own `JOBQ_STATE`.
- **Each tool is one file without dependencies**, so that copying it is enough to install it.
- `syncfiles.py` has a `__version__` (the date): change it with each change of behaviour.

## Git

Default branch `main`, no pull requests: commit there directly. The repo is public: no host names, keys or personal
paths in code, tests or samples.
