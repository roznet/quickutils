"""play.py: which app it acts on, the production guards, and the notes and images it sends. No network."""
import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "bin" / "play.py"
_spec = importlib.util.spec_from_file_location("play", SCRIPT)
play = importlib.util.module_from_spec(_spec)
sys.modules["play"] = play
_spec.loader.exec_module(play)


class FakePlay(play.Play):
    """One edit whose GETs come from `answers`; records what is written."""

    def __init__(self, app, answers=None, dry_run=False):
        self.app, self.package, self.dry_run = app, app.package, dry_run
        self.edit_id, self.read_only = None, False
        self.answers = {"/edits/e1/details": {"defaultLanguage": "en-GB"}, **(answers or {})}
        self.sent = []

    def request(self, method, path, upload=False, **kwargs):
        if (method, path) == ("POST", "/edits"):
            return {"id": "e1"}
        if method == "GET":
            return self.answers[path]
        self.sent.append((method, path, kwargs.get("json")))
        return {}


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "app/android/app").mkdir(parents=True)
    (tmp_path / "app/android/app/build.gradle.kts").write_text('versionCode = 7\nversionName = "1.2"\n')
    (tmp_path / "release-notes").mkdir()
    (tmp_path / "release-notes/android-1.2.txt").write_text("- notes\n")
    (tmp_path / "release-notes/android-1.2.fr-FR.txt").write_text("- français\n")
    return tmp_path


def load(repo, toml='[play]\npackage = "com.example.app"\n'):
    (repo / "release.toml").write_text(toml)
    return play.App.load(repo)


def parse(*argv):
    return play.build_parser().parse_args(argv)


def test_config_defaults_and_overrides(repo):
    app = load(repo)
    assert app.package == "com.example.app"
    assert app.screenshots == repo / "app/android/play/listing/default"
    assert app.env_files == [repo / ".env"]
    app = load(repo, 'env_files = ["a", "b"]\n[play]\npackage = "p"\nandroid_dir = "droid"\nscreenshots_dir = "shots"\n')
    assert (app.listing, app.screenshots) == (repo / "droid/play/listing", repo / "shots")
    assert app.env_files == [repo / "a", repo / "b"]
    with pytest.raises(SystemExit, match="no package"):
        load(repo, "[appstore]\n")


def test_a_worktree_never_uses_the_checkout_around_it(repo):
    load(repo)
    inner = repo / "worktrees" / "old"
    inner.mkdir(parents=True)
    assert play.find_repo(inner) == repo
    (inner / ".git").write_text("gitdir: elsewhere")
    with pytest.raises(SystemExit, match="no release.toml"):
        play.find_repo(inner)


@pytest.mark.parametrize("argv, message", [
    (["promote", "--from", "closed", "--to", "production", "--full"], "--yes-production"),
    (["promote", "--from", "closed", "--to", "production", "--yes-production"], "staged rollout"),
    (["upload", "--track", "production"], "--yes-production"),
    (["rollout", "--complete"], "--yes-production")])
def test_production_needs_to_be_asked_for(repo, argv, message):
    fake, args = FakePlay(load(repo)), parse(*argv)
    with pytest.raises(SystemExit, match=message):
        play.COMMANDS[args.command](fake, args)
    assert fake.sent == []


def test_upload_dry_run_uses_the_apps_files(repo, capsys):
    app = load(repo)
    app.aab.parent.mkdir(parents=True)
    app.aab.write_bytes(b"x")
    fake = FakePlay(app, dry_run=True)
    play.cmd_upload(fake, parse("upload", "--dry-run"))
    assert "1.2 (7) [7] completed, notes in en-GB, fr-FR" in capsys.readouterr().out
    assert [(m, p) for m, p, _ in fake.sent] == [("POST", "/edits/e1:validate"), ("DELETE", "/edits/e1")]


def test_promote_takes_the_newest_release_and_can_replace_its_notes(repo):
    releases = [{"name": "old", "versionCodes": ["6"], "status": "completed"},
                {"name": "new", "versionCodes": ["7"], "status": "completed",
                 "releaseNotes": [{"language": "en-GB", "text": "test build"}]}]
    notes = str(repo / "release-notes/android-1.2.txt")
    for extra, text in (([], "test build"), (["--notes-file", notes], "- notes")):
        fake = FakePlay(load(repo), {"/edits/e1/tracks/internal": {"releases": releases}})
        play.cmd_promote(fake, parse("promote", "--from", "internal", "--to", "closed", *extra))
        method, path, body = fake.sent[0]
        assert (method, path) == ("PUT", "/edits/e1/tracks/alpha")
        assert (body["releases"][0]["name"], body["releases"][0]["releaseNotes"][0]["text"]) == ("new", text)


def test_notes_over_the_limit_are_refused(repo):
    (repo / "release-notes/android-1.2.fr-FR.txt").write_text("x" * 501)
    with pytest.raises(SystemExit, match="fr-FR release notes are 501"):
        play.load_notes(repo / "release-notes/android-1.2.txt", "en-GB", None)


def test_images_come_from_the_configured_folder(repo):
    app = load(repo, '[play]\npackage = "p"\nscreenshots_dir = "shots"\n')
    (repo / "shots/phone").mkdir(parents=True)
    (repo / "shots/phone/01.png").write_bytes(b"png")
    fake = FakePlay(app)
    with fake.edit():
        play.upload_images(fake, "en-GB", app.listing / "default")
    assert [(m, p) for m, p, _ in fake.sent][:2] == [
        ("DELETE", "/edits/e1/listings/en-GB/phoneScreenshots"), ("POST", "/edits/e1/listings/en-GB/phoneScreenshots")]
