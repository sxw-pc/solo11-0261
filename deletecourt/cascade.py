from . import footprint
from .store import one,many

SCHEMA='''
CREATE TABLE IF NOT EXISTS cascade_cases(id TEXT PRIMARY KEY,request_id TEXT,target_uid TEXT,policy TEXT,status TEXT);
CREATE TABLE IF NOT EXISTS cascade_children(case_id TEXT,child_uid TEXT,child_generation INTEGER,status TEXT,PRIMARY KEY(case_id,child_uid));
CREATE TABLE IF NOT EXISTS orphan_records(id TEXT PRIMARY KEY,case_id TEXT,child_uid TEXT,old_parent TEXT,new_owner TEXT,adoption_receipt TEXT,status TEXT);
CREATE TABLE IF NOT EXISTS deletion_receipts(id TEXT PRIMARY KEY,case_id TEXT,resource_uid TEXT,generation INTEGER,result TEXT);
'''


def handle(db,x):
    op=x['op']
    if op=='open':
        request=one(db,'SELECT * FROM delete_requests WHERE id=?',(x['request'],))
        if not request or request['status']!='frozen':return {'decision':'request_unavailable'}
        db.execute('INSERT INTO cascade_cases VALUES(?,?,?,?,?)',(x['id'],request['id'],request['target_uid'],request['policy'],'open'))
        for child in many(db,'SELECT * FROM delete_snapshot WHERE request_id=?',(request['id'],)):
            db.execute('INSERT INTO cascade_children VALUES(?,?,?,?)',(x['id'],child['child_uid'],child['child_generation'],'pending'))
        db.execute("UPDATE delete_requests SET status='executing' WHERE id=?",(request['id'],))
        return {'decision':'cascade_open','children':len(many(db,'SELECT * FROM cascade_children WHERE case_id=?',(x['id'],)))}
    if op=='delete_child':
        case=one(db,'SELECT * FROM cascade_cases WHERE id=?',(x['case'],))
        child=one(db,'SELECT * FROM cascade_children WHERE case_id=? AND child_uid=?',(x['case'],x['child']))
        resource=one(db,'SELECT * FROM resources WHERE uid=?',(x['child'],))
        if not case or case['status']!='open' or not child or child['status']!='pending' or not resource or resource['generation']!=child['child_generation']:
            return {'decision':'child_identity_changed'}
        if one(db,"""SELECT 1 FROM delete_snapshot_owners o JOIN resources p ON p.uid=o.owner_uid
                    WHERE o.request_id=? AND o.child_uid=? AND o.owner_uid!=? AND p.status='active'
                    AND NOT EXISTS(SELECT 1 FROM delete_snapshot s WHERE s.request_id=o.request_id AND s.child_uid=o.owner_uid)""",(case['request_id'],x['child'],case['target_uid'])):
            return {'decision':'shared_child_retained'}
        if one(db,"SELECT 1 FROM owner_edges e JOIN resources r ON r.uid=e.child_uid WHERE e.parent_uid=? AND e.status='active' AND r.status='active'",(x['child'],)):
            return {'decision':'descendant_still_active'}
        if one(db,"SELECT 1 FROM finalizer_claims WHERE resource_uid=? AND status='active'",(x['child'],)):
            return {'decision':'child_finalizer_pending'}
        occupied = footprint.blockers(db,resource['uid'],resource['generation'])
        if occupied:
            return {'decision': 'worker_footprint_attached', 'slots': occupied}
        if not x.get('delete_receipt') or not x['success']:
            return {'decision':'child_delete_failed'}
        db.execute("UPDATE resources SET status='deleted' WHERE uid=?",(x['child'],))
        db.execute("UPDATE cascade_children SET status='deleted' WHERE case_id=? AND child_uid=?",(x['case'],x['child']))
        db.execute('INSERT INTO deletion_receipts VALUES(?,?,?,?,?)',(x['id'],x['case'],x['child'],resource['generation'],'deleted'))
        return {'decision':'child_deleted'}
    if op=='orphan':
        case=one(db,'SELECT * FROM cascade_cases WHERE id=?',(x['case'],))
        child=one(db,'SELECT * FROM cascade_children WHERE case_id=? AND child_uid=?',(x['case'],x['child']))
        if not case or not child or child['status']!='pending' or not x.get('adoption_receipt') or x['new_owner']==case['target_uid']:
            return {'decision':'orphan_denied'}
        new_owner=one(db,"SELECT 1 FROM owner_edges e JOIN resources r ON r.uid=e.parent_uid WHERE e.parent_uid=? AND e.child_uid=? AND e.status='active' AND r.status='active'",(x['new_owner'],x['child']))
        if not new_owner:return {'decision':'new_owner_unproven'}
        db.execute('INSERT INTO orphan_records VALUES(?,?,?,?,?,?,?)',(x['id'],x['case'],x['child'],case['target_uid'],x['new_owner'],x['adoption_receipt'],'accepted'))
        db.execute("UPDATE cascade_children SET status='orphaned' WHERE case_id=? AND child_uid=?",(x['case'],x['child']))
        return {'decision':'orphan_adopted'}
    if op=='close':
        case=one(db,'SELECT * FROM cascade_cases WHERE id=?',(x['case'],))
        if not case or case['status']!='open':return {'decision':'case_unavailable'}
        request=one(db,'SELECT * FROM delete_requests WHERE id=?',(case['request_id'],))
        root=one(db,'SELECT * FROM resources WHERE uid=?',(case['target_uid'],))
        if not root or root['generation']!=request['target_generation'] or root['status']!='active':
            return {'decision':'target_identity_changed'}
        if one(db,"SELECT 1 FROM finalizer_claims WHERE resource_uid=? AND status='active'",(root['uid'],)):
            return {'decision':'finalizer_pending'}
        pending=many(db,"SELECT * FROM cascade_children WHERE case_id=? AND status='pending'",(x['case'],))
        if pending:return {'decision':'children_pending','children':[c['child_uid'] for c in pending]}
        if case['policy']=='foreground' and one(db,"SELECT 1 FROM cascade_children WHERE case_id=? AND status NOT IN ('deleted','orphaned')",(x['case'],)):
            return {'decision':'foreground_blocked'}
        occupied = footprint.blockers(db,root['uid'],root['generation'])
        if occupied:
            return {'decision': 'worker_footprint_attached', 'slots': occupied}
        if not x.get('delete_receipt'):return {'decision':'parent_receipt_missing'}
        db.execute("UPDATE resources SET status='deleted' WHERE uid=?",(root['uid'],))
        db.execute("UPDATE owner_edges SET status='retired' WHERE parent_uid=? AND status='active'",(root['uid'],))
        db.execute("UPDATE cascade_cases SET status='complete' WHERE id=?",(x['case'],))
        db.execute("UPDATE delete_requests SET status='complete' WHERE id=?",(request['id'],))
        db.execute('INSERT INTO deletion_receipts VALUES(?,?,?,?,?)',(x['id'],x['case'],root['uid'],root['generation'],'deleted'))
        return {'decision':'cascade_complete','policy':case['policy']}
    return {'decision':'unknown_operation'}
