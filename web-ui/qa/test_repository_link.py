"""Offline checks for the shared Hindsight header."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build


class RepositoryLinkTests(unittest.TestCase):
    upstream = b'https://github.com/vectorize-io/hindsight'
    project = b'https://github.com/1900zyh/-Hindsight-Agent-'
    anchor = b'"a",{href:"%s",target:"_blank",rel:"noopener noreferrer"'

    def test_desktop_loading_and_menu_links_only(self):
        links = (self.anchor % self.upstream + b',children:"GitHub"}') * 3
        other = self.upstream + b'/issues'
        result = build.repository_link(links + other)
        self.assertEqual(result, links.replace(self.upstream, self.project) + other)
        self.assertEqual(build.repository_link(result), result)

    def test_pre_rendered_link_and_repeat_build(self):
        html = b'<a href="%s" target="_blank" rel="noopener noreferrer">GitHub</a>'
        result = build.repository_link(html % self.upstream, html=True)
        self.assertEqual(result, html % self.project)
        self.assertEqual(build.repository_link(result, html=True), result)

    def test_unexpected_or_mixed_links_stop_the_build(self):
        old, new = self.anchor % self.upstream, self.anchor % self.project
        for data in (b'', old * 2, old * 4, old * 2 + new):
            with self.assertRaises(ValueError):
                build.repository_link(data)


if __name__ == '__main__':
    unittest.main()
