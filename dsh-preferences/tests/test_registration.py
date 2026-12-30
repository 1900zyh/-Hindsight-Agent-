"""Exercise only disposable Desktop profiles."""

import codecs
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

import registration as reg


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.profile = self.root / "profiles" / "desktop"
        self.profile.mkdir(parents=True)
        self.file = self.profile / "cordis.patch.yml"
        self.lock = self.profile / "package.json.lock"
        self.bundle = self.root / "目录 #1 'quoted'" / "releases"
        self.first, self.second = [self.bundle / version / "plugin.mjs" for version in ("abc", "def")]
        for plugin in (self.first, self.second):
            plugin.parent.mkdir(parents=True)
            plugin.write_bytes(b"export function apply() {}\n")

    def row(self, plugin=None):
        quoted = json.dumps((plugin or self.first).as_posix(), ensure_ascii=False)
        return f"    - id: {reg.PLUGIN_ID}\n      name: {quoted}\n"

    def test_stock_and_existing_patch_round_trip(self):
        for raw in (
            b"# profile\n[]\n", b"[]", b"  [  ]  # after\n", b"[{id: prior}]\n",
            b"- id: prior", b"- id: prior\n\n# last comment\n", b"  - id: prior\n",
            b"---\n- id: prior\n...\n", b"- id: prior\r\n  disabled: !!js 'false'\r\n",
            codecs.BOM_UTF8 + b"# leading\r\n- insert:\r\n    - id: other\r\n      name: 'other'",
        ):
            with self.subTest(raw=raw):
                self.file.write_bytes(raw)
                self.assertIsNone(reg.get_entry(self.profile))
                self.assertTrue(reg.register(self.profile, self.first))
                first = self.file.read_bytes()
                self.assertEqual(first.count(reg.PLUGIN_ID.encode()), 1)
                self.assertEqual(reg.get_entry(self.profile), self.first)
                self.assertFalse(reg.register(self.profile, self.first))
                self.assertEqual(self.file.read_bytes(), first)
                self.assertTrue(reg.register(self.profile, self.second))
                self.assertEqual(self.file.read_bytes(), first.replace(b"/abc/", b"/def/"))
                self.assertEqual(reg.get_entry(self.profile), self.second)
                self.assertTrue(reg.unregister(self.profile, self.second))
                self.assertFalse(reg.unregister(self.profile, self.second))
                self.assertEqual(self.file.read_bytes(), raw)
                self.assertEqual(list(self.profile.iterdir()), [self.file])

    def test_desktop_wrapped_path_round_trip(self):
        # DSH rewrites long double-quoted names with YAML line continuations.
        for newline in ('\n', '\r\n'):
            with self.subTest(newline=repr(newline)):
                prefix = '# preserve\n- id: other\n  config: {enabled: true}\n'
                suffix = '- id: later\n  config: {}\n'
                row = self.row().replace('plugin.mjs', 'pl\\\n        ugin.mjs')
                raw = prefix + '- insert:\n' + row + suffix
                def encode(text):
                    return codecs.BOM_UTF8 + text.replace('\n', newline).encode()
                self.file.write_bytes(encode(raw))
                self.assertEqual(reg.get_entry(self.profile), self.first)
                self.assertFalse(reg.register(self.profile, self.first))
                self.assertEqual(self.file.read_bytes(), encode(raw))
                self.assertTrue(reg.register(self.profile, self.second, expected=self.first))
                self.assertEqual(self.file.read_bytes(), encode(prefix + '- insert:\n' + self.row(self.second) + suffix))
                self.file.write_bytes(encode(raw))
                self.assertTrue(reg.unregister(self.profile, self.first))
                self.assertEqual(self.file.read_bytes(), encode(prefix + suffix))

    def test_unsafe_wrapped_names_are_not_accepted(self):
        own = '- insert:\n' + self.row()
        for name in (r'pl\nugin.mjs', r'pl\0ugin.mjs', 'pl\\\n\n        ugin.mjs'):
            with self.subTest(name=name):
                original = own.replace('plugin.mjs', name).encode()
                self.file.write_bytes(original)
                with self.assertRaises(reg.RegistrationError):
                    reg.get_entry(self.profile)
                with self.assertRaises(reg.RegistrationError):
                    reg.register(self.profile, self.second)
                self.assertEqual(self.file.read_bytes(), original)

    def test_no_patch_or_empty_patch(self):
        self.assertIsNone(reg.get_entry(self.profile))
        self.assertFalse(reg.unregister(self.profile, self.first))
        self.assertFalse(self.file.exists())
        for raw in (None, b"", b"# keep\n"):
            with self.subTest(raw=raw):
                if raw is not None:
                    self.file.write_bytes(raw)
                self.assertTrue(reg.register(self.profile, self.first))
                loaded = yaml.safe_load(self.file.read_bytes())
                self.assertEqual(loaded, [{"insert": [{"id": reg.PLUGIN_ID, "name": self.first.as_posix()}]}])
                self.assertTrue(reg.unregister(self.profile, self.first))
                self.assertEqual(yaml.safe_load(self.file.read_bytes()), [])
                if raw:
                    self.assertTrue(self.file.read_bytes().startswith(raw))

    def test_shared_insert_and_later_user_changes_are_preserved(self):
        before = "- insert:\n    - id: previous\n      name: 'prior'\n"
        after = "# following\n    - id: following\n      name: other\n- id: other\n"
        self.file.write_bytes((before + self.row() + after).encode())
        self.assertTrue(reg.register(self.profile, self.second))
        self.assertEqual(self.file.read_bytes(), (before + self.row(self.second) + after).encode())
        self.assertTrue(reg.unregister(self.profile, self.second))
        self.assertEqual(self.file.read_bytes(), (before + after).encode())
        reg.register(self.profile, self.first)
        with self.file.open("ab") as f:
            f.write(b"# user changes\n- id: later\n")
        reg.unregister(self.profile, self.first)
        self.assertEqual(self.file.read_bytes(), (before + after).encode() + b"# user changes\n- id: later\n")

    def test_stale_update_rollback_and_removal_leave_new_release_alone(self):
        reg.register(self.profile, self.first, expected=None)
        reg.register(self.profile, self.second, expected=self.first)
        latest = self.file.read_bytes()
        for stale in (self.first, None):
            with self.assertRaises(reg.RegistrationError):
                reg.register(self.profile, self.first, expected=stale)
        with self.assertRaises(reg.RegistrationError):
            reg.unregister(self.profile, self.first)
        self.assertEqual(self.file.read_bytes(), latest)
        self.assertFalse(self.lock.exists())

    def test_missing_module_can_still_be_unregistered(self):
        reg.register(self.profile, self.first)
        self.first.unlink()
        self.assertEqual(reg.get_entry(self.profile), self.first)
        with self.assertRaises(reg.RegistrationError):
            reg.register(self.profile, self.first)
        self.assertTrue(reg.unregister(self.profile, self.first))

    def test_foreign_entries_and_unsafe_input_are_not_modified_or_printed(self):
        foreign = self.root / "other" / "releases" / "abc" / "plugin.mjs"
        own = "- insert:\n" + self.row()
        cases = [
            "- insert:\n" + self.row(foreign), "- insert:\n" + self.row(self.root / "other.mjs"),
            "- insert:\n" + self.row(Path("relative.mjs")), own + own,
            own + f"- id: {reg.PLUGIN_ID}\n  disabled: true\n", own + "      config: {}\n",
            own + "      name: other\n", "- insert: {}\n", "{}\n", "[]\n---\n[]\n",
            "- id: [private-value\n", "- insert: [bad]\n", "- id: A\n  id: B\n",
            "- insert:\n    - id: group\n      group: true\n      config:\n"
            + "\n".join("    " + line for line in self.row().splitlines()),
            "- id: prior\n  config: &rows\n" + self.row()
            + "    - id: other\n      name: other\n- insert: *rows\n",
        ]
        for number, case in enumerate(cases):
            with self.subTest(case=number):
                original = ("# private-value\n" + case).encode()
                self.file.write_bytes(original)
                for action in (reg.register, reg.unregister):
                    with self.assertRaises(reg.RegistrationError) as err:
                        action(self.profile, self.first)
                    self.assertNotIn("private-value", str(err.exception))
                    self.assertEqual(self.file.read_bytes(), original)
                    self.assertFalse(self.lock.exists())

    def test_read_only_patch(self):
        self.file.write_bytes(b"[]\n")
        self.file.chmod(stat.S_IREAD)
        try:
            with self.assertRaises(reg.RegistrationError):
                reg.register(self.profile, self.first)
            self.assertEqual(self.file.read_bytes(), b"[]\n")
            self.assertEqual(list(self.profile.iterdir()), [self.file])
        finally:
            self.file.chmod(stat.S_IREAD | stat.S_IWRITE)

    def test_package_lock_and_failed_replace_leave_original_untouched(self):
        self.file.write_bytes(b"[]\n")
        self.lock.write_bytes(b"999999\n")
        with self.assertRaises(reg.RegistrationError):
            reg.register(self.profile, self.first)
        self.assertEqual(self.lock.read_bytes(), b"999999\n")
        self.lock.unlink()

        def fail(temp, destination):
            self.assertEqual(destination, self.file)
            self.assertEqual(temp.parent, self.profile)
            self.assertEqual(self.lock.read_text().strip(), str(os.getpid()))
            raise PermissionError("private-value")

        with patch.object(reg.os, "replace", side_effect=fail):
            with self.assertRaises(reg.RegistrationError) as err:
                reg.register(self.profile, self.first)
        self.assertNotIn("private-value", str(err.exception))
        self.assertEqual(self.file.read_bytes(), b"[]\n")
        self.assertEqual(list(self.profile.iterdir()), [self.file])

    def test_external_modification_is_not_overwritten(self):
        self.file.write_bytes(b"[]\n")
        real_fsync = os.fsync

        def concurrent_write(fd):
            real_fsync(fd)
            self.file.write_bytes(b"- id: external\n")

        with patch.object(reg.os, "fsync", side_effect=concurrent_write):
            with self.assertRaises(reg.RegistrationError):
                reg.register(self.profile, self.first)
        self.assertEqual(self.file.read_bytes(), b"- id: external\n")
        self.assertEqual(list(self.profile.iterdir()), [self.file])


if __name__ == "__main__":
    unittest.main()
