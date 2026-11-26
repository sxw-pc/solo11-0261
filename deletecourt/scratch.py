"""Run simulated cleanup work against physically owned scratch extents."""
from .store import one

SCHEMA = """
CREATE TABLE IF NOT EXISTS scratch_tapes (id TEXT PRIMARY KEY, length INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS scratch_uses (id TEXT PRIMARY KEY, tape TEXT NOT NULL,
    resource TEXT NOT NULL, start INTEGER NOT NULL, end INTEGER NOT NULL, status TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS scratch_wipes (id TEXT PRIMARY KEY, owned_use TEXT NOT NULL);
"""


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
