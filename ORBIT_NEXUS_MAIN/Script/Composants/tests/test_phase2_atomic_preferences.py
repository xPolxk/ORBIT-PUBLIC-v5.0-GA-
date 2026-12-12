"""Failed configuration publication must not expose stale private temp files."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from orbit.core import storage, chrome_sync
from orbit.collectors import sources


class AtomicPreferenceFailures(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        p = patch.object(storage, 'DATA_DIR', self.root); p.start(); self.addCleanup(p.stop)
        p = patch.object(sources, 'EXCLUSIONS', sources.Rules()); p.start(); self.addCleanup(p.stop)

    def assert_failed_publication(self, name, save):
        target = self.root / name
        target.write_text('old', encoding='utf-8')
        with patch('os.replace', side_effect=PermissionError('synthetic')):
            with self.assertRaises(PermissionError): save()
        self.assertEqual(target.read_text(encoding='utf-8'), 'old')
        self.assertEqual(list(self.root.iterdir()), [target])

    def test_exclusion_failure_keeps_previous_rules_and_no_temps(self):
        old = sources.EXCLUSIONS
        self.assert_failed_publication('exclusions.txt', lambda: storage.save_privacy_rules('app:secret.exe'))
        self.assertIs(sources.EXCLUSIONS, old)

    def test_idle_failure_keeps_previous_file_and_no_temps(self):
        self.assert_failed_publication('idle_minutes.txt', lambda: storage.save_idle_minutes(10))

    def test_chrome_failure_keeps_previous_consent_and_no_temps(self):
        self.assert_failed_publication('chrome_sync.json', lambda: chrome_sync.save(self.root, chrome_sync.Settings(domains=('private.example',))))
