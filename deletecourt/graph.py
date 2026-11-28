from . import scratch
import hashlib
import json
from .store import one,many

SCHEMA='''
CREATE TABLE IF NOT EXISTS resources(uid TEXT PRIMARY KEY,name TEXT,generation INTEGER,status TEXT);
CREATE TABLE IF NOT EXISTS owner_edges(parent_uid TEXT,child_uid TEXT,generation INTEGER,status TEXT,PRIMARY KEY(parent_uid,child_uid));
CREATE TABLE IF NOT EXISTS delete_requests(id TEXT PRIMARY KEY,target_uid TEXT,target_generation INTEGER,policy TEXT,body_hash TEXT,status TEXT);
CREATE TABLE IF NOT EXISTS delete_snapshot(request_id TEXT,child_uid TEXT,child_generation INTEGER,PRIMARY KEY(request_id,child_uid));
CREATE TABLE IF NOT EXISTS delete_snapshot_owners(request_id TEXT,child_uid TEXT,owner_uid TEXT,PRIMARY KEY(request_id,child_uid,owner_uid));
''' + scratch.SCHEMA


def descendants(db,root):
    return many(db,'''WITH RECURSIVE reach(uid) AS (SELECT child_uid FROM owner_edges WHERE parent_uid=? AND status='active' UNION SELECT e.child_uid FROM owner_edges e JOIN reach r ON e.parent_uid=r.uid WHERE e.status='active') SELECT DISTINCT uid FROM reach ORDER BY uid''',(root,))


def handle(db,x):
    op=x['op']
    if op=='scratch-init':
        return scratch.initialize(db,x)
    if op=='scratch-reserve':
        return scratch.reserve(db,x)
    if op=='scratch-pair-open':
        return scratch.pair_open(db,x)
    if op=='scratch-pair-stage':
        return scratch.pair_stage(db,x)
    if op=='scratch-continue':
        return scratch.pair_continue(db,x)
    if op=='register':
        old=one(db,'SELECT * FROM resources WHERE uid=?',(x['uid'],))
        if old:
            if old['name']!=x['name'] or old['generation']!=x['generation']:return {'decision':'resource_identity_conflict'}
            return {'decision':'resource_reused'}
        if x['generation']<1:return {'decision':'invalid_generation'}
        db.execute('INSERT INTO resources VALUES(?,?,?,?)',(x['uid'],x['name'],x['generation'],'active'))
        return {'decision':'resource_registered'}
    if op=='edge':
        parent=one(db,'SELECT * FROM resources WHERE uid=?',(x['parent'],))
        child=one(db,'SELECT * FROM resources WHERE uid=?',(x['child'],))
        if not parent or not child or parent['status']!='active' or child['status']!='active' or x['generation']!=parent['generation']:
            return {'decision':'edge_source_unavailable'}
        if parent['uid']==child['uid'] or any(r['uid']==parent['uid'] for r in descendants(db,child['uid'])):
            return {'decision':'ownership_cycle'}
        old=one(db,'SELECT * FROM owner_edges WHERE parent_uid=? AND child_uid=?',(x['parent'],x['child']))
        if old:return {'decision':'edge_reused' if old['generation']==x['generation'] else 'edge_generation_conflict'}
        db.execute('INSERT INTO owner_edges VALUES(?,?,?,?)',(x['parent'],x['child'],x['generation'],'active'))
        return {'decision':'ownership_recorded'}
    if op=='delete_request':
        body=json.dumps({'target':x['target'],'generation':x['generation'],'policy':x['policy']},sort_keys=True)
        digest=hashlib.sha256(body.encode()).hexdigest()
        old=one(db,'SELECT * FROM delete_requests WHERE id=?',(x['id'],))
        if old:return {'decision':'request_reused' if old['body_hash']==digest else 'request_identity_conflict'}
        root=one(db,'SELECT * FROM resources WHERE uid=?',(x['target'],))
        if not root or root['status']!='active' or root['generation']!=x['generation'] or x['policy'] not in ('foreground','background'):
            return {'decision':'delete_request_denied'}
        children=descendants(db,x['target'])
        db.execute('INSERT INTO delete_requests VALUES(?,?,?,?,?,?)',(x['id'],x['target'],x['generation'],x['policy'],digest,'frozen'))
        for child in children:
            resource=one(db,'SELECT generation FROM resources WHERE uid=?',(child['uid'],))
            db.execute('INSERT INTO delete_snapshot VALUES(?,?,?)',(x['id'],child['uid'],resource['generation']))
            for edge in many(db,"SELECT parent_uid FROM owner_edges WHERE child_uid=? AND status='active'",(child['uid'],)):
                db.execute('INSERT INTO delete_snapshot_owners VALUES(?,?,?)',(x['id'],child['uid'],edge['parent_uid']))
        return {'decision':'snapshot_frozen','children':[c['uid'] for c in children]}
    if op=='retire_edge':
        edge=one(db,'SELECT * FROM owner_edges WHERE parent_uid=? AND child_uid=?',(x['parent'],x['child']))
        if not edge or edge['status']!='active' or x['generation']<=edge['generation']:
            return {'decision':'stale_edge_retirement'}
        db.execute("UPDATE owner_edges SET status='retired',generation=? WHERE parent_uid=? AND child_uid=?",(x['generation'],x['parent'],x['child']))
        return {'decision':'edge_retired'}
    return {'decision':'unknown_operation'}
