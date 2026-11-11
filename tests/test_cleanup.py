"""Offline checks that cleanup stays within its explicitly requested scope."""
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from feishu_skill.ops.cleanup import cleanup_temps


class CleanupTests(unittest.TestCase):
    def run_cleanup(self, apply=False, include_legacy=False):
        client = Mock()
        old = str(int(time.time() - 90000))
        items = [
            {"name": "append-temp", "type": "docx", "token": "old", "modified_time": old},
            {"name": "append-temp", "type": "docx", "token": "recent", "modified_time": str(int(time.time()))},
            {"name": "append-temp-notes", "type": "docx", "token": "user-doc", "modified_time": old},
            {"name": "port-temp", "type": "folder", "token": "folder", "modified_time": old},
            {"name": "insert-temp", "type": "docx", "token": "unknown-age"},
        ]
        root = [{"name": "port-temp", "type": "docx", "token": "legacy", "modified_time": old}]
        with patch("feishu_skill.md_parser.find_temp_folder", return_value="temp-folder"), \
             patch("feishu_skill.ops.cleanup._list_folder", return_value=items), \
             patch("feishu_skill.ops.cleanup._list_root", return_value=root) as list_root:
            result = cleanup_temps(client, apply=apply, include_legacy=include_legacy)
        return client, result, list_root

    def test_default_only_previews_old_exact_names(self):
        client, result, root = self.run_cleanup()
        client.delete.assert_not_called()
        root.assert_not_called()
        self.assertTrue(result["dry_run"])
        self.assertEqual([x["token"] for x in result["candidates"]], ["old"])

    def test_apply_leaves_recent_unknown_and_unrelated_files(self):
        client, result, root = self.run_cleanup(apply=True)
        client.delete.assert_called_once_with("/open-apis/drive/v1/files/old?type=docx")
        self.assertEqual(result["total_deleted"], 1)
        root.assert_not_called()

    def test_legacy_requires_separate_opt_in(self):
        client, result, root = self.run_cleanup(apply=True, include_legacy=True)
        self.assertEqual(result["total_deleted"], 2)
        self.assertEqual(client.delete.call_count, 2)
        root.assert_called_once()


if __name__ == "__main__":
    unittest.main()
