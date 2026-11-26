"""Observe ownership through a real local subscriber and record its gate decisions."""
import json

from .store import many, one

SCHEMA = """
CREATE TABLE IF NOT EXISTS watchers(
    id TEXT PRIMARY KEY, child TEXT NOT NULL, owners TEXT NOT NULL,
    watermark INTEGER NOT NULL, fence_event TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS watch_deliveries(
    id TEXT PRIMARY KEY, watcher TEXT NOT NULL, owner TEXT NOT NULL,
    fence_event TEXT NOT NULL, payload TEXT NOT NULL
);
"""


def visible_owners(db, child):
    rows = many(db, """SELECT e.parent_uid FROM owner_edges e JOIN resources r ON r.uid=e.parent_uid
        WHERE e.status='active' AND r.status='active' AND e.child_uid=? ORDER BY e.parent_uid""", (child,))
    return [row['parent_uid'] for row in rows]


def capture(db, command):
    watch = one(db,'SELECT * FROM watchers WHERE id=?',(command['watcher'],))
    if command['op']=='watch-open':
        if watch:
            return {'decision': 'watch_already_open'}
        child = one(db,"SELECT uid FROM resources WHERE uid=? AND status='active'",(command['child'],))
        if not child:
            return {'decision': 'watch_child_unavailable'}
        watched = child['uid']
    else:
        if not watch:
            return {'decision':'watch_unknown'}
        watched = watch['child']
    owners = visible_owners(db, watched)
    fence = one(db, 'SELECT COALESCE(MAX(seq),0) AS seq FROM events')['seq']
    db.execute("""INSERT INTO watchers VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
        owners=excluded.owners,watermark=excluded.watermark,fence_event=excluded.fence_event""",
        (command['watcher'], watched, json.dumps(owners), fence, command['event_id']))
    return {'decision': 'watch_serving' if owners else 'watch_held', 'owners': owners, 'watermark': fence}


def deliver(db, command):
    watch = one(db,'SELECT * FROM watchers WHERE id=?',(command['watcher'],))
    if not watch:
        return {'decision':'watch_unknown'}
    registered = json.loads(watch['owners'])
    actual = visible_owners(db, watch['child'])
    eligible = sorted(set(registered).intersection(actual))
    if not eligible:
        return {'decision':'watch_delivery_held'}
    owner = eligible[0]
    db.execute('INSERT INTO watch_deliveries VALUES(?,?,?,?,?)',
        (command['event_id'], watch['id'], owner, watch['fence_event'], command['payload']))
    return {'decision':'watch_delivered', 'owner':owner}


def handle(db, command):
    if command['op'] in ('watch-open','watch-sample'):
        return capture(db, command)
    if command['op']=='watch-deliver':
        return deliver(db, command)
    return {'decision':'unknown_operation'}
