from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from scripts import odk, setup_modular as modular
from scripts.rd_modulaire import payload
from scripts.odk_core.config import ROOT, VERSION

class AuditFollowup(TestCase):
    def test_readme_version_matches_config(self):
        self.assertIn('ODK '+VERSION, (ROOT/'README.md').read_text(encoding='utf-8').splitlines()[1])

    def test_change_and_addition_without_private_name(self):
        old={'_internal/Qt.dll':'a','_internal/old.dll':'b'}
        with patch.object(modular,'native_inventory',return_value={'_internal/Qt.dll':'c','_internal/private-person.db':'d'}):
            result=odk.runtime_difference(modular,payload,Path('.'),old)
        self.assertEqual(result['runtime_first_differing_file'],'_internal/Qt.dll')
        self.assertEqual((result['runtime_changed_count'],result['runtime_missing_count'],result['runtime_added_count']),(1,1,1))
        self.assertNotIn('private-person',str(result))

    def test_metadata_change_is_distinct(self):
        old={'_internal/Qt.dll':'a'}
        with patch.object(modular,'native_inventory',return_value=old):
            result=odk.runtime_difference(modular,payload,Path('.'),old)
        self.assertEqual(result['runtime_difference'],'metadata_or_payload_changed')
        self.assertNotIn('runtime_first_differing_file',result)

    def test_invalid_inventory_keeps_known_file_evidence(self):
        with TemporaryDirectory() as t:
            root=Path(t); (root/'_internal').mkdir(); (root/'_internal'/'Qt.dll').write_bytes(b'changed')
            with patch.object(modular,'native_inventory',side_effect=ValueError('C:/PRIVATE')):
                result=odk.runtime_difference(modular,payload,root,{'_internal/Qt.dll':'a','../private':'x'})
            self.assertEqual(result['runtime_first_differing_file'],'_internal/Qt.dll')
            self.assertNotIn('PRIVATE',str(result)); self.assertNotIn(str(root),str(result))
