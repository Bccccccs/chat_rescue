"""Synthetic file attachments exercise limits without allocating large payloads."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from chat_rescue import attachments as att
from chat_rescue import media
from chat_rescue.workflow import digest


BODY = b'synthetic file'
MD5 = hashlib.md5(BODY).hexdigest()
SHA256 = hashlib.sha256(BODY).hexdigest()
RELATIVE = 'msg/file/2023-11/sample.txt'


def message(sid=1, *, size=len(BODY), md5=MD5, status=3):
    xml = (f'<msg><appmsg><type>6</type><title>sample.txt</title><appattach>'
           f'<totallen>{size}</totallen><md5>{md5}</md5></appattach></appmsg></msg>')
    return {'fields': {'server_id': sid, 'local_type': (6 << 32) | 49,
                       'create_time': 1700000000, 'status': status,
                       'upload_status': 0, 'message_content': xml}}


class BoundedAttachmentTests(unittest.TestCase):
    def test_parallel_state_check_compares_every_file_including_unchanged_absences(self):
        expected = {str(i): str(i) for i in range(512)}
        expected['missing'] = None
        with patch.object(att, 'file_hash', side_effect=lambda root, name: expected[name]) as read:
            self.assertTrue(att.check_state(self.assets, expected))
            self.assertEqual(read.call_count, len(expected))
        with patch.object(att, 'file_hash', side_effect=lambda root, name: name):
            self.assertFalse(att.check_state(self.assets, expected))

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.assets = Path(temp.name) / 'assets'
        self.source = self.assets / RELATIVE
        self.source.parent.mkdir(parents=True)
        self.source.write_bytes(BODY)
        self.bundle = Path(temp.name) / 'bundle'
        self.bundle.mkdir()

    def collect(self, messages):
        with patch.object(att, 'resources_for', return_value=[]):
            return att.collect(None, self.assets, 'owner', 'peer', messages, self.bundle,
                               skip_unavailable=True, skip_unsupported_state=True)

    def test_source_and_bundle_reads_are_bounded_by_small_file_size(self):
        entries, originals = self.collect([message()])
        self.assertEqual(originals, {RELATIVE: SHA256})
        data = {'peer': 'peer', 'messages': [message()], 'attachments': entries}
        with patch.object(Path, 'open') as opened, patch('chat_rescue.workflow.digest', return_value=SHA256):
            read = opened.return_value.__enter__.return_value.read
            read.return_value = BODY
            self.assertEqual(att.read_file(self.assets, RELATIVE), (BODY, SHA256))
            read.assert_called_once_with(len(BODY) + 1)
            read.reset_mock()
            self.assertEqual(att.read_entries(self.bundle, data)[1][1][0][1], BODY)
            read.assert_called_once_with(len(BODY) + 1)

    def test_source_size_change_even_before_first_hash_stops_read(self):
        for changed in (BODY + b'1', BODY[:-1]):
            self.source.write_bytes(BODY)

            def change_then_hash(path):
                path.write_bytes(changed)
                return digest(path)

            with self.subTest(changed=changed), patch('chat_rescue.workflow.digest', change_then_hash):
                with self.assertRaisesRegex(ValueError, '文件改变'):
                    att.read_file(self.assets, RELATIVE)

    def test_oversized_file_is_not_missing_metadata_or_skippable_media(self):
        self.assertEqual(att.xml_file(message(size=att.MAX_FILE)['fields'])[1], att.MAX_FILE)
        with self.assertRaisesRegex(ValueError, '256 MiB'):
            self.collect([message(size=att.MAX_FILE + 1)])
        with patch.object(att, 'MAX_FILE', len(BODY) - 1), self.assertRaisesRegex(ValueError, '单文件'):
            self.collect([message(size=len(BODY) - 1)])
        for invalid in (message(size=0), message(md5='')):
            with self.assertRaisesRegex(ValueError, '缺少大小或MD5'):
                self.collect([invalid])

    def test_skipped_entries_do_not_consume_payload_numbers(self):
        messages = [message(), message(2, status=99), message(3)]
        entries, _ = self.collect(messages)
        self.assertEqual(entries[1]['files'], [])
        self.assertEqual([item['payload'] for entry in entries for item in entry['files']],
                         ['attachments/000001.bin', 'attachments/000002.bin'])

    def test_bundle_tampering_and_total_limit_still_stop_reads(self):
        entries, _ = self.collect([message()])
        data = {'peer': 'peer', 'messages': [message()], 'attachments': entries}
        with patch.object(Path, 'is_junction', return_value=True), self.assertRaisesRegex(ValueError, '符号链接'):
            att.read_entries(self.bundle, data)
        with patch.object(att, 'MAX_TOTAL', len(BODY) - 1), self.assertRaisesRegex(ValueError, '总体积'):
            att.read_entries(self.bundle, data)
        (self.bundle / entries[0]['files'][0]['payload']).write_bytes(b'x' * len(BODY))
        with self.assertRaisesRegex(ValueError, '哈希'):
            att.read_entries(self.bundle, data)

    def test_large_windows_bundle_requires_capability_and_has_finite_limit(self):
        self.assertEqual((att.MAX_FILE, att.MAX_TOTAL, att.WINDOWS_MAX_TOTAL),
                         (256 * 1024**2, 2 * 1024**3, 8 * 1024**3))
        messages = [message(), message(2)]
        with patch.object(att, 'MAX_TOTAL', len(BODY)), patch.object(att, 'WINDOWS_MAX_TOTAL', 2*len(BODY)):
            entries, _ = att.collect(None, self.assets, 'owner', 'peer', messages, self.bundle,
                                     skip_unsupported=True, source_resources={})
            data = {'version': 5, 'owner': 'owner', 'peer': 'peer', 'messages': messages,
                    'capabilities': media.windows_capabilities(attachments=True), 'attachments': entries}
            with self.assertRaisesRegex(ValueError, '总体积'):
                att.read_entries(self.bundle, data, keep_payload=False)
            data['capabilities'].append(media.WINDOWS_LARGE_ATTACHMENTS)
            verified = att.read_entries(self.bundle, data, keep_payload=False)
            self.assertEqual(set(verified), {1, 2})
            self.assertTrue(all(body is None for _, files in verified.values() for _, body in files))
            with self.assertRaisesRegex(ValueError, '总体积'):
                att.read_entries(self.bundle, dict(data, version=3), keep_payload=False)
            with patch.object(att, 'WINDOWS_MAX_TOTAL', 2*len(BODY)-1), self.assertRaisesRegex(ValueError, '总体积'):
                att.read_entries(self.bundle, data, keep_payload=False)
            for windows, limit in ((False, 2*len(BODY)), (True, 2*len(BODY)-1)):
                out = self.bundle / str(windows)
                out.mkdir()
                with patch.object(att, 'WINDOWS_MAX_TOTAL', limit), self.assertRaisesRegex(ValueError, '总体积'):
                    att.collect(None, self.assets, 'owner', 'peer', messages, out,
                                skip_unsupported=windows, source_resources={})

    def test_workflow_propagates_capability_only_when_needed(self):
        from chat_rescue import operations, workflow
        from test_attachments import A, B, PNG, VIDEO, TEXT, attachment_fixture, db
        from test_participant_ids import packed
        root = self.bundle.parent
        plain = root / 'plain'
        attachment_fixture(plain, self.assets, True)
        workflow.private_json(plain/'direction-profile.json',
                              {'direction_profile': workflow.WINDOWS_PARTICIPANT_PROFILE})
        with db(plain/workflow.RELS[0]) as c:
            for sender, receiver in ((7, 9), (9, 7)):
                c.execute('UPDATE ' + workflow.table_for(A) + ' SET packed_info_data=? WHERE real_sender_id=?',
                          (packed(sender, receiver), sender))
        total = len(PNG) + len(VIDEO) + len(TEXT)
        for limit in (total, total - 1):
            output = root / str(limit)
            with patch.object(att, 'MAX_TOTAL', limit), patch('platform.system', return_value='Windows'):
                workflow.save_chat(plain, B, A, output, include_attachments=True, asset_root=self.assets)
                data = workflow.unpack(json.loads((output/'conversation.json').read_text(encoding='utf-8')))
                self.assertEqual(media.WINDOWS_LARGE_ATTACHMENTS in data['capabilities'], total > limit)
                _, counts = att.prepare(output, data, None, root/'target', A,
                                        root/('preview-' + str(limit)), hits_by_id={})
                self.assertEqual(counts['attachments_payload_bytes'], total)
                capabilities = media.windows_capabilities(attachments=True)
                operations.add_attachment_capabilities(capabilities, counts)
                self.assertEqual(capabilities, data['capabilities'])

    def test_prepare_revalidates_bytes_after_global_preflight(self):
        entries, _ = self.collect([message()])
        data = {'owner': 'owner', 'peer': 'peer', 'messages': [message()], 'attachments': entries}
        real_read = att.read_entries

        def tamper_after_preflight(*args, **kwargs):
            self.assertFalse(kwargs['keep_payload'])
            verified = real_read(*args, **kwargs)
            (self.bundle / entries[0]['files'][0]['payload']).write_bytes(b'x' * len(BODY))
            return verified

        output = self.bundle.parent / 'preview'
        with patch.object(att, 'read_entries', tamper_after_preflight), self.assertRaisesRegex(ValueError, '哈希'):
            att.prepare(self.bundle, data, None, self.assets, 'peer', output, hits_by_id={})
        self.assertFalse((output/'attachment-candidates').exists())
