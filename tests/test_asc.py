"""asc.py: which app it acts on, and that `submit` ships only what was named. No network."""
import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "bin" / "asc.py"
_spec = importlib.util.spec_from_file_location("asc", SCRIPT)
asc = importlib.util.module_from_spec(_spec)
sys.modules["asc"] = asc  # @dataclass looks its module up
_spec.loader.exec_module(asc)

CONFIG = """
env_files = [".env", ".env.secrets"]
[appstore]
team_id = "TEAM123456"
[appstore.apps.phone]
bundle_id = "com.example.phone"
[appstore.apps.both]
bundle_id = "com.example.both"
platforms = ["ios", "macos"]
[appstore.apps.desk]
bundle_id = "com.example.desk"
platforms = ["macos"]
"""


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for name in ("ASC_APP_ID", "ASC_BUNDLE_ID", "ASC_TEAM_ID"):
        monkeypatch.delenv(name, raising=False)
    key = tmp_path / "key.p8"
    key.write_text("not a key")
    monkeypatch.setenv("ASC_KEY_ID", "KEY")
    monkeypatch.setenv("ASC_ISSUER_ID", "ISSUER")
    monkeypatch.setenv("ASC_KEY_P8_PATH", str(key))
    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    (root / "release.toml").write_text(CONFIG)
    return root


def config(repo, app=None, platform=None):
    return asc.AscConfig.from_env(asc.load_target(repo, app, platform)[0])


# -- release.toml -----------------------------------------------------------

def test_found_from_a_subfolder(repo):
    (repo / "app" / "ios").mkdir(parents=True)
    assert asc.find_repo(repo / "app" / "ios") == repo


def test_a_worktree_never_uses_the_checkout_around_it(repo):
    inner = repo / ".claude" / "worktrees" / "old"
    inner.mkdir(parents=True)
    (inner / ".git").write_text("gitdir: elsewhere")
    with pytest.raises(SystemExit, match="no release.toml"):
        asc.find_repo(inner)


def test_first_app_and_platform_are_the_default(repo):
    target, env_files = asc.load_target(repo, None, None)
    assert (target.app, target.bundle_id, target.platform) == ("phone", "com.example.phone", "IOS")
    assert env_files == [".env", ".env.secrets"]
    assert asc.load_target(repo, "both", None)[0].platform == "IOS"
    assert asc.load_target(repo, "both", "macos")[0].platform == "MAC_OS"
    assert asc.load_target(repo, "desk", None)[0].platform == "MAC_OS"


@pytest.mark.parametrize("app, platform, message", [
    ("nope", None, "unknown app"), ("phone", "macos", "not on macos"), ("desk", "ios", "not on ios")])
def test_wrong_target_is_refused(repo, app, platform, message):
    with pytest.raises(SystemExit, match=message):
        asc.load_target(repo, app, platform)


def test_id_overrides_are_for_the_default_app_only(repo, monkeypatch):
    monkeypatch.setenv("ASC_APP_ID", "111")
    monkeypatch.setenv("ASC_BUNDLE_ID", "com.example.other")
    assert (config(repo).app_id, config(repo).bundle_id) == ("111", "com.example.other")
    desk = config(repo, "desk")
    assert (desk.app_id, desk.bundle_id) == (None, "com.example.desk")


@pytest.mark.parametrize("argv", [
    ["--app", "both", "--platform", "macos", "status"],
    ["status", "--app", "both", "--platform", "macos"],
    ["--app", "both", "status", "--platform", "macos"]])
def test_target_before_or_after_the_subcommand(argv):
    args = asc.build_parser().parse_args(argv)
    assert (args.app, args.platform) == ("both", "macos")


# -- a fake App Store Connect ------------------------------------------------

class FakeAsc(asc.Asc):
    """Answers GETs by path prefix, and records every other request."""

    def __init__(self, config, answers, dry_run=False):
        super().__init__(config, dry_run)
        self._app_id = "app1"
        self.answers, self.sent = answers, []

    def request(self, method, path, *, params=None, body=None):
        if method != "GET":
            self.sent.append((method, path))
            return {"data": {"id": "new1"}}
        for prefix, answer in self.answers.items():
            if path.startswith(prefix):
                return answer(params) if callable(answer) else answer
        raise AssertionError(f"unexpected GET {path}")


def build_row(bid, pre):
    return {"id": bid, "attributes": {"version": "14", "processingState": "VALID"},
            "relationships": {"preReleaseVersion": {"data": {"id": pre}}}}


def test_find_build_matches_version_and_platform(repo):
    # One Xcode target for two platforms: the same version and build number on both.
    builds = {"data": [build_row("old", "p0"), build_row("phone", "p1"), build_row("mac", "p2")],
              "included": [
                  {"id": i, "type": "preReleaseVersions", "attributes": {"version": v, "platform": p}}
                  for i, v, p in (("p0", "1.5", "IOS"), ("p1", "1.6", "IOS"), ("p2", "1.6", "MAC_OS"))]}
    for platform, expected in (("ios", "phone"), ("macos", "mac")):
        fake = FakeAsc(config(repo, "both", platform), {"/builds": builds})
        assert fake.find_build("1.6", "14")["id"] == expected
        assert fake.find_build("1.7", "14") is None


def submission(items, drafts=True):
    return {
        "/reviewSubmissions/": {"data": [
            {"relationships": {"appStoreVersion": {"data": {"id": i} if i else None}}} for i in items]},
        "/reviewSubmissions": lambda p: {"data": [{"id": "draft1"}] if drafts and p["filter[state]"] == "READY_FOR_REVIEW"
                                         else []},
    }


@pytest.mark.parametrize("items", [["ver1", "ver2"], ["ver2"], ["ver1", None]])
def test_submit_refuses_a_draft_holding_anything_else(repo, items):
    fake = FakeAsc(config(repo), submission(items))
    with pytest.raises(SystemExit, match="something other than this version"):
        fake.submit_version("ver1")
    assert fake.sent == []


def test_submit_reuses_its_own_draft_and_fills_a_new_one(repo):
    fake = FakeAsc(config(repo), submission(["ver1"]))
    assert fake.submit_version("ver1") == "draft1"
    assert fake.sent == [("PATCH", "/reviewSubmissions/draft1")]
    fake = FakeAsc(config(repo), submission([], drafts=False))
    assert fake.submit_version("ver1") == "new1"
    assert [m for m, _ in fake.sent] == ["POST", "POST", "PATCH"]


# -- main, end to end but for the requests -----------------------------------

def run(repo, monkeypatch, *argv):
    """Runs main in the repo; returns the requests that were sent."""
    made = []

    def factory(cfg, dry_run=False):
        made.append(FakeAsc(cfg, {"/apps/app1/appStoreVersions": {"data": []}}, dry_run))
        return made[-1]
    monkeypatch.setattr(asc, "Asc", factory)
    monkeypatch.chdir(repo)
    monkeypatch.setattr(sys, "argv", ["asc.py", *argv])
    try:
        asc.main()
    finally:
        sent = [r for a in made for r in a.sent]
        run.sent = sent
    return sent


@pytest.mark.parametrize("extra, message", [
    (["--notes-file", "missing.txt"], "notes file not found"),
    (["--text", "- x", "--archive", "missing.xcarchive"], "archive not found"),
    (["--text", "- x", "--screenshots", "missing"], "screenshot directory not found")])
def test_stage_changes_nothing_when_a_local_file_is_wrong(repo, monkeypatch, extra, message):
    with pytest.raises(SystemExit, match=message):
        run(repo, monkeypatch, "stage", "--version", "1.6", "--build", "14", *extra)
    assert run.sent == []


def test_upload_never_prints_the_key(repo, monkeypatch, capsys):
    archive = repo / "A.xcarchive"
    archive.mkdir()
    monkeypatch.setenv("ASC_KEY_ID", "ABCDE67890")
    monkeypatch.setenv("ASC_ISSUER_ID", "1234-issuer")
    cfg = config(repo)
    asc.upload_archive(cfg, archive, dry_run=True)
    dry = capsys.readouterr().out

    def refuse(cmd, **_):       # xcodebuild starts its output with its own command line
        return asc.subprocess.CompletedProcess(cmd, 1, " ".join(cmd), "no profile")
    monkeypatch.setattr(asc.subprocess, "run", refuse)
    with pytest.raises(SystemExit, match="no profile") as failure:
        asc.upload_archive(cfg, archive)
    for text in (dry, str(failure.value)):
        assert "<ASC_KEY_ID>" in text and "<ASC_ISSUER_ID>" in text and "<ASC_KEY_P8_PATH>" in text
        assert not any(v in text for v in ("ABCDE67890", "1234-issuer", str(cfg.key_path)))


def test_screenshots_are_refused_for_the_mac(repo, monkeypatch):
    with pytest.raises(SystemExit):
        run(repo, monkeypatch, "screenshots", "--app", "desk")


def test_locale_notes(repo):
    notes = repo / "ios-1.6.txt"
    notes.write_text("- main\n")
    (repo / "ios-1.6.fr-FR.txt").write_text("- français\n")
    (repo / "ios-1.6.old draft.txt").write_text("x")
    args = asc.build_parser().parse_args(["set-notes", "--notes-file", str(notes)])
    assert asc.load_notes(args) == "- main"
    assert asc.load_locale_notes(args) == {"fr-FR": "- français"}


# -- what blocks a submit ----------------------------------------------------

def _version(v="1.27"):
    return {"id": "ver1", "attributes": {"versionString": v}}


def _build(bid="b35", number="35", state="VALID"):
    return {"id": bid, "attributes": {"version": number, "processingState": state}}


def _locs(*texts):
    return [{"attributes": {"locale": f"l{i}", "whatsNew": t}} for i, t in enumerate(texts)]


def _check(**over):
    kw = dict(
        version=_version(),
        state="PREPARE_FOR_SUBMISSION",
        attached=_build(),
        expected_build=_build(),
        localizations=_locs("- notes"),
        want_version="1.27",
        want_build="35",
    )
    kw.update(over)
    return asc.submit_blockers(**kw)


def test_matching_version_passes():
    assert _check() == []


@pytest.mark.parametrize(
    "over, fragment",
    [
        ({"version": None}, "no editable version"),
        ({"want_version": "1.28"}, "not 1.28"),
        ({"state": "INVALID_BINARY"}, "cannot be submitted"),
        ({"attached": None}, "no build is attached"),
        ({"want_build": "36"}, "not 36"),
        # Same build number, but it belongs to another marketing version.
        ({"expected_build": _build(bid="other")}, "is not the 1.27 (35) build"),
        ({"expected_build": None}, "is not the 1.27 (35) build"),
        ({"attached": _build(state="PROCESSING")}, "not VALID"),
        ({"attached": _build(state=None)}, "not VALID"),
        ({"localizations": _locs("- notes", "  ")}, "What's New is empty for l1"),
        ({"localizations": []}, "no localizations"),
    ],
)
def test_each_mismatch_blocks(over, fragment):
    problems = _check(**over)
    assert any(fragment in p for p in problems), problems


def test_rejected_version_can_be_resubmitted():
    assert _check(state="REJECTED") == []
