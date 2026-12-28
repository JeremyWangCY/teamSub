# -*- coding: utf-8 -*-
"""Unit tests for teamsub:// deep-link parsing, session lookup, and loopback IPC."""
from pathlib import Path
import threading
import tempfile
import unittest

import deep_link as DL
from meeting_repository import Session


class DeepLinkParsingTests(unittest.TestCase):
    def test_parse_url_and_stem_variants(self):
        stem = "2026-12-28_100011_54fde0f621e2"
        self.assertEqual(DL.parse_deep_link(f"teamsub://open?session={stem}"), stem)
        self.assertEqual(DL.parse_deep_link(f"teamsub://open?session={stem}.sqlite3"), stem)
        self.assertEqual(DL.parse_deep_link(f"teamsub://open/{stem}"), stem)
        self.assertEqual(DL.parse_deep_link(f"{stem}.sqlite3"), stem)
        self.assertEqual(DL.parse_deep_link(f"{stem}.md"), stem)
        self.assertEqual(DL.parse_deep_link(f'"{stem}"'), stem)

    def test_rejects_unsafe_or_wrong_scheme(self):
        self.assertEqual(DL.parse_deep_link("https://example.com?session=abc"), "")
        self.assertEqual(DL.parse_deep_link("teamsub://open?session=../secret"), "")
        self.assertEqual(DL.parse_deep_link("teamsub://open?session=a/b"), "")
        self.assertEqual(DL.parse_deep_link("teamsub://open"), "")
        self.assertEqual(DL.parse_deep_link(""), "")

    def test_parse_cli_args(self):
        self.assertEqual(
            DL.parse_cli_args(["--register-protocol"]),
            {"register_only": True, "session": ""},
        )
        self.assertEqual(
            DL.parse_cli_args(["--open-url", "teamsub://open?session=2026-12-28_100011_54fde0f621e2"]),
            {"register_only": False, "session": "2026-12-28_100011_54fde0f621e2"},
        )
        self.assertEqual(
            DL.parse_cli_args(["--open-session=2026-12-28_100011_54fde0f621e2.sqlite3"]),
            {"register_only": False, "session": "2026-12-28_100011_54fde0f621e2"},
        )
        self.assertEqual(
            DL.parse_cli_args(["teamsub://open?session=2026-12-28_100011_54fde0f621e2"]),
            {"register_only": False, "session": "2026-12-28_100011_54fde0f621e2"},
        )

    def test_find_session_by_stem(self):
        s1 = Session(Path("2026-12-28_100011_54fde0f621e2.sqlite3"), "Sync", "2026-12-28T10:00:11", 10)
        s2 = Session(Path("2026-12-28_084544_879b00b24679.sqlite3"), "Daily", "2026-12-28T08:45:44", 5)

        def fake_list(_dir):
            return [s1, s2], []

        self.assertEqual(DL.find_session_by_stem(Path("."), "2026-12-28_100011_54fde0f621e2", fake_list), s1)
        self.assertEqual(DL.find_session_by_stem(Path("."), "2026-12-28_100011_54fde0f621e2.sqlite3", fake_list), s1)
        self.assertIsNone(DL.find_session_by_stem(Path("."), "nonexistent", fake_list))

    def test_build_protocol_command(self):
        frozen_cmd = DL.build_protocol_command(executable=r"C:\Apps\TeamSub.exe", frozen=True)
        self.assertTrue(frozen_cmd.endswith('--open-url "%1"'))
        self.assertIn("TeamSub.exe", frozen_cmd)

        src_cmd = DL.build_protocol_command(
            executable=r"C:\Python\python.exe",
            script=r"C:\Src\teamsub.py",
            frozen=False,
        )
        self.assertIn("teamsub.py", src_cmd)
        self.assertTrue(src_cmd.endswith('--open-url "%1"'))


class LoopbackIPCTests(unittest.TestCase):
    def test_ipc_roundtrip_and_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            ipc_file = Path(tmp) / "cache" / "ipc.json"
            received = []
            evt = threading.Event()

            def on_msg(msg):
                received.append(msg)
                evt.set()

            server = DL.IPCServer(ipc_file, on_msg)
            port = server.start()
            try:
                self.assertGreater(port, 0)
                self.assertTrue(ipc_file.is_file())
                ok = DL.send_ipc_command(
                    ipc_file,
                    {"action": "open_session", "session": "2026-12-28_100011_54fde0f621e2"},
                )
                self.assertTrue(ok)
                self.assertTrue(evt.wait(2.0))
                self.assertEqual(received[0]["session"], "2026-12-28_100011_54fde0f621e2")
            finally:
                server.stop()

            self.assertFalse(ipc_file.exists())
            self.assertFalse(DL.send_ipc_command(ipc_file, {"action": "focus"}))


if __name__ == "__main__":
    unittest.main()
