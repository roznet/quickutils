# quickutils

Small command-line tools for managing Macs, config files and development. The ones that matter most:

- **`bin/syncfiles.py`** copies config files between git repos and their live location, secrets included. Several
  machines depend on it.
- **`bin/jobq`** queues heavy commands (builds, tests) on a Mac shared by many agents. Design: `designs/jobq.md`.
- **`bin/asc.py`** and **`bin/play.py`** release apps to the App Store and Google Play. Several app repos and their
  release skills call them, each with a `release.toml` at its root (format: `asc.py --help`).

The README documents each tool. Update it when a command or an option changes.

## Test

```bash
uv run --with pytest --with 'pyjwt[crypto]' --with requests --with python-dotenv --with google-auth \
  --no-project python -m pytest -q tests                                       # all, about 30 s
uv run --with pytest --no-project python -m pytest -q tests/test_jobq.py      # one file
```

Only `test_asc.py` and `test_play.py` need the other `--with`. There is no CI, so run the tests before each commit. The
encrypted-file tests are skipped without `sops` and `age`: say so if they were.

## Things that bite

- **The tools that run are copies in `~/.local/bin`**, not this checkout. After a change is committed, install it from
  the repo root: `syncfiles.py push`, then again with `--execute`. Without `--execute` it only prints.
- **`syncfiles.py` overwrites live config files.** Keep the dry run as the default, and test on temporary folders, never
  on real config.
- **Never print a decrypted secret**, in output, errors or tests.
- **`jobq` is in use while you change it.** Other sessions have jobs running, so the files in its state folder must stay
  readable by the old and the new version. Tests use their own `JOBQ_STATE`.
- **Each tool is one file without dependencies**, so that copying it is enough to install it. `asc.py` and `play.py`
  are single files too, but need libraries: `uv` reads their pinned versions at the top of the script. To update them,
  move `exclude-newer` as well, to a date at least a week old. `find_repo` is the same in both: change it in both.
- **`asc.py` and `play.py` act on real stores.** Test with the fakes in `tests/`, then `status` and `--dry-run` from an
  app's checkout. Never run `submit` or `reply --execute`, or write to production, to test. A change of `release.toml`'s format or of an
  option must keep the app repos' files and skills working.
- `syncfiles.py` has a `__version__` (the date): change it with each change of behaviour.

## Git

Default branch `main`, no pull requests: commit there directly. The repo is public: no host names, keys or personal
paths in code, tests or samples.
