"""Record billable periods of completed synthetic cleanup operations."""
from .store import many, one

FINALIZER_SCHEMA = """
CREATE TABLE IF NOT EXISTS cleanup_meter (
    plan TEXT PRIMARY KEY, action_event TEXT NOT NULL UNIQUE, vendor TEXT NOT NULL,
    worker TEXT NOT NULL, start_tick INTEGER NOT NULL, end_tick INTEGER NOT NULL
);
"""
CASCADE_SCHEMA = """
CREATE TABLE IF NOT EXISTS cleanup_invoices (
    id TEXT PRIMARY KEY, cascade_id TEXT NOT NULL UNIQUE, tariff INTEGER NOT NULL,
    ticks INTEGER NOT NULL, cents INTEGER NOT NULL
);
"""


def measure(db,x):
    plan = one(db, "SELECT * FROM cleanup_plans WHERE id=? AND status='complete'", (x['plan'],))
    receipt = one(db,"SELECT * FROM cleanup_receipts WHERE id=? AND plan_id=? AND result='success' AND status='accepted'",(x['receipt'],x['plan']))
    if not plan or not receipt or receipt['digest'] != plan['digest']:
        return {'decision':'meter_action_unconfirmed'}
    start,end=x['start'],x['end']
    if type(start) is not int or type(end) is not int or not 0 <= start < end or not x['vendor'] or not x['worker']:
        return {'decision':'invalid_meter_interval'}
    previous = one(db,'SELECT * FROM cleanup_meter WHERE plan=?',(plan['id'],))
    if previous:
        fields=(previous['action_event'],previous['vendor'],previous['worker'],previous['start_tick'],previous['end_tick'])
        result='meter_reused' if fields==(x['receipt'],x['vendor'],x['worker'],start,end) else 'meter_identity_conflict'
        return {'decision':result}
    db.execute('INSERT INTO cleanup_meter VALUES(?,?,?,?,?,?)',(plan['id'],x['receipt'],x['vendor'],x['worker'],start,end))
    return {'decision':'cleanup_metered','ticks':end-start}


def invoice(db,x):
    case=one(db,"SELECT * FROM cascade_cases WHERE id=? AND status='complete'",(x['case'],))
    if not case:
        return {'decision':'cascade_bill_not_ready'}
    old=one(db,'SELECT * FROM cleanup_invoices WHERE cascade_id=?',(case['id'],))
    if old:
        return {'decision':'cleanup_invoice_reused','ticks':old['ticks'],'cents':old['cents']}
    rate=x['cents_per_tick']
    if type(rate) is not int or rate < 1:
        return {'decision':'invalid_tariff'}
    plans=many(db,"""SELECT p.id,m.start_tick,m.end_tick FROM cleanup_plans p
      JOIN deletion_receipts d ON d.resource_uid=p.resource_uid AND d.case_id=?
      LEFT JOIN cleanup_meter m ON m.plan=p.id WHERE p.status='complete' ORDER BY p.id""",(case['id'],))
    if any(p['start_tick'] is None for p in plans):
        return {'decision':'cleanup_meter_incomplete'}
    ticks=sum(p['end_tick']-p['start_tick'] for p in plans)
    db.execute('INSERT INTO cleanup_invoices VALUES(?,?,?,?,?)',(x['id'],case['id'],rate,ticks,ticks*rate))
    return {'decision':'cleanup_invoice_issued','ticks':ticks,'cents':ticks*rate}
