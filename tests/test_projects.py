# -*- coding: utf-8 -*-
"""项目文件夹存储、迁移、批量移动与重命名/删除回归测试。"""
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from caption_store import CaptionStore
import meeting_repository as MR


class ProjectFolderTests(unittest.TestCase):
    def test_create_list_move_rename_and_delete_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. 创建带项目的会议与未分组会议
            s1 = CaptionStore(root, "Ebus 评审", project="Ebus EU/US 12M")
            s1.upsert({"name": "Alice", "text": "Check HV harness.", "ts": datetime.now()}, "Alice", "10:00:00")
            p1 = s1.path.with_suffix(".sqlite3")
            s1.close()

            s2 = CaptionStore(root, "日常例会")
            s2.upsert({"name": "Bob", "text": "Hello.", "ts": datetime.now()}, "Bob", "10:05:00")
            p2 = s2.path.with_suffix(".sqlite3")
            s2.close()

            sessions, errors = MR.list_sessions(root)
            self.assertEqual(errors, [])
            by_path = {s.path.resolve(): s for s in sessions}
            self.assertEqual(by_path[p1.resolve()].project, "Ebus EU/US 12M")
            self.assertEqual(by_path[p2.resolve()].project, "")

            # 2. 更改历史会议所属项目
            MR.set_session_project(p2, "Ebus EU/US 12M")
            sessions, _ = MR.list_sessions(root)
            self.assertTrue(all(s.project == "Ebus EU/US 12M" for s in sessions))
            self.assertIn("项目：Ebus EU/US 12M", p2.with_suffix(".md").read_text(encoding="utf-8"))

            # 3. 重命名项目文件夹（同步更新目录下所有归属会议）
            n = MR.rename_project_in_sessions(root, "Ebus EU/US 12M", "Ebus 12M")
            self.assertEqual(n, 2)
            sessions, _ = MR.list_sessions(root)
            self.assertTrue(all(s.project == "Ebus 12M" for s in sessions))

            # 4. 删除项目文件夹（不删会议，全部安全归回未分组）
            n = MR.rename_project_in_sessions(root, "Ebus 12M", "")
            self.assertEqual(n, 2)
            sessions, _ = MR.list_sessions(root)
            self.assertEqual(len(sessions), 2)
            self.assertTrue(all(s.project == "" for s in sessions))


if __name__ == "__main__":
    unittest.main()
