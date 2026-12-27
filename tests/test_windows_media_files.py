"""Only synthetic files and private SQLite fixtures, no media client required."""
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from chat_rescue import attachments as att
from chat_rescue.media import windows_capabilities
from chat_rescue.media_containers import UnsupportedMediaFormat
from chat_rescue.workflow import table_for
from test_attachments import A, B, PNG, VIDEO, TOKEN, VTOKEN, fixture, put


class WindowsMediaFiles(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.assets = self.root / 'source'
        self.bundle = self.root / 'bundle'
        self.bundle.mkdir()
        self.messages = []
        self.resources = {}
        platform = patch('platform.system', return_value='Windows')
        platform.start()
        self.addCleanup(platform.stop)

    def media(self, kind, token, suffix, body):
        sid = len(self.messages) + 1
        self.messages.append({'fields': {'server_id': sid, 'local_type': kind,
                                         'create_time': 1700000000, 'status': 3, 'upload_status': 0}})
        self.resources[sid] = {
            'info': {'message_svr_id': sid, 'packed_info': token.encode()},
            'details': [{'type': 1, 'data_index': '0', 'status': 1, 'size': len(body)}]}
        return put(self.assets, att.destination(kind, A, '2023-11', token + suffix), body)

    def collect(self, *, windows=True):
        def resources(plain, peer, message):
            return [self.resources[message['fields']['server_id']]]

        with patch.object(att, 'resources_for', resources):
            entries, dependencies = att.collect(None, self.assets, B, A, self.messages, self.bundle,
                                                skip_unsupported=windows, skip_unavailable=windows)
        return {'version': 5 if windows else 3, 'capabilities': windows_capabilities(attachments=True),
                'peer': A, 'owner': B, 'messages': self.messages, 'attachments': entries,
                'resources': list(self.resources.values()), 'attachment_originals': dependencies}

    def test_identical_copies_included_in_hash_checks_one_payload_per_resource(self):
        image = self.media(3, TOKEN, '.png', PNG)
        thumb = put(self.assets, att.destination(3, A, '2023-11', TOKEN+'_t.png'), PNG)
        video = self.media(43, VTOKEN, '.MP4', VIDEO)
        copy = put(self.assets, att.destination(43, A, '2023-11', VTOKEN+'_copy.MP4'), VIDEO)
        data = self.collect()
        self.assertEqual(data['attachment_originals'], {
            p.relative_to(self.assets).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (image, thumb, video, copy)})
        self.assertEqual([item['name'] for e in data['attachments'] for item in e['files']],
                         [image.name, video.name])
        fixture(self.root/'target-plain', False)
        plan, counts = att.prepare(self.bundle, data, self.root/'target-plain', self.root/'target',
                                   A, self.root/'preview')
        self.assertEqual((counts['image_added'], counts['video_added']), (1, 1))
        for kind, path in ((3, image), (43, video)):
            relative = att.destination(kind, B, '2023-11', path.name)
            self.assertIn(relative, plan['candidates'])
            self.assertEqual((self.root/'preview/attachment-candidates'/relative).read_bytes(), path.read_bytes())
        thumb.write_bytes(b'changed')
        self.assertFalse(att.check_state(self.assets, data['attachment_originals']))

    def test_same_size_different_contents_still_rejected(self):
        self.media(43, VTOKEN, '.mp4', VIDEO)
        put(self.assets, att.destination(43, A, '2023-11', VTOKEN+'_other.mp4'), VIDEO[:-1] + b'x')
        with self.assertRaisesRegex(ValueError, '多义'):
            self.collect()

    def test_batched_lookup_only_uses_peer_table_and_rejects_cross_shard_duplicates(self):
        self.media(3, TOKEN, '.png', PNG)
        data = self.collect()
        foreign = ('message/message_0.db', table_for('unrelated'), {'status': 20}, 'other')
        local = ('message/message_0.db', table_for(B), {'status': 3, 'upload_status': 0}, A)
        other = ('message/message_1.db', *local[1:])
        with patch('chat_rescue.workflow.message_hits', side_effect=AssertionError('duplicate lookup')):
            _, counts = att.prepare(self.bundle, data, None, self.root/'target', A, self.root/'preview',
                                    hits_by_id={1: [foreign, local]})
            self.assertEqual(counts['image_repaired'], 1)
            with self.assertRaisesRegex(ValueError, '跨分片'):
                att.prepare(self.bundle, data, None, self.root/'target', A, self.root/'duplicate',
                            hits_by_id={1: [local, other]})

    def test_legacy_keeps_rejecting_identical_copies(self):
        self.media(3, TOKEN, '.png', PNG)
        put(self.assets, att.destination(3, A, '2023-11', TOKEN+'_t.png'), PNG)
        with self.assertRaisesRegex(ValueError, '多义'):
            self.collect(windows=False)

    def test_mixed_case_tokens_round_trip_and_one_directory_scan(self):
        self.media(3, TOKEN.upper(), '.PNG', PNG)
        self.media(3, 'c'*32, '.png', PNG)
        self.resources[1]['info']['packed_info'] = (TOKEN + ':' + TOKEN.upper()).encode()
        with patch.object(att, '_directory_index', wraps=att._directory_index) as index:
            data = self.collect()
            self.assertEqual(index.call_count, 1)
        entries = att.read_entries(self.bundle, data)
        self.assertEqual(entries[1][1][0][1], PNG)
        self.assertEqual(entries[2][1][0][1], PNG)
        data['resources'].append(self.resources[1])
        with self.assertRaisesRegex(ValueError, '唯一资源'):
            att.read_entries(self.bundle, data)
        data['resources'].pop()
        self.resources[1]['info']['packed_info'] = (TOKEN + ':' + VTOKEN).encode()
        with self.assertRaisesRegex(ValueError, '资源'):
            att.read_entries(self.bundle, data)

    def test_thumbnail_alone_is_not_an_original_even_in_uppercase(self):
        self.media(3, TOKEN, '_T.png', PNG)
        entry = self.collect()['attachments'][0]
        self.assertEqual((entry['files'], entry['skip_reason']), ([], 'source-media-missing'))

    def test_mp4_major_with_compatible_brand_and_gif_cover(self):
        body = VIDEO[:8] + b'mp42' + VIDEO[12:16] + b'3gp6' + VIDEO[20:]
        self.media(43, VTOKEN, '.mp4', body)
        gif = b'GIF89a' + b'\x01\x00\x01\x00\x80\x00\x00' + b'\0'*6
        gif += b',\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;'
        put(self.assets, att.destination(43, A, '2023-11', VTOKEN+'_t.gif'), gif)
        self.resources[1]['details'].append({'type': 2, 'data_index': '0', 'status': 1, 'size': len(gif)})
        entries = att.read_entries(self.bundle, self.collect())
        self.assertEqual([raw for item, raw in entries[1][1]], [body, gif])
        with self.assertRaises(UnsupportedMediaFormat):
            att.check_video(body, 'video.3gp', windows=True)
        with self.assertRaises(UnsupportedMediaFormat):
            att.check_video(PNG, 'wrong.gif', windows=True)
        with self.assertRaisesRegex(ValueError, '长度'):
            att.check_video(body[:-1], 'video.mp4', windows=True)
