import unittest
import struct
from datetime import datetime, timezone

from orbit.collectors import sources


class SourceParserTests(unittest.TestCase):
    def test_filetime_zero_is_unknown(self):
        self.assertIsNone(sources._filetime_to_unix(0))

    def test_filetime_epoch(self):
        self.assertAlmostEqual(sources._filetime_to_unix(sources.FILETIME_EPOCH_DIFF), 0.0, places=4)

    def test_mru_list_ex_order_and_terminator(self):
        raw = struct.pack("<iii", 3, 1, -1)
        self.assertEqual(sources._decode_mru_list_ex(raw), [3, 1])

    def test_mru_list_ex_truncated_tail_is_ignored(self):
        raw = struct.pack("<i", 4) + b"\x01\x02"
        self.assertEqual(sources._decode_mru_list_ex(raw), [4])

    def test_mru_name_utf16(self):
        self.assertEqual(sources._parse_mru_name("rapport.docx\0".encode("utf-16-le")), "rapport.docx")

    def test_shell_link_rejects_short_data(self):
        result = sources.parse_shell_link(b"\x00" * 20)
        self.assertIsNone(result["local_base_path"])
        self.assertIsNone(result["access_time"])

    def test_shell_link_rejects_bad_header(self):
        data = bytearray(80)
        struct.pack_into("<I", data, 0, 0x1234)
        result = sources.parse_shell_link(bytes(data))
        self.assertIsNone(result["local_base_path"])

    def test_shell_link_reads_local_base_path(self):
        target = b"C:\\Temp\\demo.txt\x00"
        header = bytearray(76)
        struct.pack_into("<I", header, 0, 0x4C)
        struct.pack_into("<I", header, 20, 0x2)  # HAS_LINKINFO
        link_info = bytearray(28 + len(target))
        struct.pack_into("<I", link_info, 0, len(link_info))
        struct.pack_into("<I", link_info, 4, 28)
        struct.pack_into("<I", link_info, 8, 0x1)  # VolumeIDAndLocalBasePath
        struct.pack_into("<I", link_info, 16, 28)
        link_info[28:] = target
        result = sources.parse_shell_link(bytes(header + link_info))
        self.assertEqual(result["local_base_path"], target[:-1].decode("ascii"))

    def test_executable_is_not_claimed_as_run(self):
        category, note = sources.classify_entry(r"C:\\Temp\\outil.exe", 0, True)
        self.assertEqual(category, sources.CAT_APP)
        self.assertIn("ne prouve pas", note)

    def test_jump_lists_are_not_imported_without_activity_timestamp(self):
        self.assertEqual(sources.scan_jumplists(":memory:"), 0)


if __name__ == "__main__":
    unittest.main()
