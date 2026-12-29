import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hud"))
import telemetry  # noqa: E402


class TelemetryTests(unittest.TestCase):
    def test_scan_temp_files_filters_stale_and_seen(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fresh = root / "model.bin.crdownload"
            fresh.write_bytes(b"1234567890")

            seen = root / "already-tracked.part"
            seen.write_bytes(b"abc")

            stale = root / "old.tmp"
            stale.write_bytes(b"xyz")
            old_ts = time.time() - 600
            os.utime(stale, (old_ts, old_ts))

            seen_set = {str(seen.resolve()).lower()}
            items = telemetry.scan_temp_files(root, seen_set, max_age_s=90)
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["name"], "model.bin")
            self.assertEqual(items[0]["receivedBytes"], 10)
            self.assertEqual(items[0]["source"], "File")

    def test_scan_downloads_without_browsers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "archive.zip.part").write_bytes(b"hello")
            items = telemetry.scan_downloads(downloads_dir=root, include_browsers=False)
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["name"], "archive.zip")

    def test_read_cpu_temp_c_contract(self):
        val = telemetry.read_cpu_temp_c()
        if val is not None:
            self.assertIsInstance(val, float)
            self.assertGreaterEqual(val, 20.0)
            self.assertLessEqual(val, 115.0)


if __name__ == "__main__":
    unittest.main()
