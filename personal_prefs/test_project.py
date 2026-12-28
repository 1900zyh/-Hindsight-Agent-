"""Offline tests with a disposable home, registry, and Git metadata."""

import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

if __package__:
    from . import project
else:
    import project


class ProjectTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())) / "用户 #1"
        self.config = self.home / "coding-agent.json"
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.enterContext(patch.dict(os.environ, CODEX_HOME=str(self.home), HINDSIGHT_CONFIG=str(self.config)))
        self.a = self.folder("A/项目")
        self.b = self.folder("B/项目")
        self.sub = self.folder("A/项目/src")

    def folder(self, name):
        path = self.home / name
        path.mkdir(parents=True)
        return path

    def mapping(self, pairs):
        cfg = {"mapPathToBank": {str(self.home): "ignored"},
               "harnesses": {"codex": {"mapPathToBank": pairs}}}
        self.config.write_text(json.dumps(cfg), encoding="utf-8-sig")

    def registry(self, home, pairs):
        state = home / "state_10.sqlite"
        with closing(sqlite3.connect(state)) as db:
            db.execute("CREATE TABLE project_roots(project_id TEXT, path TEXT)")
            db.executemany("INSERT INTO project_roots VALUES (?,?)", [(key, str(path)) for key, path in pairs])
            db.commit()
        return state

    def test_directory_fallback_distinguishes_identical_names(self):
        a = project.key(str(self.a))
        self.assertRegex(a, r"^[a-f0-9]{64}$")
        self.assertEqual(a, project.key(self.a.as_posix().upper()))
        self.assertNotEqual(a, project.key(str(self.b)))
        self.assertFalse(list(self.home.glob("state_*")))

    def test_longest_mapping_and_aliases_ignore_other_configuration(self):
        self.mapping({"~/A": "parent", self.a.as_posix().upper(): "alias", str(self.b): "alias"})
        (self.a / ".git").write_text("broken", encoding="utf-8")
        with patch.object(project.sqlite3, "connect", side_effect=AssertionError):
            a = project.key(str(self.sub))
            self.assertEqual(a, project.key(str(self.b)))
            self.assertNotEqual(a, project.key(str(self.a.parent)))
            self.assertNotEqual(a, project.key(str(self.folder("A/项目2"))))

    def test_worktree_main_mapping_and_direct_override(self):
        link = self.folder("A/项目/.git/worktrees/topic")
        (link / "commondir").write_text("../..\n", encoding="utf-8")
        (self.b / ".git").write_text(f"gitdir: {link.as_posix()}\n", encoding="utf-8")
        other = self.folder("B/项目/docs")
        with patch.object(project.sqlite3, "connect", side_effect=AssertionError):
            self.assertEqual(project.key(str(self.sub)), project.key(str(other)))
            self.mapping({str(self.a): "main"})
            self.assertEqual(project.key(str(self.sub)), project.key(str(other)))
            self.mapping({str(self.a): "main", str(self.b): "override"})
            self.assertNotEqual(project.key(str(self.sub)), project.key(str(other)))

    def test_latest_registry_only_project_roots_longest_match(self):
        for version, paths in [(9, [self.home]), (10, [self.home, self.a])]:
            with closing(sqlite3.connect(self.home / f"state_{version}.sqlite")) as db:
                db.execute("CREATE TABLE project_roots(path TEXT)")
                db.executemany("INSERT INTO project_roots VALUES (?)", [(str(p),) for p in paths])
                db.commit()
        with patch.object(project.sqlite3, "connect", wraps=sqlite3.connect) as connect:
            a = project.key(str(self.a))
            self.assertEqual(a, project.key(str(self.sub)))
            self.assertNotEqual(a, project.key(str(self.b)))
            self.assertEqual(project.key(str(self.b)), project.key(str(self.b.parent)))
            for call in connect.call_args_list:
                self.assertTrue(call.args[0].endswith("state_10.sqlite?mode=ro"))
                self.assertTrue(call.kwargs["uri"])

    def test_default_codex_home_can_be_a_verified_local_junction(self):
        import _winapi

        os.environ.pop("CODEX_HOME")
        local = self.folder("local-codex")
        link = self.home / ".codex"
        _winapi.CreateJunction(str(local), str(link))
        self.assertIsNone(project._state())
        path = self.registry(local, [("one", self.a)])
        self.assertEqual(project._state(), path)
        self.assertEqual(project.key(str(self.a)), project.key(str(self.sub)))
        with self.assertRaises(ValueError):
            project.key(str(link))  # Only the home itself may be a junction.
        with patch.object(os, "readlink", return_value=r"\\?\UNC\host\share"), \
                patch.object(project.sqlite3, "connect", side_effect=AssertionError):
            with self.assertRaises(ValueError):
                project.key(str(self.a))

    def test_unmapped_codex_roots_share_an_owner_and_ignore_other_harnesses(self):
        other = self.folder("unrelated")
        state = self.registry(self.home, [("same", self.a), ("same", self.b), ("another", other)])
        routes = {"mapPathToBank": {str(self.a): "foreign-a", str(self.b): "foreign-b", str(other): "foreign-a"}}
        cfg = {**routes, "harnesses": {"other-client": routes, "codex": {}}}
        self.config.write_text(json.dumps(cfg), encoding="utf-8")
        key = project.key(str(self.a))
        self.assertEqual(key, project.key(str(self.sub)))
        self.assertEqual(key, project.key(str(self.b)))
        self.assertNotEqual(key, project.key(str(other)))
        moved = self.folder("renamed")
        with closing(sqlite3.connect(state)) as db:
            db.execute("UPDATE project_roots SET path=? WHERE path=?", (str(moved), str(self.a)))
            db.commit()
        self.assertEqual(key, project.key(str(moved)))

    def test_ambiguous_registered_project_cannot_supply_an_observation(self):
        self.registry(self.home, [("one", self.a), ("two", self.a.as_posix().upper())])
        with self.assertRaises(ValueError):
            project.key(str(self.sub))

    def test_bad_paths_and_remote_git_pointer_do_not_leak(self):
        (self.a / ".git").write_text(r"gitdir: \\host\share\git", encoding="utf-8")
        for raw in [None, "", "x", "https://host", self.a.as_uri(), r"\\host\share\path",
                    str(self.home / "missing"), str(self.a / ".git"), str(self.a), str(self.a / ".."),
                    str(self.b) + ".", str(self.b) + " "]:
            with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, "^Cannot identify local project$"):
                project.key(raw)

    def test_bare_repository_cannot_create_extra_votes(self):
        (self.a / "HEAD").touch()
        (self.a / "refs").mkdir()
        (self.a / "objects").mkdir()
        with self.assertRaises(ValueError):
            project.key(str(self.sub))

    def test_conflicting_routes_and_bad_registry_fail_closed(self):
        self.mapping({str(self.a): "one", self.a.as_posix().upper(): "two"})
        with self.assertRaises(ValueError):
            project.key(str(self.a))
        (self.home / "state_1.sqlite").write_bytes(b"invalid")
        with self.assertRaises(ValueError):
            project.key(str(self.b))


if __name__ == "__main__":
    unittest.main()
