"""Tests for check_main_version.py."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_main_version as cmv  # noqa: E402


class CheckMainVersion(unittest.TestCase):
    def test_final_passes(self):
        self.assertEqual(cmv.main(["--version", "1.2.3"]), 0)
        self.assertEqual(cmv.main(["--version", "0.6"]), 0)

    def test_prerelease_fails(self):
        for v in ("1.2.3a1", "1.2.3b2", "1.2.3rc1"):
            self.assertEqual(cmv.main(["--version", v]), 1, v)

    def test_dev_post_not_final(self):
        for v in ("1.2.3.dev1", "1.2.3.post1", "1.2.3rc1.dev0"):
            self.assertEqual(cmv.main(["--version", v]), 1, v)


if __name__ == "__main__":
    unittest.main()
