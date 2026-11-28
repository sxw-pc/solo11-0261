from contextlib import closing
import tempfile
import unittest
from pathlib import Path

from deletecourt import scratch
from deletecourt.store import act, connect, replay, many


def _portable_receipt_after_cleanup(path, wipe_order):
    """Reach W free {0,2,3} / E free {0,1,3} by wiping temp work in the given order."""
    with closing(connect(str(path))) as db:
        count=[0]
        def send(module, **fields):
            count[0]+=1
            return act(db, module, dict(fields, event_id='ev%d'%count[0]))
        for tape, held in (('W',[(1,2),(4,6)]),('E',[(2,3),(4,6)])):
            send('graph', op='register', uid='holder-'+tape, name='holder-'+tape, generation=1)
            send('graph', op='register', uid='temp-'+tape, name='temp-'+tape, generation=1)
            send('graph', op='scratch-init', tape=tape, length=6)
            for i,(start,end) in enumerate(held):
                send('graph', op='scratch-reserve', id='%s-old-%d'%(tape,i), resource='holder-'+tape, tape=tape, start=start, end=end)
        for tape, ranges in (('W',[(0,1),(2,4)]),('E',[(0,2),(3,4)])):
            for i,(start,end) in enumerate(ranges):
                send('graph', op='scratch-reserve', id='%s-temp-%d'%(tape,i), resource='temp-'+tape, tape=tape, start=start, end=end)
        for tape,i in wipe_order:
            assert send('finalizer', op='scratch-wipe', use='%s-temp-%d'%(tape,i), resource='temp-'+tape)['decision']=='scratch_wiped'
        send('graph', op='scratch-pair-open', ticket='pair-1', kind='portable', tapes=['W','E'], records=[11,17,29], required=2)
        send('graph', op='scratch-pair-stage', ticket='pair-1', tape='W')
        ready=send('graph', op='scratch-pair-stage', ticket='pair-1', tape='E')
        assert ready['decision']=='scratch_pair_ready'
        return ready['receipt']


class ScratchPairTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/'pair.sqlite'
        self.db=connect(str(self.path))
        self.seq=0

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def send(self, op, module='graph', **fields):
        self.seq+=1
        return act(self.db, module, dict(fields, op=op, event_id='e%d'%self.seq))

    def disk(self, tape, held_ranges, length=6):
        holder='holder-'+tape
        self.assertEqual(self.send('register', uid=holder, name=holder, generation=1)['decision'],'resource_registered')
        self.assertEqual(self.send('scratch-init', tape=tape, length=length)['decision'],'scratch_initialized')
        for i,(start,end) in enumerate(held_ranges):
            self.assertEqual(self.send('scratch-reserve', id='%s-hold-%d'%(tape,i), resource=holder,
                                       tape=tape, start=start, end=end)['decision'],'scratch_reserved')

    def default_disks(self):
        # cleanup finished: W free {0,2,3}, E free {0,1,3}; old allocations stay put
        self.disk('W',[(1,2),(4,6)])
        self.disk('E',[(2,3),(4,6)])

    def open_pair(self, ticket='pair-1', kind='portable', tapes=('W','E'), records=(11,17,29), required=2):
        return self.send('scratch-pair-open', ticket=ticket, kind=kind, tapes=list(tapes),
                         records=list(records), required=required)

    def stage(self, tape, ticket='pair-1'):
        return self.send('scratch-pair-stage', ticket=ticket, tape=tape)

    def read(self, tape, offsets, ticket='pair-1', record=None):
        fields=dict(ticket=ticket, tape=tape, offsets=list(offsets))
        if record is not None:
            fields['record']=record
        return self.send('scratch-continue', **fields)

    def held_slots(self, tape, resource):
        slots=set()
        for row in many(self.db, "SELECT start,end FROM scratch_uses WHERE tape=? AND resource=? AND status='held'",(tape,resource)):
            slots.update(range(row['start'],row['end']))
        return slots

    def test_shared_firmware_layout_uses_per_station_bases(self):
        self.default_disks()
        # regular per-disk max-prefix allocation with each side's minimum free slot as base
        west=scratch.solve_local(scratch.free_slots(self.db,'W'),3)
        east=scratch.solve_local(scratch.free_slots(self.db,'E'),3)
        self.assertEqual((west['offsets'],west['base']),([0,2,3],0))
        self.assertEqual((east['offsets'],east['base']),([0,1,3],0))
        # both tables have full count, yet neither can really read 3 records on the other station
        self.assertFalse(all(o in {0,1,3} for o in west['offsets']))
        self.assertFalse(all(o in {0,2,3} for o in east['offsets']))
        # mechanical same-address intersection cannot serve the contiguous first-two workset
        intersection=set(scratch.free_slots(self.db,'W'))&set(scratch.free_slots(self.db,'E'))
        self.assertEqual(intersection,{0,3})
        self.assertIsNone(scratch.solve_shared(intersection,intersection,None,3,2))
        # the paired ticket searches executable bases and a common layout instead
        self.assertEqual(self.open_pair()['decision'],'scratch_pair_opened')
        first=self.stage('W')
        self.assertEqual(first['decision'],'scratch_pair_staged')
        self.assertNotIn('receipt',first)
        second=self.stage('E')
        self.assertEqual(second['decision'],'scratch_pair_ready')
        receipt=second['receipt']
        self.assertEqual(receipt['kind'],'portable')
        self.assertEqual(receipt['records'],2)
        self.assertEqual(receipt['mapping'],{'offsets':[0,1],'bases':{'W':2,'E':0}})
        # two exclusive rights really held on the current physical extents
        self.assertEqual(self.held_slots('W','pair-1'),{2,3})
        self.assertEqual(self.held_slots('E','pair-1'),{0,1})
        # protected old allocations were neither moved nor written
        self.assertEqual(self.held_slots('W','holder-W'),{1,4,5})
        self.assertEqual(self.held_slots('E','holder-E'),{2,4,5})
        # both readers fetch the same original values through the shared table, no offset rewriting
        self.assertEqual(self.read('W',[0,1])['values'],[11,17])
        self.assertEqual(self.read('E',[0,1])['values'],[11,17])
        # the third record stays queued: only the really occupied prefix was issued
        self.assertEqual(self.read('W',[0,1],record=2)['decision'],'scratch_record_unavailable')
        self.assertTrue(replay(str(self.path))['verified'])

    def test_independent_mapping_delivers_full_checkpoint_and_rejects_foreign(self):
        self.default_disks()
        self.disk('W2',[(1,2),(4,6)])
        self.disk('E2',[(2,3),(4,6)])
        self.assertEqual(self.open_pair(ticket='pair-ind',kind='independent')['decision'],'scratch_pair_opened')
        self.assertEqual(self.stage('W','pair-ind')['decision'],'scratch_pair_staged')
        ready=self.stage('E','pair-ind')
        self.assertEqual(ready['decision'],'scratch_pair_ready')
        receipt=ready['receipt']
        self.assertEqual(receipt['records'],3)
        self.assertEqual(receipt['mappings']['W'],{'base':0,'offsets':[0,2,3]})
        self.assertEqual(receipt['mappings']['E'],{'base':0,'offsets':[0,1,3]})
        # each reader uses its own frozen table and may read record by record
        self.assertEqual(self.read('W',[0,2,3],'pair-ind')['values'],[11,17,29])
        self.assertEqual(self.read('E',[0,1,3],'pair-ind',record=2)['values'],[29])
        self.assertEqual(self.read('W',[0,2,3],'pair-ind',record=0)['values'],[11])
        # a client holding W's mapping is rejected at E
        self.assertEqual(self.read('E',[0,2,3],'pair-ind')['decision'],'scratch_mapping_foreign')
        # the portable delegation on a twin pair really delivers less data
        self.assertEqual(self.open_pair(ticket='pair-fw',kind='portable',tapes=('W2','E2'))['decision'],'scratch_pair_opened')
        self.stage('W2','pair-fw')
        firmware=self.stage('E2','pair-fw')['receipt']
        self.assertEqual(firmware['records'],2)
        self.assertEqual(self.read('W2',[0,1],'pair-fw')['values'],[11,17])
        self.assertTrue(replay(str(self.path))['verified'])

    def test_preemption_replans_second_side_without_moving_first(self):
        self.disk('W',[(1,2),(4,6)])   # free {0,2,3}
        self.disk('E',[(2,3),(5,6)])   # free {0,1,3,4}
        self.open_pair()
        self.assertEqual(self.stage('W')['decision'],'scratch_pair_staged')
        self.assertEqual(self.held_slots('W','pair-1'),{2,3})
        # another task legitimately takes the planned target slots on E first
        self.send('register', uid='preemptor', name='preemptor', generation=1)
        self.assertEqual(self.send('scratch-reserve', id='preempt-1', resource='preemptor',
                                   tape='E', start=0, end=2)['decision'],'scratch_reserved')
        ready=self.stage('E')
        self.assertEqual(ready['decision'],'scratch_pair_ready')
        self.assertEqual(ready['receipt']['mapping'],{'offsets':[0,1],'bases':{'W':2,'E':3}})
        # the first side never moved, the preemptor's space was never released or re-taken
        self.assertEqual(self.held_slots('W','pair-1'),{2,3})
        self.assertEqual(self.held_slots('E','pair-1'),{3,4})
        self.assertEqual(self.held_slots('E','preemptor'),{0,1})
        self.assertEqual(self.read('W',[0,1])['values'],[11,17])
        self.assertEqual(self.read('E',[0,1])['values'],[11,17])
        self.assertTrue(replay(str(self.path))['verified'])

    def test_preemption_blocks_until_cleanup_then_retry_succeeds(self):
        self.default_disks()
        self.open_pair()
        self.stage('W')
        self.send('register', uid='preemptor', name='preemptor', generation=1)
        self.send('scratch-reserve', id='preempt-1', resource='preemptor', tape='E', start=0, end=2)
        self.assertEqual(self.stage('E')['decision'],'scratch_pair_blocked')
        # retrying while still blocked changes nothing
        self.assertEqual(self.stage('E')['decision'],'scratch_pair_blocked')
        self.assertEqual(self.held_slots('E','pair-1'),set())
        self.assertEqual(self.held_slots('W','pair-1'),{2,3})
        self.assertEqual(self.held_slots('E','preemptor'),{0,1})
        # the preemptor's cleanup finishes for real, then the retry goes through
        self.assertEqual(self.send('scratch-wipe', module='finalizer', use='preempt-1',
                                   resource='preemptor')['decision'],'scratch_wiped')
        ready=self.stage('E')
        self.assertEqual(ready['decision'],'scratch_pair_ready')
        self.assertEqual(ready['receipt']['mapping'],{'offsets':[0,1],'bases':{'W':2,'E':0}})
        # re-submitting the first side recognizes the prepared pair instead of re-acquiring
        self.assertEqual(self.stage('W'),ready)
        self.assertEqual(len(many(self.db,"SELECT id FROM scratch_uses WHERE resource='pair-1'")),4)
        self.assertEqual(self.read('W',[0,1])['values'],[11,17])
        self.assertEqual(self.read('E',[0,1])['values'],[11,17])
        self.assertTrue(replay(str(self.path))['verified'])

    def test_cleanup_order_does_not_shape_the_layout(self):
        orders=[[('W',0),('W',1),('E',0),('E',1)],
                [('E',1),('W',1),('E',0),('W',0)]]
        receipts=[]
        for i,order in enumerate(orders):
            path=Path(self.tmp.name)/('order%d.sqlite'%i)
            receipts.append(_portable_receipt_after_cleanup(str(path),order))
            self.assertTrue(replay(str(path))['verified'])
        self.assertEqual(receipts[0],receipts[1])
        self.assertEqual(receipts[0]['mapping'],{'offsets':[0,1],'bases':{'W':2,'E':0}})

    def test_other_fragmentation_distribution(self):
        self.disk('W',[(0,1),(4,5)])   # free {1,2,3,5}
        self.disk('E',[(1,2),(3,4)])   # free {0,2,4,5}
        self.disk('W2',[(0,1),(4,5)])
        self.disk('E2',[(1,2),(3,4)])
        self.open_pair()
        self.stage('W')
        receipt=self.stage('E')['receipt']
        self.assertEqual(receipt['records'],2)
        self.assertEqual(receipt['mapping'],{'offsets':[0,1],'bases':{'W':1,'E':4}})
        self.assertEqual(self.read('W',[0,1])['values'],[11,17])
        self.assertEqual(self.read('E',[0,1])['values'],[11,17])
        self.open_pair(ticket='pair-ind',kind='independent',tapes=('W2','E2'))
        self.stage('W2','pair-ind')
        independent=self.stage('E2','pair-ind')['receipt']
        self.assertEqual(independent['records'],3)
        self.assertEqual(independent['mappings']['W2'],{'base':1,'offsets':[0,1,2]})
        self.assertEqual(independent['mappings']['E2'],{'base':2,'offsets':[0,2,3]})
        self.assertEqual(self.read('E2',[0,2,3],'pair-ind')['values'],[11,17,29])
        self.assertTrue(replay(str(self.path))['verified'])

    def test_issued_mapping_is_preserved_and_never_masked(self):
        self.default_disks()
        self.open_pair()
        self.stage('W')
        self.stage('E')
        self.assertEqual(self.read('W',[0,1])['values'],[11,17])
        # the ticket's own occupancy is later wiped: reads fail honestly, nothing is renamed
        self.send('scratch-wipe', module='finalizer', use='pair:pair-1:W:2', resource='pair-1')
        self.assertEqual(self.read('W',[0,1])['decision'],'scratch_extent_lost')
        self.assertEqual(self.read('E',[0,1])['values'],[11,17])
        # re-staging returns the preserved mapping and positions, not a masked re-layout
        ready=self.stage('W')
        self.assertEqual(ready['receipt']['mapping'],{'offsets':[0,1],'bases':{'W':2,'E':0}})
        self.assertTrue(replay(str(self.path))['verified'])

    def test_pair_contract_validation(self):
        self.default_disks()
        self.disk('BIG',[],length=13)
        self.assertEqual(self.open_pair(tapes=('W','BIG'))['decision'],'invalid_scratch_pair')
        self.assertEqual(self.open_pair(tapes=('W','W'))['decision'],'invalid_scratch_pair')
        self.assertEqual(self.open_pair(tapes=('W','MISSING'))['decision'],'invalid_scratch_pair')
        self.assertEqual(self.open_pair(records=(1,2,3,4,5,6))['decision'],'invalid_scratch_pair')
        self.assertEqual(self.open_pair(required=4)['decision'],'invalid_scratch_pair')
        self.assertEqual(self.open_pair(kind='magic')['decision'],'invalid_scratch_pair')
        self.assertEqual(self.open_pair()['decision'],'scratch_pair_opened')
        self.assertEqual(self.open_pair()['decision'],'scratch_pair_exists')
        self.assertEqual(self.stage('W','no-such')['decision'],'scratch_pair_unknown')
        self.assertEqual(self.stage('BIG')['decision'],'scratch_pair_tape_foreign')
        # no continuable receipt exists before both sides are prepared
        self.assertEqual(self.read('W',[0,1])['decision'],'scratch_pair_unavailable')
        self.stage('W')
        self.assertEqual(self.read('W',[0,1])['decision'],'scratch_pair_unavailable')
        self.stage('E')
        self.assertEqual(self.read('W',[0,2])['decision'],'scratch_mapping_foreign')
        self.assertTrue(replay(str(self.path))['verified'])
