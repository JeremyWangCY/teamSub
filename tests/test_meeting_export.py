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


if __name__ == '__main__':
    unittest.main()
