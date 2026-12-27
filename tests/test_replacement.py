"""Single-conversation destructive candidate scope; synthetic encrypted accounts only."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import test_cli
from test_workflow import A, B, FIELDS, db, fixture
from chat_rescue import operations as ops, sync
from chat_rescue.replacement import make_replace_plan, MODE
from chat_rescue.cipher import encrypt_database
from chat_rescue.workflow import (table_for, digest, private_json, DirectionMismatch, save_chat,
                                  WINDOWS_PARTICIPANT_PROFILE, _source_resources)


class SourceSelectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / 'source'
        fixture(self.root, True)
        private_json(self.root / 'direction-profile.json', {'direction_profile': WINDOWS_PARTICIPANT_PROFILE})
        self.bundle = self.root.parent / 'bundle'
        self.table = table_for(A)
        with db(self.root / ops.ALL[0]) as c:
            c.execute('UPDATE ' + self.table + ' SET packed_info_data=? WHERE local_id=1', (bytes.fromhex('08071009'),))
            c.execute('UPDATE ' + self.table + ' SET packed_info_data=?,server_id=0 WHERE local_id=2',
                      (bytes.fromhex('08091007'),))

    def test_only_windows_rebuild_can_exclude_a_missing_server_id(self):
        for host, system, participants in [('Windows', False, False), ('Windows', True, False),
                                          ('Windows', False, True), ('Darwin', True, True)]:
            with self.subTest(host=host, system=system, participants=participants), \
                    patch('chat_rescue.workflow.platform.system', return_value=host), \
                    self.assertRaisesRegex(ValueError, 'server_id'):
                save_chat(self.root, B, A, self.bundle, exclude_system_messages=system,
                          participant_identity_layout=participants)
        self.assertFalse(self.bundle.exists())

    def test_exclusion_never_masks_invalid_sender_direction_or_negative_id(self):
        with patch('chat_rescue.workflow.platform.system', return_value='Windows'):
            for sid, sender, packed, error in (
                    (0, 999, '08091007', 'outside the selected'),
                    (None, 9, '08071009', 'packed sender'),
                    (0, 9, '08091004', 'packed direction'),
                    (-1, 9, '08091007', 'server_id'),
                    ('bad-id', 9, '08091007', 'server_id')):
                with db(self.root / ops.ALL[0]) as c:
                    c.execute('UPDATE ' + self.table + ' SET server_id=?,real_sender_id=?,packed_info_data=? '
                              'WHERE local_id=2', (sid, sender, bytes.fromhex(packed)))
                with self.subTest(sid=sid, sender=sender, packed=packed), self.assertRaisesRegex(ValueError, error):
                    save_chat(self.root, B, A, self.bundle, exclude_system_messages=True,
                              participant_identity_layout=True)
            with db(self.root / ops.ALL[0]) as c:
                c.execute('UPDATE ' + self.table + ' SET server_id=NULL')
            with self.assertRaisesRegex(ValueError, '2 条.*空会话'):
                save_chat(self.root, B, A, self.bundle, exclude_system_messages=True,
                          participant_identity_layout=True)
        self.assertFalse(self.bundle.exists())

    def test_bulk_resources_keep_message_and_detail_order_and_reject_identity_conflicts(self):
        path = self.root / ops.ALL[1]
        large_id = (1 << 62) + 3
        with db(path) as c:
            c.execute('INSERT INTO MessageResourceInfo VALUES(18,11,13,3,1700000010,20,?,6,NULL)', (large_id,))
            c.execute('INSERT INTO MessageResourceInfo VALUES(19,11,13,3,1700000010,20,500,6,NULL)')
            c.executemany('INSERT INTO MessageResourceDetail(resource_id,message_id) VALUES(?,?)',
                          [(24, 18), (22, 18), (20, 19)])
        before = digest(path)
        messages = [{'sender': A, 'fields': {'server_id': large_id, 'local_id': 20,
                                             'local_type': 3, 'create_time': 1700000010}},
                    {'sender': A, 'fields': {'server_id': 101, 'local_id': 1,
                                             'local_type': (6 << 32) | 49, 'create_time': 1700000000}}]
        resources, grouped = _source_resources(self.root, A, messages, False, True)
        self.assertEqual([r['info']['message_id'] for r in resources], [18, 8])
        self.assertEqual(set(grouped), {large_id, 101})
        self.assertEqual([d['resource_id'] for d in grouped[large_id][0]['details']], [22, 24])
        self.assertNotIn('user_name', resources[0]['info'])
        self.assertEqual(digest(path), before)
        messages[0]['fields']['local_id'] = 21
        with self.assertRaisesRegex(ValueError, '来源图片.*identity collision'):
            _source_resources(self.root, A, messages, False, True)


@unittest.skipUnless(os.name == 'nt', 'Windows conversation rebuild scope')
class ReplacementTests(unittest.TestCase):
    encrypted = test_cli.CLITests.encrypted
    tearDown = test_cli.CLITests.tearDown

    def setUp(self):
        test_cli.CLITests.setUp(self)
        self.a_plain = self.root / (A + '-plain')
        self.b_plain = self.root / (B + '-plain')
        with db(self.b_plain / ops.ALL[0]) as c:
            c.execute('UPDATE ' + table_for(A) + ' SET packed_info_data=? WHERE server_id=101',
                      (bytes.fromhex('080710093a0178'),))
            c.execute('UPDATE ' + table_for(A) + ' SET packed_info_data=? WHERE server_id=102',
                      (bytes.fromhex('08091007'),))
        # A's existing chat deliberately has an unsupported direction. It is
        # counted and backed up, never exported as a source conversation.
        with db(self.a_plain / ops.ALL[0]) as c:
            c.execute('INSERT INTO Name2Id(rowid,user_name,is_session) VALUES(400,?,1)', (B,))
            for peer, sid in ((B, 900), ('wxid_unrelated_demo', 901)):
                c.execute('CREATE TABLE ' + table_for(peer) + '(' + FIELDS + ')')
                c.execute('INSERT INTO ' + table_for(peer) +
                          '(server_id,local_type,real_sender_id,packed_info_data,message_content) VALUES(?,1,4,?,?)',
                          (sid, bytes.fromhex('08041000'), b'synthetic private text'))
        with db(self.a_plain / 'session/session.db') as c:
            c.execute('INSERT INTO SessionTable(username,last_timestamp,draft,summary) VALUES(?,9999999999,?,?)',
                      (B, 'A draft', 'old preview'))
        with db(self.a_plain / 'message/message_resource.db') as c:
            c.execute('INSERT INTO ChatName2Id(rowid,user_name,update_time) VALUES(1,?,0)', (B,))
            c.execute('INSERT INTO ChatName2Id(rowid,user_name,update_time) VALUES(2,?,0)', ('wxid_unrelated_demo',))
            for mid, chat, sid in ((1, 1, 900), (2, 2, 901)):
                c.execute('INSERT INTO MessageResourceInfo(message_id,chat_id,message_svr_id) VALUES(?,?,?)', (mid,chat,sid))
                c.execute('INSERT INTO MessageResourceDetail(resource_id,message_id) VALUES(?,?)', (mid,mid))
        self.install(self.target, self.a_plain)
        self.install(self.source, self.b_plain)
        for owner, (root, keys) in ((A, self.target), (B, self.source)):
            private_json(keys.with_suffix('.capture.json'), {'state':'verified', 'verified_required_databases':4,
                         'owner':owner, 'database_root':str(root), 'file_version':'4.2.0.13'})
        self.a_before, self.b_before = ops.state(self.target[0]), ops.state(self.source[0])

    def install(self, account, plain):
        root, keys = account
        for rel in ops.ALL:
            dest = Path(str(root / rel) + '.replacement-test')
            encrypt_database(plain / rel, dest, root / rel, keys)
            os.replace(dest, root / rel)

    def plan(self):
        a, ak = self.target; b, bk = self.source
        return make_replace_plan({'owner':A,'root':str(a),'keys':str(ak)},
                                 {'owner':B,'root':str(b),'keys':str(bk)}, self.root/'replace')

    def test_rebuild_preserves_other_chats_draft_ids_and_b_then_undo(self):
        with patch('chat_rescue.operations.ensure_closed'):
            result = self.plan()
            self.assertEqual(result['mode'], MODE)
            self.assertEqual(result['version'], 4)
            self.assertEqual(result['directions']['A']['removed'], 1)
            self.assertEqual(result['directions']['A']['added'], 2)
            self.assertIsNone(result['directions']['B']['plan'])
            self.assertEqual(ops.state(self.target[0]), self.a_before)
            recovered = self.root/'replace/A-plan/recovered-plain'
            with db(recovered/ops.ALL[0]) as c:
                self.assertEqual(c.execute('SELECT server_id FROM '+table_for(B)+' ORDER BY server_id').fetchall(), [(101,), (102,)])
                self.assertEqual(c.execute('SELECT server_id FROM '+table_for('wxid_unrelated_demo')).fetchall(), [(901,)])
                self.assertEqual(c.execute('SELECT rowid FROM Name2Id WHERE user_name=?',(B,)).fetchone(), (400,))
            with db(recovered/'message/message_resource.db') as c:
                self.assertEqual(c.execute('SELECT chat_id,message_svr_id FROM MessageResourceInfo WHERE chat_id=2').fetchall(), [(2,901)])
                self.assertEqual(c.execute('SELECT count(*) FROM MessageResourceDetail WHERE message_id=2').fetchone()[0], 1)
            with db(recovered/'session/session.db') as c:
                self.assertEqual(c.execute('SELECT draft,is_hidden,last_msg_sender FROM SessionTable WHERE username=?',(B,)).fetchone(), ('A draft',0,B))
            self.assertEqual(sync.apply_sync_plan(self.root/'replace')['state'], 'applied')
            self.assertEqual(ops.state(self.source[0]), self.b_before)
            self.assertEqual(sync.undo_sync_plan(self.root/'replace')['state'], 'undone')
            self.assertEqual(ops.state(self.target[0]), self.a_before)
            self.assertEqual(ops.state(self.source[0]), self.b_before)

    def test_neutral_types_skipped_but_unknown_ordinary_direction_refused(self):
        with db(self.b_plain/ops.ALL[0]) as c:
            c.execute('INSERT INTO '+table_for(A)+'(server_id,local_type,sort_seq,real_sender_id,packed_info_data) VALUES(0,10000,1,999,?)', (b'unknown',))
        self.install(self.source, self.b_plain)
        with patch('chat_rescue.operations.ensure_closed'):
            result = self.plan()
        self.assertEqual(result['directions']['A']['excluded_system_messages'], {'10000':1})
        self.assertEqual(result['directions']['A']['added'], 2)
        with db(self.b_plain/ops.ALL[0]) as c:
            c.execute('UPDATE '+table_for(A)+' SET packed_info_data=? WHERE server_id=102', (bytes.fromhex('08091004'),))
        self.install(self.source, self.b_plain)
        other = self.root/'different'; other.mkdir()
        a, ak = self.target; b, bk = self.source
        with patch('chat_rescue.operations.ensure_closed'), self.assertRaises(DirectionMismatch) as caught:
            make_replace_plan({'owner':A,'root':str(a),'keys':str(ak)}, {'owner':B,'root':str(b),'keys':str(bk)}, other/'plan')
        self.assertEqual((caught.exception.actual,caught.exception.expected,caught.exception.local_type), (4,7,42))
        self.assertFalse((other/'plan/sync-plan.json').exists())
        self.assertEqual(ops.state(self.target[0]), self.a_before)

    def test_changed_source_blocks_apply_before_any_write(self):
        with patch('chat_rescue.operations.ensure_closed'):
            self.plan()
            (self.source[0]/'message/message_0.db-wal').write_bytes(b'synthetic changed sidecar')
            with self.assertRaisesRegex(ValueError, '已改变'):
                sync.apply_sync_plan(self.root/'replace')
        self.assertEqual(ops.state(self.target[0]), self.a_before)

    def test_missing_server_ids_are_counted_separately_and_bound_to_the_confirmed_plan(self):
        with db(self.b_plain / ops.ALL[0]) as c:
            c.executemany('INSERT INTO ' + table_for(A) +
                          '(server_id,local_type,sort_seq,real_sender_id,packed_info_data) VALUES(?,?,?,9,?)',
                          [(None, 1, 1700000002000, bytes.fromhex('08091007')),
                           (0, 42, 1700000003000, bytes.fromhex('08091007')),
                           (0, 10002, 1700000004000, b'system')])
        self.install(self.source, self.b_plain)
        b_before = ops.state(self.source[0])
        output = self.root / 'replace'
        with patch.object(ops, 'ensure_closed'):
            result = self.plan()
            direction = result['directions']['A']
            self.assertEqual(direction['excluded_missing_server_id'], 2)
            self.assertEqual(direction['excluded_system_messages'], {'10002': 1})
            self.assertEqual(direction['added'], 2)
            self.assertIn('windows-replacement-excluded-local-v1', result['capabilities'])
            with db(output / 'A-plan/recovered-plain' / ops.ALL[0]) as c:
                self.assertEqual(c.execute('SELECT server_id FROM ' + table_for(B) +
                                           ' ORDER BY server_id').fetchall(), [(101,), (102,)])
            with db(output / 'A-plan/recovered-plain/session/session.db') as c:
                self.assertEqual(c.execute('SELECT summary FROM SessionTable WHERE username=?', (B,)).fetchone(), ('',))
            path = output / 'A-plan/plan.json'
            original = path.read_bytes()
            plan = json.loads(original)
            self.assertEqual(plan['report']['excluded_missing_server_id'], 2)
            plan['report']['excluded_missing_server_id'] = 1
            path.write_text(json.dumps(plan), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '无编号条数'):
                sync.apply_sync_plan(output)
            self.assertFalse((output / 'sync-started.json').exists())
            self.assertEqual(ops.state(self.target[0]), self.a_before)
            plan['report']['excluded_missing_server_id'] = 2
            plan['report']['added'] = 500
            path.write_text(json.dumps(plan), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '恢复计划发生变化'):
                sync.apply_sync_plan(output)
            self.assertFalse((output / 'sync-started.json').exists())
            path.write_bytes(original)
            self.assertEqual(sync.apply_sync_plan(output)['state'], 'applied')
            self.assertEqual(sync.undo_sync_plan(output)['state'], 'undone')
        self.assertEqual(ops.state(self.target[0]), self.a_before)
        self.assertEqual(ops.state(self.source[0]), b_before)

    def test_other_conversation_server_id_collision_is_not_erased(self):
        with db(self.a_plain/ops.ALL[0]) as c:
            c.execute('UPDATE '+table_for('wxid_unrelated_demo')+' SET server_id=101')
        self.install(self.target,self.a_plain)
        before=ops.state(self.target[0])
        with patch('chat_rescue.operations.ensure_closed'), self.assertRaisesRegex(ValueError,'another conversation'):
            self.plan()
        self.assertEqual(ops.state(self.target[0]), before)

    def test_selected_chat_removed_from_all_target_shards(self):
        from test_routing import add_witnesses,ensure_fts
        root, keys = self.target
        (root/'message/message_2.db').write_bytes((root/'message/message_0.db').read_bytes())
        (self.a_plain/'message/message_2.db').write_bytes((self.a_plain/'message/message_0.db').read_bytes())
        add_witnesses(self.a_plain,'message/message_0.db',1699999900,1700000000,'old')
        add_witnesses(self.a_plain,'message/message_2.db',1700000001,1700000100,'new')
        ensure_fts(self.b_plain);self.install(self.source,self.b_plain)
        payload=json.loads(keys.read_text(encoding='utf-8'))
        payload['keys']['message/message_2.db']=payload['keys']['message/message_0.db']
        keys.write_text(json.dumps(payload),encoding='utf-8')
        receipt=keys.with_suffix('.capture.json')
        value=json.loads(receipt.read_text(encoding='utf-8'))
        value.update(verified_required_databases=5,verified_databases=[*ops.ALL,'message/message_2.db'])
        receipt.write_text(json.dumps(value),encoding='utf-8')
        self.install(self.target,self.a_plain)
        extra=Path(str(root/'message/message_2.db')+'.new')
        encrypt_database(self.a_plain/'message/message_2.db',extra,root/'message/message_2.db',keys)
        os.replace(extra,root/'message/message_2.db')
        before=ops.state(root)
        with patch('chat_rescue.operations.ensure_closed'):
            result=self.plan()
        self.assertEqual(result['directions']['A']['removed'],2)
        self.assertEqual(result['directions']['A']['added'],2)
        self.assertEqual(ops.state(root),before)
        recovered=self.root/'replace/A-plan/recovered-plain'
        messages=[]
        for rel in ('message/message_0.db','message/message_2.db'):
            with db(recovered/rel) as c:
                if c.execute('SELECT 1 FROM sqlite_master WHERE name=?',(table_for(B),)).fetchone():
                    messages.extend(c.execute('SELECT server_id FROM '+table_for(B)).fetchall())
                self.assertEqual(c.execute('SELECT server_id FROM '+table_for('wxid_unrelated_demo')).fetchall(),[(901,)])
        self.assertEqual(sorted(messages),[(101,),(102,)])
        self.assertEqual([item['imported'] for item in result['directions']['A']['target_shard_imports']],[1,1])
        with patch('chat_rescue.operations.ensure_closed'):
            self.assertEqual(sync.apply_sync_plan(self.root/'replace')['state'],'applied')
            self.assertEqual(sync.undo_sync_plan(self.root/'replace')['state'],'undone')
        self.assertEqual(ops.state(root),before)

    def test_replacement_mode_rejects_any_b_write_plan(self):
        with patch('chat_rescue.operations.ensure_closed'):
            self.plan()
            path=self.root/'replace/sync-plan.json'
            value=json.loads(path.read_text(encoding='utf-8'))
            value['directions']['B']['plan']=str(self.root/'replace/A-plan')
            path.write_text(json.dumps(value),encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'B 必须保持只读'):
                sync.apply_sync_plan(self.root/'replace')
        self.assertEqual(ops.state(self.target[0]),self.a_before)
        self.assertEqual(ops.state(self.source[0]),self.b_before)

    def test_missing_receipt_refuses_replacement(self):
        self.source[1].with_suffix('.capture.json').unlink()
        with patch('chat_rescue.operations.ensure_closed'),self.assertRaisesRegex(ValueError,'取钥回执'):
            self.plan()
        self.assertEqual(ops.state(self.target[0]),self.a_before)

    def test_observed_metadata_layouts_apply_and_undo_without_rewriting_contact(self):
        from test_schema_checks import group_time_schema,reordered_metadata
        with db(self.b_plain/'message/message_0.db') as c:group_time_schema(c)
        reordered_metadata(self.b_plain);reordered_metadata(self.a_plain,reverse=True)
        self.install(self.source,self.b_plain);self.install(self.target,self.a_plain)
        a_before,b_before=ops.state(self.target[0]),ops.state(self.source[0])
        with patch('chat_rescue.operations.ensure_closed'):
            result=self.plan()
            self.assertEqual(result['directions']['A']['structure_check']['state'],'matched')
            self.assertEqual(sync.apply_sync_plan(self.root/'replace')['state'],'applied')
            self.assertEqual(digest(self.target[0]/'contact/contact.db'),a_before['contact/contact.db'])
            self.assertEqual(ops.state(self.source[0]),b_before)
            self.assertEqual(sync.undo_sync_plan(self.root/'replace')['state'],'undone')
        self.assertEqual(ops.state(self.target[0]),a_before)

    def test_unknown_auxiliary_shape_still_blocks_with_a_private_difference_report(self):
        with db(self.b_plain/'message/message_0.db') as c:c.execute('CREATE TABLE UnknownAux(field INTEGER)')
        self.install(self.source,self.b_plain)
        a_before,b_before=ops.state(self.target[0]),ops.state(self.source[0])
        with patch('chat_rescue.operations.ensure_closed'),self.assertRaisesRegex(ValueError,'结构差异报告'):
            self.plan()
        self.assertTrue((self.root/'replace/schema-diff.json').is_file())
        self.assertFalse((self.root/'replace/sync-plan.json').exists())
        self.assertEqual(ops.state(self.target[0]),a_before)
        self.assertEqual(ops.state(self.source[0]),b_before)
