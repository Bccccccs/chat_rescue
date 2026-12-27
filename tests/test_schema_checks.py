"""Replacement schema compatibility rejects drift without changing account data."""
from pathlib import Path
import shutil
import tempfile
import unittest
from test_workflow import fixture,db,A,B
from chat_rescue.schema_checks import replacement_schema_check
from chat_rescue.workflow import save_chat,prepare_plain_restore,table_for,digest
from chat_rescue.shards import database_rels


def group_time_schema(c):
    c.execute('CREATE TABLE MessageGroupTimeInfo(chatname_id INTEGER, group_id TEXT, create_time INTEGER, initial_sort_seq INTEGER, birth_time INTEGER)')
    c.execute('CREATE INDEX MessageGroupTimeInfo_CHAT_GROUP ON MessageGroupTimeInfo(chatname_id, group_id)')


def reordered_metadata(root,*,reverse=False):
    with db(root/'session/session.db') as c:
        pair='create_time INTEGER, local_id INTEGER' if reverse else 'local_id INTEGER, create_time INTEGER'
        c.execute('CREATE TABLE SessionUnreadListTable_1(username_id INTEGER, server_id INTEGER, '+pair+', CONSTRAINT _NameId_ServerId PRIMARY KEY(username_id, server_id))')
        c.execute('CREATE INDEX Unread_TIME ON SessionUnreadListTable_1(username_id ASC, create_time ASC)')
    fields=['id INTEGER PRIMARY KEY','username TEXT','type INTEGER','accept_type INTEGER','child_type INTEGER',
            'home_url TEXT','version INTEGER','sync_version TEXT','external_info TEXT','brand_info TEXT',
            'brand_icon_url TEXT','brand_list TEXT','brand_flag INTEGER','belong TEXT','ext_buffer BLOB']
    if reverse:fields=fields[:5]+[field for field in fields[5:] if not field.startswith(('home_url ','sync_version '))]+['home_url TEXT','sync_version TEXT']
    with db(root/'contact/contact.db') as c:c.execute('CREATE TABLE biz_info('+', '.join(fields)+')')


class SchemaCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.source=self.root/'B';self.target=self.root/'A'
        fixture(self.source,True);fixture(self.target,False)

    def candidate(self):
        save_chat(self.source,B,A,self.root/'bundle')
        result=self.root/'candidate';prepare_plain_restore(self.root/'bundle',self.target,A,result)
        return result

    def test_candidate_structure_matches_with_independent_local_identity_values(self):
        self.assertEqual(replacement_schema_check(self.source,self.target,A,B)['state'],'matched')
        candidate=self.candidate()
        check=replacement_schema_check(self.source,candidate,A,B,candidate=True)
        self.assertEqual(check['state'],'matched')
        self.assertEqual(check['selected_candidate_tables_checked'],1)
        self.assertFalse(check['client_visibility_verified'])

    def test_auxiliary_schema_drift_refused_without_changing_target(self):
        with db(self.target/'message/message_resource.db') as c:
            c.execute('ALTER TABLE MessageResourceInfo ADD COLUMN incompatible INTEGER')
        before={r:digest(self.target/r) for r in database_rels(self.target)}
        with self.assertRaisesRegex(ValueError,'辅助库'):
            replacement_schema_check(self.source,self.target,A,B)
        self.assertEqual(before,{r:digest(self.target/r) for r in database_rels(self.target)})

    def test_missing_or_changed_candidate_index_is_refused(self):
        candidate=self.candidate()
        with db(candidate/'message/message_0.db') as c:
            c.execute('DROP INDEX '+table_for(B)+'_SORTSEQ')
            c.execute('CREATE INDEX '+table_for(B)+'_SORTSEQ ON '+table_for(B)+'(sort_seq DESC)')
        with self.assertRaisesRegex(ValueError,'会话字段或索引'):
            replacement_schema_check(self.source,candidate,A,B,candidate=True)

    def test_source_shard_schema_drift_and_unhandled_triggers_are_refused(self):
        other=self.source/'message/message_2.db'
        shutil.copy2(self.source/'message/message_0.db',other)
        with db(other) as c:c.execute('ALTER TABLE '+table_for(A)+' ADD COLUMN unknown_field INTEGER')
        with self.assertRaisesRegex(ValueError,'B 各分片的会话'):
            replacement_schema_check(self.source,self.target,A,B)
        other.unlink()
        with db(self.source/'message/message_0.db') as c:
            c.execute('CREATE TRIGGER unknown_trigger AFTER INSERT ON '+table_for(A)+' BEGIN SELECT 1; END')
        with self.assertRaisesRegex(ValueError,'触发器'):
            replacement_schema_check(self.source,self.target,A,B)

    def test_matching_unknown_auxiliary_triggers_are_still_refused(self):
        for root in (self.source,self.target):
            with db(root/'message/message_0.db') as c:
                c.execute('CREATE TRIGGER unknown_aux AFTER UPDATE ON Name2Id BEGIN SELECT 1; END')
        with self.assertRaisesRegex(ValueError,'辅助表结构'):
            replacement_schema_check(self.source,self.target,A,B)

    def test_observed_lazy_table_and_readonly_column_order_are_compatible(self):
        with db(self.source/'message/message_0.db') as c:group_time_schema(c)
        reordered_metadata(self.source);reordered_metadata(self.target,reverse=True)
        with db(self.target/'contact/contact.db') as c:
            c.execute("INSERT INTO biz_info(id,username,home_url,sync_version) VALUES(1,'synthetic business','local','v1')")
        before={rel:digest(self.target/rel) for rel in database_rels(self.target)}
        self.assertEqual(replacement_schema_check(self.source,self.target,A,B)['state'],'matched')
        candidate=self.candidate()
        self.assertEqual(replacement_schema_check(self.source,candidate,A,B,candidate=True)['state'],'matched')
        with db(candidate/'contact/contact.db') as c:
            self.assertEqual(c.execute('SELECT username,home_url,sync_version FROM biz_info').fetchone(),('synthetic business','local','v1'))
        self.assertEqual(before,{rel:digest(self.target/rel) for rel in database_rels(self.target)})

    def test_optional_group_table_with_unknown_fields_or_index_is_refused(self):
        with db(self.source/'message/message_0.db') as c:
            group_time_schema(c)
            c.execute('DROP INDEX MessageGroupTimeInfo_CHAT_GROUP')
            c.execute('CREATE INDEX MessageGroupTimeInfo_CHAT_GROUP ON MessageGroupTimeInfo(chatname_id DESC,group_id)')
        with self.assertRaisesRegex(ValueError,'辅助表结构'):
            replacement_schema_check(self.source,self.target,A,B)

    def test_known_group_time_index_explicit_ascending_is_equivalent(self):
        with db(self.source/'message/message_0.db') as c:
            group_time_schema(c)
            c.execute('DROP INDEX MessageGroupTimeInfo_CHAT_GROUP')
            c.execute('CREATE INDEX NativeIndex ON MessageGroupTimeInfo (chatname_id ASC, group_id ASC)')
        self.assertEqual(replacement_schema_check(self.source,self.target,A,B)['state'], 'matched')
        with db(self.source/'message/message_0.db') as c:
            c.execute('DROP INDEX NativeIndex')
            c.execute('CREATE INDEX NativeIndex ON MessageGroupTimeInfo (chatname_id ASC, group_id COLLATE NOCASE)')
        with self.assertRaisesRegex(ValueError,'辅助表结构'):
            replacement_schema_check(self.source,self.target,A,B)

    def test_auxiliary_plain_column_and_index_spacing_does_not_change_layout(self):
        for root, spacing in ((self.source, ' '), (self.target, '')):
            with db(root/'message/message_0.db') as c:
                c.execute('DROP TABLE DeleteInfo')
                c.execute(f'CREATE TABLE DeleteInfo (chat_name_id INTEGER,{spacing}delete_table_name TEXT)')
                c.execute(f'CREATE INDEX DeleteIndex ON DeleteInfo{spacing}(chat_name_id,{spacing}delete_table_name)')
        self.assertEqual(replacement_schema_check(self.source,self.target,A,B)['state'], 'matched')
        with db(self.target/'message/message_0.db') as c:
            c.execute('DROP INDEX DeleteIndex')
            c.execute('CREATE INDEX DeleteIndex ON DeleteInfo(chat_name_id,delete_table_name DESC)')
        with self.assertRaisesRegex(ValueError,'索引.*1'):
            replacement_schema_check(self.source,self.target,A,B)

    def test_auxiliary_report_summarizes_categories_without_private_names(self):
        with db(self.target/'message/message_0.db') as c:
            c.execute('CREATE TABLE unknown_private_table(synthetic INTEGER)')
            c.execute('ALTER TABLE Name2Id ADD COLUMN unknown_private_field INTEGER')
        with self.assertRaisesRegex(ValueError,'A/B 消息分片辅助表结构不一致') as error:
            replacement_schema_check(self.source,self.target,A,B)
        self.assertIn('表清单差异 1', str(error.exception))
        self.assertIn('字段差异 1', str(error.exception))
        self.assertNotIn('unknown_private', str(error.exception))

    def test_auxiliary_punctuation_inside_check_literals_is_significant(self):
        for root, literal in ((self.source, 'a,b'), (self.target, 'a, b')):
            with db(root/'message/message_0.db') as c:
                c.execute(f"CREATE TABLE AnotherAux(x TEXT CHECK(x != '{literal}'))")
        with self.assertRaisesRegex(ValueError, '定义或约束差异 1'):
            replacement_schema_check(self.source,self.target,A,B)

    def test_reordered_metadata_still_rejects_changed_sort_direction(self):
        reordered_metadata(self.source);reordered_metadata(self.target,reverse=True)
        with db(self.target/'session/session.db') as c:
            c.execute('DROP INDEX Unread_TIME')
            c.execute('CREATE INDEX Unread_TIME ON SessionUnreadListTable_1(username_id ASC,create_time DESC)')
        with self.assertRaisesRegex(ValueError,'辅助库字段或索引'):
            replacement_schema_check(self.source,self.target,A,B)

    def test_reordered_metadata_still_rejects_unknown_constraints(self):
        reordered_metadata(self.source);reordered_metadata(self.target,reverse=True)
        with db(self.target/'contact/contact.db') as c:
            definition=c.execute("SELECT sql FROM sqlite_master WHERE name='biz_info'").fetchone()[0]
            c.execute('DROP TABLE biz_info')
            c.execute(definition.replace('type INTEGER,','type INTEGER CHECK(type>=0),',1))
        with self.assertRaisesRegex(ValueError,'辅助库字段或索引'):
            replacement_schema_check(self.source,self.target,A,B)
