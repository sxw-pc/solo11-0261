from . import stripebytes
from . import stripe
from .store import one,many

SCHEMA='''
CREATE TABLE IF NOT EXISTS finalizer_claims(id TEXT PRIMARY KEY,resource_uid TEXT,controller TEXT,epoch INTEGER,status TEXT);
CREATE TABLE IF NOT EXISTS cleanup_plans(id TEXT PRIMARY KEY,claim_id TEXT,resource_uid TEXT,epoch INTEGER,action_key TEXT,digest TEXT,status TEXT,attempt INTEGER);
CREATE TABLE IF NOT EXISTS cleanup_receipts(id TEXT PRIMARY KEY,plan_id TEXT,epoch INTEGER,action_key TEXT,digest TEXT,result TEXT,status TEXT);
CREATE TABLE IF NOT EXISTS compensation_cases(id TEXT PRIMARY KEY,plan_id TEXT,old_epoch INTEGER,new_epoch INTEGER,status TEXT);
''' + stripe.OBSERVATION_SCHEMA + stripebytes.SCHEMA


def handle(db,x):
    op=x['op']
    if op=='fragment_byte_write':
        return stripebytes.write_byte(db,x)
    if op=='stripe_observation':
        return stripe.record(db,x)
    if op=='claim':
        resource=one(db,'SELECT * FROM resources WHERE uid=?',(x['resource'],))
        if not resource or resource['status']=='deleted' or x['epoch']<1:return {'decision':'resource_unavailable'}
        current=one(db,"SELECT * FROM finalizer_claims WHERE resource_uid=? AND status='active' ORDER BY epoch DESC LIMIT 1",(x['resource'],))
        if current and x['epoch']<=current['epoch']:return {'decision':'stale_controller'}
        if current:
            db.execute("UPDATE finalizer_claims SET status='superseded' WHERE id=?",(current['id'],))
            db.execute("UPDATE cleanup_plans SET status='stale' WHERE claim_id=? AND status IN ('planned','retry')",(current['id'],))
        db.execute('INSERT INTO finalizer_claims VALUES(?,?,?,?,?)',(x['id'],x['resource'],x['controller'],x['epoch'],'active'))
        return {'decision':'finalizer_claimed'}
    if op=='plan':
        claim=one(db,'SELECT * FROM finalizer_claims WHERE id=?',(x['claim'],))
        if not claim or claim['status']!='active' or not x.get('action_key') or not x.get('digest'):
            return {'decision':'plan_denied'}
        prior=one(db,'SELECT * FROM cleanup_plans WHERE resource_uid=? AND action_key=? AND status IN ("planned","retry","complete")',(claim['resource_uid'],x['action_key']))
        if prior:return {'decision':'already_cleaned' if prior['status']=='complete' else 'action_already_planned'}
        db.execute('INSERT INTO cleanup_plans VALUES(?,?,?,?,?,?,?,?)',(x['id'],claim['id'],claim['resource_uid'],claim['epoch'],x['action_key'],x['digest'],'planned',1))
        return {'decision':'cleanup_planned'}
    if op=='receipt':
        plan=one(db,'SELECT * FROM cleanup_plans WHERE id=?',(x['plan'],))
        claim=one(db,'SELECT * FROM finalizer_claims WHERE id=?',(plan['claim_id'],)) if plan else None
        if not plan or plan['status'] not in ('planned','retry') or not claim or claim['status']!='active' or x['epoch']!=plan['epoch'] or x['action_key']!=plan['action_key'] or x['digest']!=plan['digest'] or x['result'] not in ('success','failed'):
            return {'decision':'stale_cleanup_receipt'}
        db.execute('INSERT INTO cleanup_receipts VALUES(?,?,?,?,?,?,?)',(x['id'],plan['id'],x['epoch'],x['action_key'],x['digest'],x['result'],'accepted'))
        db.execute('UPDATE cleanup_plans SET status=? WHERE id=?',('complete' if x['result']=='success' else 'failed',plan['id']))
        return {'decision':'cleanup_confirmed' if x['result']=='success' else 'cleanup_failed'}
    if op=='retry':
        plan=one(db,'SELECT * FROM cleanup_plans WHERE id=?',(x['plan'],))
        claim=one(db,'SELECT * FROM finalizer_claims WHERE id=?',(plan['claim_id'],)) if plan else None
        if not plan or plan['status']!='failed' or not claim or claim['status']!='active':return {'decision':'retry_denied'}
        db.execute("UPDATE cleanup_plans SET status='retry',attempt=attempt+1 WHERE id=?",(x['plan'],))
        return {'decision':'retry_opened','attempt':plan['attempt']+1}
    if op=='compensate':
        old=one(db,'SELECT * FROM cleanup_plans WHERE id=?',(x['plan'],))
        current=one(db,"SELECT * FROM finalizer_claims WHERE resource_uid=? AND status='active'",(old['resource_uid'],)) if old else None
        if not old or old['status']!='stale' or not current or current['epoch']<=old['epoch'] or not x.get('review_receipt'):
            return {'decision':'compensation_denied'}
        db.execute('INSERT INTO compensation_cases VALUES(?,?,?,?,?)',(x['id'],old['id'],old['epoch'],current['epoch'],'reviewed'))
        return {'decision':'compensation_recorded'}
    if op=='release':
        claim=one(db,'SELECT * FROM finalizer_claims WHERE id=?',(x['claim'],))
        if not claim or claim['status']!='active' or x['epoch']!=claim['epoch']:
            return {'decision':'release_denied'}
        pending=one(db,"SELECT 1 FROM cleanup_plans WHERE claim_id=? AND status!='complete' LIMIT 1",(claim['id'],))
        complete=one(db,"SELECT 1 FROM cleanup_plans WHERE claim_id=? AND status='complete' LIMIT 1",(claim['id'],))
        if pending or not complete:return {'decision':'cleanup_incomplete'}
        db.execute("UPDATE finalizer_claims SET status='released' WHERE id=?",(claim['id'],))
        return {'decision':'finalizer_released'}
    return {'decision':'unknown_operation'}
