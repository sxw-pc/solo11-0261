"""Run simulated cleanup work against physically owned scratch extents."""
import itertools
import json
from .store import one, many

SCHEMA = """
CREATE TABLE IF NOT EXISTS scratch_tapes (id TEXT PRIMARY KEY, length INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS scratch_uses (id TEXT PRIMARY KEY, tape TEXT NOT NULL,
    resource TEXT NOT NULL, start INTEGER NOT NULL, end INTEGER NOT NULL, status TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS scratch_wipes (id TEXT PRIMARY KEY, owned_use TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS scratch_pairs (id TEXT PRIMARY KEY, kind TEXT NOT NULL,
    tapes TEXT NOT NULL, records TEXT NOT NULL, required INTEGER NOT NULL, status TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS scratch_pair_sides (ticket TEXT NOT NULL, tape TEXT NOT NULL,
    base INTEGER NOT NULL, offsets TEXT NOT NULL, slots TEXT NOT NULL, records INTEGER NOT NULL,
    status TEXT NOT NULL, PRIMARY KEY (ticket, tape));
CREATE TABLE IF NOT EXISTS scratch_pair_cells (ticket TEXT NOT NULL, tape TEXT NOT NULL,
    slot INTEGER NOT NULL, record INTEGER NOT NULL, value INTEGER NOT NULL,
    PRIMARY KEY (ticket, tape, slot));
CREATE TABLE IF NOT EXISTS scratch_pair_mappings (ticket TEXT NOT NULL, scope TEXT NOT NULL,
    offsets TEXT NOT NULL, records INTEGER NOT NULL, status TEXT NOT NULL,
    PRIMARY KEY (ticket, scope));
"""

PAIR_MAX_SLOTS = 12
PAIR_MAX_RECORDS = 5
PAIR_MAX_SEGMENTS = 2


def initialize(db, cmd):
    length=cmd['length']
    if type(length) is not int or not 1<=length<=32:
        return {'decision':'invalid_scratch_size'}
    if one(db,'SELECT 1 FROM scratch_tapes WHERE id=?',(cmd['tape'],)):
        return {'decision':'scratch_exists'}
    db.execute('INSERT INTO scratch_tapes VALUES(?,?)',(cmd['tape'],length))
    return {'decision':'scratch_initialized'}


def reserve(db, cmd):
    tape=one(db,'SELECT length FROM scratch_tapes WHERE id=?',(cmd['tape'],))
    owner=one(db,"SELECT uid FROM resources WHERE uid=? AND status='active'",(cmd['resource'],))
    start,end=cmd['start'],cmd['end']
    if not tape or not owner or any(type(v) is not int for v in (start,end)) or not 0<=start<end<=tape['length']:
        return {'decision':'invalid_scratch_claim'}
    if one(db,'SELECT 1 FROM scratch_uses WHERE id=?',(cmd['id'],)):
        return {'decision':'scratch_use_exists'}
    if one(db,"""SELECT id FROM scratch_uses WHERE tape=? AND status='held'
          AND start<? AND end>?""",(cmd['tape'],end,start)):
        return {'decision':'scratch_extent_held'}
    db.execute('INSERT INTO scratch_uses VALUES(?,?,?,?,?,?)',(cmd['id'],cmd['tape'],cmd['resource'],start,end,'held'))
    return {'decision':'scratch_reserved'}


def wipe(db, cmd):
    actual=one(db,"SELECT * FROM scratch_uses WHERE id=? AND status='held'",(cmd['use'],))
    if not actual or actual['resource']!=cmd['resource']:
        return {'decision':'scratch_wipe_unavailable'}
    db.execute("UPDATE scratch_uses SET status='wiped' WHERE id=?",(actual['id'],))
    db.execute('INSERT INTO scratch_wipes VALUES(?,?)',(cmd['event_id'],actual['id']))
    return {'decision':'scratch_wiped'}


def free_slots(db, tape):
    """Slots with no held use right now; planned-but-unfinished cleanup does not count."""
    row=one(db,'SELECT length FROM scratch_tapes WHERE id=?',(tape,))
    if not row:
        return None
    held=set()
    for use in many(db,"SELECT start,end FROM scratch_uses WHERE tape=? AND status='held'",(tape,)):
        held.update(range(use['start'],use['end']))
    return [slot for slot in range(row['length']) if slot not in held]


def _runs(offsets):
    return 1+sum(1 for prev,cur in zip(offsets,offsets[1:]) if cur!=prev+1)


def _candidates(count, head_contiguous):
    for combo in itertools.combinations(range(PAIR_MAX_SLOTS),count):
        if _runs(combo)>PAIR_MAX_SEGMENTS:
            continue
        if head_contiguous and count>=2 and combo[1]!=combo[0]+1:
            continue
        yield combo


def _bases(avail, offsets):
    return [base for base in range(PAIR_MAX_SLOTS) if all(base+o in avail for o in offsets)]


def solve_local(avail, count, required=1):
    """Regular per-disk allocation: largest deliverable prefix on one tape."""
    avail=set(avail)
    for k in range(count,required-1,-1):
        for offsets in _candidates(k,False):
            bases=_bases(avail,offsets)
            if bases:
                return {'records':k,'offsets':list(offsets),'base':bases[0]}
    return None


def solve_shared(avail_self, avail_other, other_slots, count, required):
    """Portable firmware layout: one relative offset table plus one base per station.

    When the other side is already staged, its physical slots are fixed evidence;
    only the not-yet-issued description (base/offsets) is re-derived around them.
    """
    avail_self=set(avail_self)
    top=min(count,len(other_slots)) if other_slots is not None else count
    for k in range(top,required-1,-1):
        for offsets in _candidates(k,True):
            bases_self=_bases(avail_self,offsets)
            if not bases_self:
                continue
            if other_slots is None:
                bases_other=_bases(avail_other,offsets)
            else:
                bases_other=[b for b in range(PAIR_MAX_SLOTS)
                             if all(b+offsets[i]==other_slots[i] for i in range(k))]
            if bases_other:
                return {'records':k,'offsets':list(offsets),
                        'base_self':bases_self[0],'base_other':bases_other[0]}
    return None


def pair_open(db, cmd):
    kind=cmd.get('kind')
    tapes=cmd.get('tapes')
    records=cmd.get('records')
    required=cmd.get('required')
    if (kind not in ('portable','independent')
            or not isinstance(tapes,list) or len(tapes)!=2 or tapes[0]==tapes[1]
            or not isinstance(records,list) or not 1<=len(records)<=PAIR_MAX_RECORDS
            or any(type(v) is not int for v in records)
            or type(required) is not int or not 1<=required<=len(records)):
        return {'decision':'invalid_scratch_pair'}
    for tape in tapes:
        row=one(db,'SELECT length FROM scratch_tapes WHERE id=?',(tape,))
        if not row or row['length']>PAIR_MAX_SLOTS:
            return {'decision':'invalid_scratch_pair'}
    if one(db,'SELECT 1 FROM scratch_pairs WHERE id=?',(cmd['ticket'],)):
        return {'decision':'scratch_pair_exists'}
    db.execute('INSERT INTO scratch_pairs VALUES(?,?,?,?,?,?)',
               (cmd['ticket'],kind,json.dumps(tapes),json.dumps(records),required,'staging'))
    return {'decision':'scratch_pair_opened','ticket':cmd['ticket']}


def _occupy(db, ticket, tape, slots, records):
    """Take real exclusive rights on the current physical extent, one slot per record."""
    for slot in slots:
        if one(db,"SELECT 1 FROM scratch_uses WHERE tape=? AND status='held' AND start<? AND end>?",
               (tape,slot+1,slot)):
            return False
    for record,slot in enumerate(slots):
        db.execute('INSERT INTO scratch_uses VALUES(?,?,?,?,?,?)',
                   ('pair:%s:%s:%d'%(ticket,tape,slot),tape,ticket,slot,slot+1,'held'))
        db.execute('INSERT INTO scratch_pair_cells VALUES(?,?,?,?,?)',
                   (ticket,tape,slot,record,records[record]))
    return True


def _issue(db, ticket):
    db.execute("UPDATE scratch_pair_sides SET status='ready' WHERE ticket=?",(ticket,))
    db.execute("UPDATE scratch_pairs SET status='ready' WHERE id=?",(ticket,))


def _ready_result(db, ticket):
    tapes=json.loads(ticket['tapes'])
    sides={s['tape']:s for s in many(db,'SELECT * FROM scratch_pair_sides WHERE ticket=?',(ticket['id'],))}
    mappings={m['scope']:m for m in many(db,'SELECT * FROM scratch_pair_mappings WHERE ticket=?',(ticket['id'],))}
    if ticket['kind']=='portable':
        shared=mappings['shared']
        return {'decision':'scratch_pair_ready','ticket':ticket['id'],
                'receipt':{'kind':'portable','records':shared['records'],
                           'mapping':{'offsets':json.loads(shared['offsets']),
                                      'bases':{t:sides[t]['base'] for t in tapes}}}}
    return {'decision':'scratch_pair_ready','ticket':ticket['id'],
            'receipt':{'kind':'independent','records':mappings[tapes[0]]['records'],
                       'mappings':{t:{'base':sides[t]['base'],
                                      'offsets':json.loads(mappings[t]['offsets'])} for t in tapes}}}


def pair_stage(db, cmd):
    ticket=one(db,'SELECT * FROM scratch_pairs WHERE id=?',(cmd.get('ticket'),))
    if not ticket:
        return {'decision':'scratch_pair_unknown'}
    tapes=json.loads(ticket['tapes'])
    tape=cmd.get('tape')
    if tape not in tapes:
        return {'decision':'scratch_pair_tape_foreign'}
    if ticket['status']=='ready':
        return _ready_result(db,ticket)
    other=tapes[1] if tape==tapes[0] else tapes[0]
    if one(db,'SELECT 1 FROM scratch_pair_sides WHERE ticket=? AND tape=?',(ticket['id'],tape)):
        return {'decision':'scratch_pair_staged','ticket':ticket['id'],'tape':tape}
    records=json.loads(ticket['records'])
    required=ticket['required']
    other_side=one(db,'SELECT * FROM scratch_pair_sides WHERE ticket=? AND tape=?',(ticket['id'],other))
    avail_self=free_slots(db,tape)
    if ticket['kind']=='portable':
        other_slots=json.loads(other_side['slots']) if other_side else None
        avail_other=None if other_side else free_slots(db,other)
        plan=solve_shared(avail_self,avail_other,other_slots,len(records),required)
        slots=plan and [plan['base_self']+o for o in plan['offsets']]
        if not plan or not _occupy(db,ticket['id'],tape,slots,records):
            return {'decision':'scratch_pair_blocked','ticket':ticket['id'],'tape':tape}
        db.execute('INSERT INTO scratch_pair_sides VALUES(?,?,?,?,?,?,?)',
                   (ticket['id'],tape,plan['base_self'],json.dumps(plan['offsets']),
                    json.dumps(slots),plan['records'],'staged'))
        if not other_side:
            return {'decision':'scratch_pair_staged','ticket':ticket['id'],'tape':tape}
        db.execute('UPDATE scratch_pair_sides SET base=?,offsets=? WHERE ticket=? AND tape=?',
                   (plan['base_other'],json.dumps(plan['offsets']),ticket['id'],other))
        db.execute('INSERT INTO scratch_pair_mappings VALUES(?,?,?,?,?)',
                   (ticket['id'],'shared',json.dumps(plan['offsets']),plan['records'],'issued'))
        _issue(db,ticket['id'])
        return _ready_result(db,one(db,'SELECT * FROM scratch_pairs WHERE id=?',(ticket['id'],)))
    plan=solve_local(avail_self,len(records),required)
    slots=plan and [plan['base']+o for o in plan['offsets']]
    if not plan or not _occupy(db,ticket['id'],tape,slots,records):
        return {'decision':'scratch_pair_blocked','ticket':ticket['id'],'tape':tape}
    db.execute('INSERT INTO scratch_pair_sides VALUES(?,?,?,?,?,?,?)',
               (ticket['id'],tape,plan['base'],json.dumps(plan['offsets']),
                json.dumps(slots),plan['records'],'staged'))
    if not other_side:
        return {'decision':'scratch_pair_staged','ticket':ticket['id'],'tape':tape}
    delivered=min(plan['records'],other_side['records'])
    for scope,offsets in ((tape,plan['offsets'][:delivered]),
                          (other,json.loads(other_side['offsets'])[:delivered])):
        db.execute('INSERT INTO scratch_pair_mappings VALUES(?,?,?,?,?)',
                   (ticket['id'],scope,json.dumps(offsets),delivered,'issued'))
    _issue(db,ticket['id'])
    return _ready_result(db,one(db,'SELECT * FROM scratch_pairs WHERE id=?',(ticket['id'],)))


def pair_continue(db, cmd):
    ticket=one(db,'SELECT * FROM scratch_pairs WHERE id=?',(cmd.get('ticket'),))
    if not ticket:
        return {'decision':'scratch_pair_unknown'}
    tapes=json.loads(ticket['tapes'])
    tape=cmd.get('tape')
    if tape not in tapes:
        return {'decision':'scratch_pair_tape_foreign'}
    if ticket['status']!='ready':
        return {'decision':'scratch_pair_unavailable'}
    if ticket['kind']=='portable':
        mapping=one(db,"SELECT * FROM scratch_pair_mappings WHERE ticket=? AND scope='shared'",(ticket['id'],))
    else:
        mapping=one(db,'SELECT * FROM scratch_pair_mappings WHERE ticket=? AND scope=?',(ticket['id'],tape))
    offsets=json.loads(mapping['offsets'])
    if cmd.get('offsets')!=offsets:
        return {'decision':'scratch_mapping_foreign'}
    side=one(db,'SELECT * FROM scratch_pair_sides WHERE ticket=? AND tape=?',(ticket['id'],tape))
    wanted=[cmd['record']] if type(cmd.get('record')) is int else list(range(len(offsets)))
    values=[]
    for record in wanted:
        if not 0<=record<len(offsets):
            return {'decision':'scratch_record_unavailable'}
        slot=side['base']+offsets[record]
        held=one(db,"SELECT 1 FROM scratch_uses WHERE id=? AND status='held'",
                 ('pair:%s:%s:%d'%(ticket['id'],tape,slot),))
        cell=one(db,'SELECT value FROM scratch_pair_cells WHERE ticket=? AND tape=? AND slot=?',
                 (ticket['id'],tape,slot))
        if not held or not cell:
            return {'decision':'scratch_extent_lost'}
        values.append(cell['value'])
    return {'decision':'scratch_continued','ticket':ticket['id'],'tape':tape,'values':values}
