import json
import tempfile
import unittest
from pathlib import Path
import deletecourt
from deletecourt.store import connect,act,replay,one

ROOT=Path(__file__).resolve().parents[1]

class Business(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'state.sqlite';self.db=connect(str(self.path))
    def tearDown(self):self.db.close();self.tmp.cleanup()
    def fixture(self,name):
        module=name.split('_')[0]
        return [act(self.db,module,x) for x in json.loads((ROOT/'fixtures'/f'{name}.json').read_text(encoding='utf-8'))]
    def base(self):
        for name in ('graph_normal','finalizer_normal','cascade_normal'):self.fixture(name)

    def test_snapshot_uses_uid_and_request_content_is_immutable(self):
        self.fixture('graph_normal')
        outcome=self.fixture('graph_failure')
        self.assertEqual(outcome[0]['decision'],'ownership_cycle')
        self.assertEqual(outcome[1]['decision'],'request_identity_conflict')
        self.assertEqual(one(self.db,"SELECT status FROM resources WHERE uid='P3'")['status'],'active')
        self.assertEqual(one(self.db,"SELECT child_uid FROM delete_snapshot WHERE request_id='delete-P1'")['child_uid'],'C')

    def test_shared_child_requires_live_owner_adoption(self):
        self.fixture('graph_normal');self.fixture('finalizer_normal')
        outcomes=self.fixture('cascade_normal')
        self.assertEqual(outcomes[1]['decision'],'shared_child_retained')
        self.assertEqual(outcomes[2]['decision'],'orphan_adopted')
        self.assertEqual(outcomes[3]['decision'],'cascade_complete')
        self.assertEqual(one(self.db,"SELECT status FROM resources WHERE uid='C'")['status'],'active')

    def test_finalizer_blocks_parent_until_cleanup_and_release(self):
        self.fixture('graph_normal')
        steps=json.loads((ROOT/'fixtures/finalizer_normal.json').read_text(encoding='utf-8'))
        for step in steps[:2]:act(self.db,'finalizer',step)
        cascade=json.loads((ROOT/'fixtures/cascade_normal.json').read_text(encoding='utf-8'))
        for step in cascade[:3]:act(self.db,'cascade',step)
        self.assertEqual(act(self.db,'cascade',dict(cascade[3],event_id='early-parent'))['decision'],'finalizer_pending')
        for step in steps[2:]:act(self.db,'finalizer',step)
        self.assertEqual(act(self.db,'cascade',cascade[3])['decision'],'cascade_complete')

    def test_old_controller_receipt_cannot_release_successor_claim(self):
        self.base();self.fixture('graph_failure')
        outcomes=self.fixture('finalizer_failure')
        self.assertEqual(outcomes[3]['decision'],'stale_cleanup_receipt')
        self.assertEqual(outcomes[4]['decision'],'compensation_recorded')
        self.assertEqual(outcomes[6]['decision'],'cleanup_failed')
        self.assertEqual(outcomes[7]['decision'],'retry_opened')
        self.assertEqual(outcomes[-1]['decision'],'finalizer_released')

    def test_foreground_parent_waits_for_child_receipt(self):
        self.base();self.fixture('graph_failure');self.fixture('finalizer_failure')
        outcomes=self.fixture('cascade_failure')
        self.assertEqual(outcomes[1]['decision'],'children_pending')
        self.assertEqual(outcomes[2]['decision'],'child_deleted')
        self.assertEqual(outcomes[3]['decision'],'cascade_complete')
        self.assertEqual(one(self.db,"SELECT status FROM resources WHERE uid='P3'")['status'],'active')

    def test_missing_cleanup_receipt_does_not_clear_finalizer(self):
        self.fixture('graph_normal')
        claim=json.loads((ROOT/'fixtures/finalizer_normal.json').read_text(encoding='utf-8'))
        for step in claim[:2]:act(self.db,'finalizer',step)
        self.assertEqual(act(self.db,'finalizer',{'event_id':'empty-proof','op':'receipt','id':'r-empty','plan':'cleanup-P1','epoch':3,'action_key':'external-X','digest':'','result':'success'})['decision'],'stale_cleanup_receipt')
        self.assertEqual(act(self.db,'finalizer',claim[3])['decision'],'cleanup_incomplete')

    def test_frozen_shared_owner_survives_later_edge_retirement(self):
        self.fixture('graph_normal')
        self.assertEqual(act(self.db,'graph',{'event_id':'retire-p2-c','op':'retire_edge','parent':'P2','child':'C','generation':2})['decision'],'edge_retired')
        self.assertEqual(act(self.db,'cascade',{'event_id':'open-frozen','op':'open','id':'case-frozen','request':'delete-P1'})['decision'],'cascade_open')
        result=act(self.db,'cascade',{'event_id':'try-frozen-child','op':'delete_child','id':'receipt-frozen','case':'case-frozen','child':'C','delete_receipt':'proof','success':True})
        self.assertEqual(result['decision'],'shared_child_retained')
        self.assertEqual(one(self.db,"SELECT status FROM resources WHERE uid='C'")['status'],'active')

    def test_nested_cascade_deletes_leaf_before_parent(self):
        for uid in ('P','C','G'):
            act(self.db,'graph',{'event_id':'reg-'+uid,'op':'register','uid':uid,'name':uid,'generation':1})
        for parent,child in (('P','C'),('C','G')):
            act(self.db,'graph',{'event_id':'edge-'+child,'op':'edge','parent':parent,'child':child,'generation':1})
        act(self.db,'graph',{'event_id':'request-nested','op':'delete_request','id':'request-nested','target':'P','generation':1,'policy':'foreground'})
        act(self.db,'cascade',{'event_id':'open-nested','op':'open','id':'case-nested','request':'request-nested'})
        def child(uid,attempt=1):
            return act(self.db,'cascade',{'event_id':f'delete-{uid}-{attempt}','op':'delete_child','id':f'receipt-{uid}-{attempt}','case':'case-nested','child':uid,'delete_receipt':'proof-'+uid,'success':True})['decision']
        self.assertEqual(child('C'),'descendant_still_active')
        self.assertEqual(child('G'),'child_deleted')
        self.assertEqual(child('C',2),'child_deleted')
        self.assertEqual(act(self.db,'cascade',{'event_id':'close-nested','op':'close','id':'close-nested','case':'case-nested','delete_receipt':'proof-P'})['decision'],'cascade_complete')

    def test_duplicate_cleanup_action_cannot_run_twice(self):
        self.fixture('graph_normal')
        steps=json.loads((ROOT/'fixtures/finalizer_normal.json').read_text(encoding='utf-8'))
        for step in steps[:2]:act(self.db,'finalizer',step)
        duplicate={'event_id':'plan-again','op':'plan','id':'cleanup-again','claim':'claim-P1','action_key':'external-X','digest':'sha256:x'}
        self.assertEqual(act(self.db,'finalizer',duplicate)['decision'],'action_already_planned')
        act(self.db,'finalizer',steps[2])
        self.assertEqual(act(self.db,'finalizer',dict(duplicate,event_id='plan-after-cleanup'))['decision'],'already_cleaned')

    def test_event_conflict_and_full_table_replay(self):
        self.base()
        for name in ('graph_failure','finalizer_failure','cascade_failure'):self.fixture(name)
        for x in json.loads((ROOT/'fixtures/path.json').read_text(encoding='utf-8')):act(self.db,'cascade',x)
        self.assertEqual(act(self.db,'graph',{'event_id':'g1','op':'register','uid':'OTHER','name':'x','generation':1})['decision'],'event_identity_conflict')
        self.assertEqual(Path(deletecourt.__file__).resolve().parents[1],ROOT)
        result=replay(str(self.path));self.assertTrue(result['verified'],result)
        self.assertEqual(result['decisions'],34)

print('module_file',deletecourt.__file__)
