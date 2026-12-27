"""A single independent conversation can identify more than one native shard."""
from pathlib import Path
import shutil
import tempfile
import unittest

from chat_rescue.routing import routing_inventory
from chat_rescue.workflow import digest, table_for
from test_routing import add_witnesses, ensure_fts
from test_workflow import A, B, FIELDS, db, fixture


OLD = 'message/message_7.db'
NEW = 'message/message_0.db'


class MultiRangeRoutingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / 'target'
        fixture(self.root, False)
        shutil.copy2(self.root / NEW, self.root / OLD)
        ensure_fts(self.root)
        self.resource = self.root / 'message/message_resource.db'

    def witness(self, name, tails=(7, 12), *, ranges=None, times=(1100, 2100)):
        # Multiple search categories and multiple ranges never make a second witness.
        with db(self.resource) as c:
            chat = c.execute('INSERT INTO ChatName2Id VALUES(?,0)', (name,)).lastrowid
            for stamp, tail in (ranges if ranges is not None else zip((1000, 2000), tails)):
                c.executemany('INSERT INTO FtsRange VALUES(?,?,?,?,?)',
                              [(chat, stamp, 1, 2, 1), (chat, stamp, 3, tail, 1),
                               (chat, stamp, 1, tail, 2)])
        for rel, tail, when in zip((OLD, NEW), tails, times):
            with db(self.root / rel) as c:
                c.execute('CREATE TABLE ' + table_for(name) + '(' + FIELDS + ')')
                c.execute('INSERT INTO ' + table_for(name) + '(local_id,create_time) VALUES(?,?)',
                          (tail, when))
        return chat

    def test_two_spanning_chats_prove_mapping_in_opposite_file_order_without_writes(self):
        self.witness('wide1')
        self.witness('wide2', tails=(42, 9))
        paths = (self.resource, self.root / OLD, self.root / NEW)
        before = [digest(p) for p in paths]
        result = routing_inventory(self.root, A, B)
        self.assertEqual(result['shards'], [
            {'path': OLD, 'timestamp': 1000, 'independent_witnesses': 2},
            {'path': NEW, 'timestamp': 2000, 'independent_witnesses': 2}])
        self.assertEqual([digest(p) for p in paths], before)

    def test_duplicate_ranges_and_selected_parties_do_not_fill_a_gap(self):
        self.witness('wide')
        self.witness(A)
        self.witness(B)
        with self.assertRaisesRegex(ValueError, 'message_0.db.*1/2') as error:
            routing_inventory(self.root, A, B)
        for name in ('wide', A, B):
            self.assertNotIn(name, str(error.exception))

    def test_no_partial_matching_or_tie_breaking_by_time(self):
        self.witness('good')
        self.witness('equal_tails', tails=(9, 9))
        self.witness('duplicate_stamp_tails', ranges=[(1000, 7), (2000, 7)])
        self.witness('missing_range', ranges=[(1000, 7)])
        self.witness('stale_range', ranges=[(1000, 7), (2000, 15)])
        self.witness('extra_range', ranges=[(1000, 7), (2000, 12), (3000, 9)])
        malformed = self.witness('unknown_range')
        with db(self.resource) as c:
            c.execute('INSERT INTO FtsRange VALUES(?,1000,1,7,99)', (malformed,))
        with self.assertRaisesRegex(ValueError, '1/2.*6 个') as error:
            routing_inventory(self.root, A, B)
        self.assertNotIn('equal_tails', str(error.exception))

    def test_mixed_evidence_and_disagreement_with_single_shard_witnesses(self):
        add_witnesses(self.root, OLD, 1000, 1100, 'old')
        add_witnesses(self.root, NEW, 2000, 2100, 'new')
        self.witness('spanning')
        rows = routing_inventory(self.root, A, B)['shards']
        self.assertEqual([row['independent_witnesses'] for row in rows], [3, 3])
        self.witness('disagree', ranges=[(2000, 7), (1000, 12)])
        with self.assertRaisesRegex(ValueError, '时间标识冲突'):
            routing_inventory(self.root, A, B)

    def test_outlier_in_a_spanning_chat_stops_routing(self):
        self.witness('wide1')
        self.witness('wide2')
        with db(self.root / OLD) as c:
            c.execute('INSERT INTO ' + table_for('wide1') + '(local_id,create_time) VALUES(1,2000)')
        with self.assertRaisesRegex(ValueError, '时间范围不一致'):
            routing_inventory(self.root, A, B)
