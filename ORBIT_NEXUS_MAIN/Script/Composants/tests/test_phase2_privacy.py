"""Phase 2: lexical exclusions must not be bypassed by ambiguous paths."""
import unittest
from orbit.core.privacy import Rules
from orbit.collectors.details import prepare_vlc_values


class WindowsPathExclusions(unittest.TestCase):
    def setUp(self):
        self.rules = Rules.parse(r'dossier:C:\Private')

    def test_extended_drive_alias(self):
        self.assertTrue(self.rules.excludes(r'\\?\C:\Private\secret.txt'))
        self.assertFalse(self.rules.excludes(r'\\?\C:\Public\ok.txt'))

    def test_extended_unc_alias(self):
        rules = Rules.parse(r'dossier:\\server\share\Private')
        self.assertTrue(rules.excludes(r'\\?\UNC\server\share\Private\secret.txt'))
        self.assertFalse(rules.excludes(r'\\?\UNC\server\share\Public\ok.txt'))

    def test_extended_rule_matches_normal_path(self):
        rules = Rules.parse(r'dossier:\\?\C:\Private')
        self.assertTrue(rules.excludes(r'C:\Private\secret.txt'))

    def test_relative_paths_have_unknown_scope(self):
        for path in (r'Private\secret.txt', r'C:secret.txt', r'\Private\secret.txt'):
            with self.subTest(path=path):
                self.assertTrue(self.rules.excludes(path))

    def test_ambiguous_names_fail_closed(self):
        for path in (r'C:\Private.\secret.txt', r'C:\Private \secret.txt',
                     r'C:\Private\.. \secret.txt', r'\\.\C:\Private\secret.txt',
                     r'\\?\Volume{00000000-0000-0000-0000-000000000000}\secret.txt'):
            with self.subTest(path=path):
                self.assertTrue(self.rules.excludes(path))

    def test_ambiguous_rules_rejected(self):
        for path in (r'C:\Private.', r'\\.\C:\Private', r'C:\PRIVAT~1'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                Rules.parse('dossier:'+path)

    def test_regular_paths_preserve_behavior(self):
        self.assertFalse(self.rules.excludes(r'C:\Private2\ok.txt'))
        self.assertFalse(self.rules.excludes(r'D:\Private\ok.txt'))
        self.assertTrue(self.rules.excludes(r'c:/private/sub/../secret.txt'))
        self.assertFalse(Rules().excludes(r'\relative'))

    def test_vlc_reference_integration(self):
        batch = prepare_vlc_values([r'C:\Private.\secret.mp4', r'C:\Public\ok.mp4'], self.rules)
        self.assertEqual(len(batch.rows), 1)
        self.assertEqual(batch.rows[0][1], r'C:\Public\ok.mp4')

    def test_application_aliases_with_win32_trailing_characters(self):
        rules=Rules.parse('app:secret.exe')
        for path in (r'C:\Public\Secret.EXE.', r'C:\Public\secret.exe ', r'C:\Public\secret.exe::$DATA'):
            with self.subTest(path=path):
                self.assertTrue(rules.excludes(path))
        self.assertTrue(rules.excludes(name='secret.exe.'))
        self.assertFalse(rules.excludes(r'C:\Public\other.exe'))
        self.assertFalse(rules.excludes(r'C:\Public\secret.exe.txt'))
