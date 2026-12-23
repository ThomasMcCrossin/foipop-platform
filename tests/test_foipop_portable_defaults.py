"""No machine-specific defaults or realistic phone numbers in tracked source."""

from __future__ import annotations

import importlib
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "ns-government-watch" / "scripts"
sys.path.insert(0, str(SCRIPTS))
HERE = Path(__file__).resolve().relative_to(ROOT).as_posix()
W = "ns-government-watch/cloudflare/foipop-public-worker"

# path -> why that file may look up the home directory
HOME_LOOKUP_ALLOWED = {
    "ns-government-watch/scripts/foipop_runtime_paths.py": "detects data left in the old home locations",
    "ns-government-watch/schema/migrations/_migration_guard.py": "deny-list: refuses the old canonical path",
    f"{W}/scripts/live_d1_adoption.py": "finds an installed wrangler CLI",
}
# Synthetic user names that privacy tests feed in as strings that must be rejected.
FAKE_USERS = {"private", "operator"}


def tracked_lines():
    names = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    for name in names.splitlines():
        if name == HERE or name.endswith("package-lock.json"):
            continue
        try:
            text = (ROOT / name).read_text(encoding="utf-8")
        except (UnicodeDecodeError, FileNotFoundError):
            continue
        for number, line in enumerate(text.splitlines(), 1):
            yield name, number, line


def offenders(pattern, *, allowed=(), accept=lambda match: False):
    regex = re.compile(pattern)
    return [f"{name}:{number}: {match.group(0)}" for name, number, line in tracked_lines() if name not in allowed
            for match in regex.finditer(line) if not accept(match)]


@pytest.mark.parametrize("pattern", [r"(~|\$HOME|\$\{HOME\})/NS-FOI", r"HOME\b[^\n]{0,20}/ ?\"?NS-FOI",
                                     r"gdrive:NS-FOI", r"ns-foi-corpus-backup", r"process\.env\.HOME\b"])
def test_no_personal_default(pattern):
    # the resolver names the old checkout only to detect data left there
    assert offenders(pattern, allowed={"ns-government-watch/scripts/foipop_runtime_paths.py"}) == []


def test_home_lookups_are_allowlisted():
    assert offenders(r"Path\.home\(\)|\bhomedir\(", allowed=HOME_LOOKUP_ALLOWED) == []


def test_no_literal_home_directory():
    assert offenders(r"/home/([a-z_][a-z0-9_-]*)", accept=lambda m: m.group(1) in FAKE_USERS) == []


# Nova Scotia codes are matched even unseparated; elsewhere a separator is required so
# identifiers, hashes and amounts are not read as phone numbers.
PHONE_PATTERNS = [
    r"(?<!\d)\(?(?:902|782|802)\)?[-. ]?(?!555)\d{3}[-. ]?\d{4}(?!\d)",
    r"(?<![\w$,.])(?:\([2-9]\d\d\) ?|[2-9]\d\d[-. ])(?!555)[2-9]\d\d[-. ]\d{4}(?![\w-])",
]
# domain -> why it may appear after an "@"
EMAIL_DOMAINS_ALLOWED = {
    "anthropic.com": "commit co-author trailer",
    "novascotia.ca": "the public government domain whose records are published",
    "novascotla.ca": "deliberate OCR misspelling of it, under test",
}


@pytest.mark.parametrize("pattern", PHONE_PATTERNS)
def test_no_realistic_phone_numbers(pattern):
    assert offenders(pattern) == []


def test_email_domains_are_reserved_for_examples():
    """``.test`` and ``.invalid`` are not listed, so they always pass."""
    pattern = (r"@((?:[A-Za-z0-9-]+\.)+(?:com|ca|net|org|gov|edu|info|biz|io|co|us|uk))(?![\w-])")

    def reserved(match):
        domain = match.group(1).lower()
        return domain in EMAIL_DOMAINS_ALLOWED or "example" in domain.split(".")[:-1]

    assert offenders(pattern, accept=reserved) == []


@pytest.fixture
def paths(monkeypatch, tmp_path):
    module = importlib.import_module("foipop_runtime_paths")
    for name in ("FOIPOP_ARTIFACTS_ROOT", "FOIPOP_STATE_ROOT", "NS_FOI_CANONICAL_DB", "FOIPOP_ARCHIVE_REMOTE",
                 "FOIPOP_BACKUP_UNIT", "XDG_STATE_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path / "repo")
    monkeypatch.setattr(module, "SHARED_ROOT", tmp_path / "repo")
    monkeypatch.setattr(module, "LEGACY_HOME", tmp_path / "home")
    return module


CASES = [
    ("artifacts_root", "FOIPOP_ARTIFACTS_ROOT", ".artifacts", "ns-government-watch-artifacts"),
    ("canonical_database", "NS_FOI_CANONICAL_DB", "ns-government-watch/data/ns-government-watch-v1.sqlite",
     "NS-FOI/ns-government-watch/data/ns-government-watch-v1.sqlite"),
]


@pytest.mark.parametrize("function,env,default,legacy", CASES)
def test_resolver_refuses_to_start_empty_beside_old_data(paths, monkeypatch, tmp_path, function, env, default, legacy):
    resolve = getattr(paths, function)
    assert resolve() == tmp_path / "repo" / default
    (tmp_path / "home" / legacy).mkdir(parents=True)
    with pytest.raises(SystemExit, match=env):
        resolve()
    (tmp_path / "repo" / default).mkdir(parents=True)
    assert resolve() == tmp_path / "repo" / default
    monkeypatch.setenv(env, str(tmp_path / "chosen"))
    assert str(resolve()).startswith(str(tmp_path / "chosen"))


def test_two_checkouts_share_one_publish_journal(paths, monkeypatch, tmp_path):
    seen = set()
    for clone in ("clone-a", "clone-b"):
        monkeypatch.setattr(paths, "REPO_ROOT", tmp_path / clone)
        monkeypatch.setattr(paths, "SHARED_ROOT", tmp_path / clone)
        seen.add(paths.compact_publish_journal_root())
    assert seen == {tmp_path / "home/.local/state/ns-foi-compact-publish"}
    monkeypatch.setenv("FOIPOP_STATE_ROOT", str(tmp_path / "chosen"))
    assert paths.compact_publish_journal_root() == tmp_path / "chosen/ns-foi-compact-publish"


def test_publish_journal_ignores_xdg_so_every_run_takes_one_lock(paths, monkeypatch, tmp_path):
    # An interactive shell may set XDG_STATE_HOME while a timer or SSH job does not.
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    assert paths.compact_publish_journal_root() == tmp_path / "home/.local/state/ns-foi-compact-publish"


@pytest.mark.parametrize("function,env", [("artifacts_root", "FOIPOP_ARTIFACTS_ROOT"),
                                          ("compact_publish_journal_root", "FOIPOP_STATE_ROOT"),
                                          ("canonical_database", "NS_FOI_CANONICAL_DB")])
def test_relative_override_is_rejected(paths, monkeypatch, function, env):
    monkeypatch.setenv(env, "relative/place")
    with pytest.raises(SystemExit, match=f"{env} must be an absolute path"):
        getattr(paths, function)()


def test_dangling_symlink_at_the_old_location_still_refuses(paths, tmp_path):
    (tmp_path / "home").mkdir()
    (tmp_path / "home/ns-government-watch-artifacts").symlink_to(tmp_path / "unmounted")
    with pytest.raises(SystemExit, match="FOIPOP_ARTIFACTS_ROOT"):
        paths.artifacts_root()


@pytest.mark.parametrize("location", ["env", "repo", "shared", "home/NS-FOI", "symlink", "hardlink"])
def test_every_canonical_database_needs_a_backup(paths, monkeypatch, tmp_path, location):
    sync = importlib.import_module("sync_new_foipop_releases")
    monkeypatch.setattr(paths, "SHARED_ROOT", tmp_path / "shared")
    parts = paths.CANONICAL_DATABASE_PARTS
    env_db = tmp_path / "elsewhere/canon.sqlite"
    monkeypatch.setenv("NS_FOI_CANONICAL_DB", str(env_db))
    db = env_db if location in ("env", "symlink", "hardlink") else (tmp_path / location).joinpath(*parts)
    db.parent.mkdir(parents=True)
    db.write_bytes(b"untouched")
    if location in ("symlink", "hardlink"):
        alias = tmp_path / "alias.sqlite"
        alias.symlink_to(db) if location == "symlink" else os.link(db, alias)
        db = alias
    work = tmp_path / "work"
    work.mkdir()
    (work / "delta_manifest.json").write_text('{"delta": []}')
    with pytest.raises(sync.SyncError, match="FOIPOP_BACKUP_UNIT"):
        sync.promote_stage(db, work, dry_run=False)
    assert db.read_bytes() == b"untouched"


def test_scratch_database_needs_no_backup(paths, tmp_path):
    sync = importlib.import_module("sync_new_foipop_releases")
    work = tmp_path / "work"
    work.mkdir()
    (work / "delta_manifest.json").write_text('{"delta": []}')
    assert sync.promote_stage(tmp_path / "scratch.sqlite", work, dry_run=False)["ready_assets"] == 0


# every script with a --database/--db flag that defaults to the canonical database
DATABASE_CLIS = [
    ("sync_new_foipop_releases", "--database"),
    ("import_foipop_corpus", "--database"),
    ("rebuild_search_projection", "--database"),
    ("render_page_images_avif", "--db"),
    ("backfill_foipop_public_representations", "--database"),
    ("export_foipop_text_artifacts", "--database"),
    ("export_foipop_public_site_projection", "--database"),
    ("rescue_foipop_empty_pages", "--database"),
    ("report_foipop_public_projection_freshness", "--database"),
    ("audit_foipop_badge_honesty", "--database"),
    ("build_compact_successor_release", "--db"),
    ("build_foipop_record_conversion_census", "--database"),
]


@pytest.mark.parametrize("name,flag", DATABASE_CLIS)
def test_every_database_default_goes_through_the_resolver(name, flag):
    source = (SCRIPTS / f"{name}.py").read_text()
    assert "runtime_paths.canonical_database()" in source
    assert not re.search(r'"data" / "ns-government-watch-v1\.sqlite"', source)


def test_env_database_reaches_a_script_at_use_time(monkeypatch, tmp_path):
    sync = importlib.import_module("sync_new_foipop_releases")
    seen = []
    monkeypatch.setattr(sync, "discover", lambda db, work, **kwargs: seen.append(db) or sys.exit(0))
    monkeypatch.setenv("NS_FOI_CANONICAL_DB", str(tmp_path / "canon.sqlite"))
    with pytest.raises(SystemExit):
        sync.main(["--stages", "discover", "--work-dir", str(tmp_path / "work")])
    assert seen == [tmp_path / "canon.sqlite"]


def test_linked_worktrees_share_one_state_root(paths, tmp_path):
    main, linked = tmp_path / "main", tmp_path / "linked"
    admin = main / ".git/worktrees/linked"
    admin.mkdir(parents=True)
    linked.mkdir()
    (admin / "commondir").write_text("../..\n")
    (linked / ".git").write_text(f"gitdir: {admin}\n")
    assert paths.shared_checkout_root(linked) == main
    assert paths.shared_checkout_root(main) == main


def test_sync_lock_follows_the_database_not_the_checkout(tmp_path):
    sync = importlib.import_module("sync_new_foipop_releases")
    real = tmp_path / "data" / "v1.sqlite"
    real.parent.mkdir()
    real.touch()
    (tmp_path / "alias.sqlite").symlink_to(real)
    assert sync.default_lock(tmp_path / "alias.sqlite") == sync.default_lock(real) == Path(f"{real}.sync.lock")


def test_unset_backup_unit_and_archive_remote_fail_closed(paths):
    sync = importlib.import_module("sync_new_foipop_releases")
    with pytest.raises(sync.SyncError, match="FOIPOP_BACKUP_UNIT"):
        sync.backup_age_hours(None)
    with pytest.raises(SystemExit, match="FOIPOP_ARCHIVE_REMOTE"):
        paths.archive_remote(None)


def test_promote_without_backup_unit_is_refused(paths, tmp_path):
    sync = importlib.import_module("sync_new_foipop_releases")
    work = tmp_path / "work"
    work.mkdir()
    (work / "delta_manifest.json").write_text('{"delta": []}')
    with pytest.raises(sync.SyncError, match="FOIPOP_BACKUP_UNIT"):
        sync.promote_stage(tmp_path / "v1.sqlite", work, dry_run=False, require_backup=True)


def load_adoption():
    spec = importlib.util.spec_from_file_location(
        "portable_adoption", ROOT / "ns-government-watch/schema/migrations/canonical_staged_adoption.py")
    adoption = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = adoption
    spec.loader.exec_module(adoption)
    return adoption


def test_adoption_without_backup_timer_unit_is_refused():
    adoption = load_adoption()
    with pytest.raises(adoption.AdoptionRefused, match="FOIPOP_BACKUP_TIMER_UNIT"):
        adoption.require_backup_timer_unit(None)


@pytest.mark.parametrize("answer,refused", [("loaded", False), ("masked", False), ("not-found", True), ("", True)])
def test_adoption_refuses_a_timer_unit_systemd_does_not_know(monkeypatch, tmp_path, answer, refused):
    adoption = load_adoption()
    fake = tmp_path / "systemctl"
    fake.write_text(f"#!/bin/sh\necho {answer}\n")
    fake.chmod(0o755)
    monkeypatch.setattr(adoption, "SYSTEMCTL_BIN", str(fake))
    if refused:
        with pytest.raises(adoption.AdoptionRefused, match="typo.timer"):
            adoption.require_backup_timer_unit("typo.timer")
    else:
        assert adoption.require_backup_timer_unit("typo.timer") == "typo.timer"


def test_migration_guard_rejects_a_relative_canonical_path(monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "portable_guard", ROOT / "ns-government-watch/schema/migrations/_migration_guard.py")
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    monkeypatch.setenv("NS_FOI_CANONICAL_DB", "relative/canon.sqlite")
    with pytest.raises(ValueError, match="NS_FOI_CANONICAL_DB must be an absolute path"):
        guard.canonical_candidate_paths()
