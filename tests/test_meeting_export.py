# -*- coding: utf-8 -*-
"""Meeting export filename sanitization, collision avoidance, and configurable export dir tests."""
from datetime import datetime
from pathlib import Path
import tempfile
import unittest

import meeting_export as ME
import translator


class MeetingExportNamingTests(unittest.TestCase):
    def test_resolve_export_dir_empty_and_custom(self):
        self.assertEqual(translator.Config().export_dir, '')
        self.assertIsNone(ME.resolve_export_dir(''))
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'exports' / 'sub'
            resolved = ME.resolve_export_dir(str(target))
            self.assertEqual(resolved, target)
            self.assertTrue(target.is_dir())

    def test_meeting_titles_with_brackets_and_slashes(self):
        self.assertEqual(
            ME.default_export_filename(
                '[Project A][Bi-weekly] Architecture topics discussion',
                'md',
                started='2026-12-25T10:00:36',
            ),
            '[Project A][Bi-weekly] Architecture topics discussion_2026-12-25.md',
        )
        self.assertEqual(
            ME.default_export_filename(
                'Platform Harness discussion',
                'md',
                started='2026-12-24T16:01:16',
            ),
            'Platform Harness discussion_2026-12-24.md',
        )
        self.assertEqual(
            ME.default_export_filename(
                'EU-Platform 12/8M Weekly meeting',
                'md',
                started='2026-12-24T11:04:44',
            ),
            'EU-Platform 12-8M Weekly meeting_2026-12-24.md',
        )

    def test_sanitize_illegal_chars_whitespace_dots_and_length(self):
        self.assertEqual(
            ME.sanitize_filename('  A\\B/C:D*E?F"G<H>I|J   __  K...  '),
            'A-B-C-D-E-F-G-H-I-J _ K',
        )
        self.assertEqual(ME.sanitize_filename('CON'), '')
        self.assertEqual(ME.sanitize_filename('   ...   '), '')
        long_title = 'X' * 150
        self.assertEqual(len(ME.sanitize_filename(long_title, max_len=120)), 120)

    def test_fallback_when_title_missing(self):
        dt = datetime(2026, 12, 25, 10, 5, 9)
        self.assertEqual(
            ME.default_export_filename('', 'srt', now=dt),
            '会议记录_20261225_100509.srt',
        )
        self.assertEqual(
            ME.default_export_filename('   ', 'txt', now=dt),
            '会议记录_20261225_100509.txt',
        )

    def test_extracts_date_from_records_when_started_missing(self):
        recs = [{'ts': datetime(2026, 12, 24, 16, 1, 16), 'text': 'hi'}]
        self.assertEqual(
            ME.default_export_filename('Platform Harness discussion', 'md', records=recs),
            'Platform Harness discussion_2026-12-24.md',
        )

    def test_collision_avoidance_appends_time_then_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            title = 'EU-Platform 12/8M Weekly meeting'
            started = '2026-12-24T11:04:44'

            first = ME.default_export_filename(title, 'md', started=started, export_dir=folder)
            self.assertEqual(first, 'EU-Platform 12-8M Weekly meeting_2026-12-24.md')
            (folder / first).write_text('1', encoding='utf-8')

            second = ME.default_export_filename(title, 'md', started=started, export_dir=folder)
            self.assertEqual(second, 'EU-Platform 12-8M Weekly meeting_2026-12-24_1104.md')
            (folder / second).write_text('2', encoding='utf-8')

            third = ME.default_export_filename(title, 'md', started=started, export_dir=folder)
            self.assertEqual(third, 'EU-Platform 12-8M Weekly meeting_2026-12-24_1104_2.md')

    def test_strip_window_suffix_variants(self):
        self.assertEqual(
            ME.strip_window_suffix('Platform Harness discussion | Example Corp | alice@example.com'),
            'Platform Harness discussion',
        )
        self.assertEqual(
            ME.strip_window_suffix('EU-Platform 12/8M Weekly meeting - Example Corp - bob@example.com'),
            'EU-Platform 12/8M Weekly meeting',
        )
        self.assertEqual(
            ME.strip_window_suffix('[Project A][Bi-weekly] Sync | Example Corp | user@example.com | Microsoft Teams'),
            '[Project A][Bi-weekly] Sync',
        )
        self.assertEqual(
            ME.default_export_filename(
                'Platform Harness discussion | Example Corp | alice@example.com',
                'md',
                started='2026-12-28T10:00:11',
            ),
            'Platform Harness discussion_2026-12-28.md',
        )

    def test_resolve_archive_dir_reuses_prefixed_folder_or_creates_new(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            prefixed = base / '线束会Platform Harness discussion'
            prefixed.mkdir()

            # Reuses existing folder containing the meeting name (even with prefix & window suffix)
            target1 = ME.resolve_archive_dir(
                str(base),
                'Platform Harness discussion | Example Corp | alice@example.com',
                started='2026-12-28T10:00:11',
            )
            self.assertEqual(target1, prefixed / '2026-12-28')
            self.assertTrue(target1.is_dir())

            # Creates <export_dir>/<meeting>/<YYYY-MM-DD> when no existing folder matches
            target2 = ME.resolve_archive_dir(
                str(base),
                'EU-Platform 12/8M Weekly meeting - Example Corp - bob@example.com',
                started='2026-12-28T14:30:00',
            )
            self.assertEqual(target2, base / 'EU-Platform 12-8M Weekly meeting' / '2026-12-28')
            self.assertTrue(target2.is_dir())

            # Empty export_dir returns None
            self.assertIsNone(ME.resolve_archive_dir('', 'Any Meeting', started='2026-12-28T10:00:00'))

    def test_one_click_export_to_helm_writes_markdown_into_prefixed_folder(self):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'ws'
            prefixed = root / '会议转录' / '线束会Platform Harness discussion'
            prefixed.mkdir(parents=True)
            cfg = Path(tmp) / 'helm_config.json'
            cfg.write_text(json.dumps({'workspace': {'root': str(root)}}), encoding='utf-8')

            self.assertEqual(ME.helm_workspace_root(config_path=cfg), root)
            self.assertIsNone(ME.helm_workspace_root(config_path=Path(tmp) / 'missing.json'))

            recs = [{'name': 'Alice', 'text': 'Check harness routing.', 'tr': '检查线束走向。',
                     'tr_status': 'ok', 'ts': datetime(2026, 12, 28, 10, 0, 11)}]
            out = ME.export_to_helm(
                'Platform Harness discussion | Example Corp | alice@example.com',
                recs,
                started='2026-12-28T10:00:11',
                config_path=cfg,
                trigger_refresh=False,
            )
            self.assertEqual(out, prefixed / '2026-12-28' / 'Platform Harness discussion_2026-12-28.md')
            self.assertTrue(out.is_file())
            content = out.read_text(encoding='utf-8')
            self.assertIn('# Platform Harness discussion', content)
            self.assertIn('Check harness routing.', content)


if __name__ == '__main__':
    unittest.main()
