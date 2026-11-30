#!/usr/bin/env python3
"""cub's manifest and its one --version line name the same version."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = re.compile(r'^version:\s*(\S+)\s*$', re.M)
PRINTED = re.compile(r'^\s*print\("(cub ([0-9]+\.[0-9]+\.[0-9]+) [^"\\]*)"\)$', re.M)


def manifest_versions(root=ROOT):
    path = root / 'src' / 'wolf.pkg'
    return MANIFEST.findall(path.read_text()) if path.is_file() else []


def printed_lines(root=ROOT):
    return PRINTED.findall((root / 'src' / 'cub.lu').read_text())


class Version(unittest.TestCase):
    def test_the_manifest_names_one_version(self):
        self.assertEqual(len(manifest_versions()), 1, 'src/wolf.pkg names %d versions, not one' % len(manifest_versions()))

    def test_the_program_writes_one_version_line(self):
        self.assertEqual(len(printed_lines()), 1, 'src/cub.lu writes %d version lines, not one' % len(printed_lines()))

    def test_the_two_agree(self):
        named, written = manifest_versions(), printed_lines()
        self.assertEqual(named[:1], [line[1] for line in written][:1],
                         'src/wolf.pkg names %s, src/cub.lu prints %s' % (named, [line[1] for line in written]))


if __name__ == '__main__':
    unittest.main()
