# -*- coding: utf-8 -*-
"""本地模型发现与状态判定：验证「丢进 models 目录即用」与便携模式路径解析。"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import local_llm  # noqa: E402


class LocalModelStatusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {"TEAMSUB_DATA_DIR": str(self.root)})
        self.env.start()
        self.min_patch = mock.patch.object(local_llm, "MIN_MODEL_BYTES", 1024)
        self.min_patch.start()
        self.models = self.root / "local_llm" / "models"
        self.models.mkdir(parents=True)
        self.bin = self.root / "local_llm" / "bin"
        self.bin.mkdir(parents=True)
        (self.bin / "llama-server.exe").write_bytes(b"stub")

    def tearDown(self):
        self.min_patch.stop()
        self.env.stop()
        self.tmp.cleanup()

    def _gguf(self, name, size=4096):
        p = self.models / name
        p.write_bytes(b"\0" * size)
        return p

    def test_portable_root_follows_data_dir(self):
        self.assertEqual(local_llm._local_root(), self.root / "local_llm")

    def test_builtin_model_is_detected(self):
        self._gguf("Hy-MT2-1.8B-Q4_K_M.gguf")
        st = local_llm.model_status("hy-mt2-1.8b-q4")
        self.assertTrue(st["ready"])
        self.assertTrue(st["builtin"])
        self.assertEqual(st["alias"], "hy-mt2-1.8b")

    def test_user_imported_model_is_usable(self):
        """用户自己放的 gguf，不改名也能直接用。"""
        self._gguf("MyOwn-Qwen-Q4.gguf")
        st = local_llm.model_status("hy-mt2-1.8b-q4")
        self.assertTrue(st["ready"])
        self.assertFalse(st["builtin"])
        self.assertEqual(st["alias"], "MyOwn-Qwen-Q4")
        self.assertEqual(st["path"].name, "MyOwn-Qwen-Q4.gguf")

    def test_partial_download_is_not_ready(self):
        self._gguf("Hy-MT2-1.8B-Q4_K_M.gguf", size=100)
        st = local_llm.model_status("hy-mt2-1.8b-q4")
        self.assertFalse(st["ready"])
        self.assertFalse(st["model_ok"])

    def test_missing_model_reports_not_ready(self):
        st = local_llm.model_status("hy-mt2-1.8b-q4")
        self.assertFalse(st["ready"])
        self.assertIsNone(st["path"])

    def test_missing_runtime_blocks_ready(self):
        self._gguf("Hy-MT2-1.8B-Q4_K_M.gguf")
        (self.bin / "llama-server.exe").unlink()
        st = local_llm.model_status("hy-mt2-1.8b-q4")
        self.assertTrue(st["model_ok"])
        self.assertFalse(st["server_ok"])
        self.assertFalse(st["ready"])

    def test_find_model_file_prefers_builtin_name(self):
        self._gguf("AAA-other.gguf")
        self._gguf("Hy-MT2-1.8B-Q4_K_M.gguf")
        found = local_llm._find_model_file("hy-mt2-1.8b-q4")
        self.assertEqual(found.name, "Hy-MT2-1.8B-Q4_K_M.gguf")

    def test_find_model_file_matches_by_stem(self):
        self._gguf("AAA-other.gguf")
        self._gguf("zzz-target.gguf")
        found = local_llm._find_model_file("zzz-target")
        self.assertEqual(found.name, "zzz-target.gguf")


if __name__ == "__main__":
    unittest.main()
