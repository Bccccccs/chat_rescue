"""Only synthetic media shards and audio bytes, no WeChat client."""
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from chat_rescue import operations, replacement, sync, voice
from chat_rescue.media import check_voice_layout
from chat_rescue.workflow import digest
from test_voice import AUDIO1, voice_fixture
from test_workflow import db
import test_windows_media


class VoiceTimestampTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'plain'
        voice_fixture(self.root, False)

    def add_table(self, sql, rel=voice.MEDIA):
        with db(self.root / rel) as c:
            c.executescript(sql)

    @patch('platform.system', return_value='Windows')
    def test_optional_table_checked_on_each_shard_and_read_only(self, _system):
        extra = 'message/media_7.db'
        shutil.copy2(self.root / voice.MEDIA, self.root / extra)
        self.add_table('CREATE TABLE "TimeStamp" ([timestamp] INTEGER); INSERT INTO TimeStamp VALUES(123)', extra)
        before = digest(self.root / extra)
        layouts = check_voice_layout(self.root)
        self.assertEqual(layouts[voice.MEDIA]['core'], layouts[extra]['core'])
        self.assertIsNone(layouts[voice.MEDIA]['timestamp'])
        self.assertEqual(layouts[extra]['timestamp'], 123)
        self.assertEqual(digest(self.root / extra), before)
        self.add_table('INSERT INTO TimeStamp VALUES(123)', extra)
        with self.assertRaisesRegex(ValueError, 'TimeStamp'):
            check_voice_layout(self.root)

    def test_unknown_variants_are_rejected_even_if_all_values_are_positive(self):
        for sql in (
            'CREATE TABLE TimeStamp(other INTEGER)',
            'CREATE TABLE TimeStamp(timestamp REAL)',
            'CREATE TABLE TimeStamp(timestamp INTEGER, extra TEXT)',
            'CREATE TABLE TimeStamp(timestamp INTEGER, extra INTEGER AS (timestamp+1))',
            'CREATE TABLE TimeStamp(timestamp INTEGER CHECK(timestamp>0))',
            'CREATE TABLE TimeStamp(timestamp INTEGER COLLATE BINARY)',
            'CREATE TABLE TimeStamp(timestamp INTEGER DEFAULT 1)',
            'CREATE TABLE TimeStamp(timestamp INTEGER NOT NULL)',
            'CREATE TABLE TimeStamp(timestamp INTEGER PRIMARY KEY)',
            'CREATE TABLE TimeStamp(timestamp INTEGER REFERENCES Name2Id(user_name))',
            'CREATE TABLE TimeStamp(timestamp INTEGER) STRICT',
            'CREATE TABLE TimeStamp(timestamp INTEGER); CREATE INDEX extra ON TimeStamp(timestamp)',
            'CREATE TABLE TimeStamp(timestamp INTEGER); CREATE VIEW extra AS SELECT * FROM TimeStamp',
            'CREATE TABLE TimeStamp(timestamp INTEGER); CREATE TABLE sqliteExtra(other INTEGER)',
            'CREATE TABLE TimeStamp(timestamp INTEGER); CREATE TRIGGER extra AFTER INSERT ON TimeStamp BEGIN SELECT 1; END',
        ):
            with self.subTest(sql=sql):
                shutil.copy2(self.root / voice.MEDIA, self.root / 'before.db')
                self.add_table(sql + '; INSERT INTO TimeStamp VALUES(1' + (', NULL' if 'extra TEXT' in sql else '') + ')')
                with self.assertRaisesRegex(ValueError, 'TimeStamp|未适配'):
                    check_voice_layout(self.root)
                shutil.copy2(self.root / 'before.db', self.root / voice.MEDIA)

    def test_timestamp_must_be_one_positive_integer(self):
        self.add_table('CREATE TABLE TimeStamp(timestamp INTEGER)')
        for values in ([], [1, 2], [None], [0], [-1], ['other'], [2.5], [b'123']):
            with self.subTest(values=values):
                with db(self.root / voice.MEDIA) as c:
                    c.execute('DELETE FROM TimeStamp')
                    c.executemany('INSERT INTO TimeStamp VALUES(?)', [(value,) for value in values])
                with self.assertRaisesRegex(ValueError, '一行正整数'):
                    check_voice_layout(self.root)

    def test_audio_read_only_requests_verified_size_plus_one(self):
        path = self.root / 'voice/000001.silk'
        path.parent.mkdir()
        path.write_bytes(AUDIO1)
        fields = dict(local_type=34, status=3, upload_status=0, download_status=1,
                      server_id=101, local_id=1, create_time=1700000000)
        entry = dict(server_id=101, local_id=1, create_time=1700000000, data_index='0',
                     audio=dict(path='voice/000001.silk', size=len(AUDIO1), sha256=digest(path)))
        data = {'messages': [{'fields': fields}], 'voices': [entry]}
        with patch.object(Path, 'open') as opened:
            read = opened.return_value.__enter__.return_value.read
            read.return_value = AUDIO1
            self.assertEqual(voice.read_entries(self.root, data), {101: AUDIO1})
            read.assert_called_once_with(len(AUDIO1) + 1)
            read.return_value = AUDIO1 + b'x'
            with self.assertRaisesRegex(ValueError, '哈希'):
                voice.read_entries(self.root, data)


@unittest.skipUnless(os.name == 'nt', 'Windows encrypted media experiment')
class EncryptedVoiceTimestampTests(unittest.TestCase):
    setUp = test_windows_media.WindowsMediaTests.setUp
    encrypted = test_windows_media.WindowsMediaTests.encrypted
    install = test_windows_media.WindowsMediaTests.install
    encrypt_media = test_windows_media.WindowsMediaTests.encrypt_media
    tearDown = test_windows_media.WindowsMediaTests.tearDown
    plan = test_windows_media.WindowsMediaTests.plan

    def add_timestamp(self, account, plain, timestamp):
        with db(plain / voice.MEDIA) as c:
            c.execute('CREATE TABLE TimeStamp(timestamp INTEGER)')
            c.execute('INSERT INTO TimeStamp VALUES(?)', (timestamp,))
        self.encrypt_media(account, plain)

    @patch.object(operations, 'ensure_closed')
    def test_candidate_keeps_target_watermark_through_apply_and_undo(self, _closed):
        self.add_timestamp(self.target, self.a_plain, 111)
        self.add_timestamp(self.source, self.b_plain, 222)
        before = operations.state(self.target[0], True)
        source_before = operations.state(self.source[0], True)
        result = self.plan('stamp', attachments=False)
        self.assertEqual(result['directions']['A']['voice_added'], 1)
        with db(self.root / 'stamp/A-plan/recovered-plain' / voice.MEDIA) as c:
            self.assertEqual(c.execute('SELECT * FROM TimeStamp').fetchall(), [(111,)])
        self.assertEqual(sync.apply_sync_plan(self.root / 'stamp')['state'], 'applied')
        self.assertEqual(sync.undo_sync_plan(self.root / 'stamp')['state'], 'undone')
        self.assertEqual(operations.state(self.target[0], True), before)
        self.assertEqual(operations.state(self.source[0], True), source_before)

    @patch.object(operations, 'ensure_closed')
    def test_source_only_timestamp_is_not_copied(self, _closed):
        self.add_timestamp(self.source, self.b_plain, 222)
        self.plan('source-stamp', attachments=False)
        layouts = check_voice_layout(self.root / 'source-stamp/A-plan/recovered-plain')
        self.assertIsNone(layouts[voice.MEDIA]['timestamp'])

    @patch.object(operations, 'ensure_closed')
    def test_changed_candidate_timestamp_blocks_plan(self, _closed):
        self.add_timestamp(self.target, self.a_plain, 111)
        restore = replacement.routed_restore

        def change_stamp(bundle, base, owner, output, *args, **kwargs):
            result = restore(bundle, base, owner, output, *args, **kwargs)
            with db(output / voice.MEDIA) as c:
                c.execute('UPDATE TimeStamp SET timestamp=222')
            return result

        with patch.object(replacement, 'routed_restore', change_stamp), self.assertRaisesRegex(ValueError, 'TimeStamp'):
            self.plan('changed-stamp', attachments=False)
        self.assertFalse((self.root / 'changed-stamp/sync-plan.json').exists())
