"""Record readable fragments and retire physical fragments with a surviving floor."""
from .store import many, one

OBSERVATION_SCHEMA = """
CREATE TABLE IF NOT EXISTS stripe_fragments(
    id TEXT PRIMARY KEY, stripe TEXT NOT NULL, resource TEXT NOT NULL, position TEXT NOT NULL,
    failure_domain TEXT NOT NULL, coefficient INTEGER NOT NULL, observed_revision INTEGER NOT NULL,
    readable INTEGER NOT NULL CHECK(readable IN (0,1))
);
"""
RETIREMENT_SCHEMA = """
CREATE TABLE IF NOT EXISTS retired_fragments(
    fragment TEXT PRIMARY KEY, event_id TEXT NOT NULL
);
"""


def record(db, command):
    res = one(db, 'SELECT * FROM resources WHERE uid=?', (command['resource'],))
    if not res or res['status'] != 'active' or res['generation'] != command['generation']:
        return {'decision': 'fragment_source_unavailable'}
    coefficient, revision = command['coefficient'], command['revision']
    if type(coefficient) is not int or not 1 <= coefficient < 4 or type(revision) is not int or revision < 1 or type(command['readable']) is not bool:
        return {'decision': 'invalid_fragment_observation'}
    old = one(db, 'SELECT * FROM stripe_fragments WHERE id=?', (command['id'],))
    if old:
        identity = ('stripe', 'resource', 'position', 'failure_domain', 'coefficient')
        if any(old[key] != command[key] for key in identity):
            return {'decision': 'fragment_identity_conflict'}
        if revision <= old['observed_revision'] or one(db, 'SELECT 1 FROM retired_fragments WHERE fragment=?', (command['id'],)):
            return {'decision': 'stale_fragment_observation'}
        db.execute('UPDATE stripe_fragments SET observed_revision=?,readable=? WHERE id=?', (revision, command['readable'], command['id']))
    else:
        db.execute('INSERT INTO stripe_fragments VALUES(?,?,?,?,?,?,?,?)', (command['id'], command['stripe'], res['uid'], command['position'], command['failure_domain'], coefficient, revision, command['readable']))
    return {'decision': 'fragment_observed', 'revision': revision}


def retire(db, command):
    target = one(db, 'SELECT * FROM stripe_fragments WHERE id=?', (command['fragment'],))
    if not target or one(db, 'SELECT 1 FROM retired_fragments WHERE fragment=?', (command['fragment'],)):
        return {'decision': 'fragment_unavailable'}
    remaining = many(db, """SELECT f.id FROM stripe_fragments f JOIN resources r ON r.uid=f.resource
        WHERE f.stripe=? AND f.id<>? AND f.readable=1 AND r.status='active'
          AND NOT EXISTS(SELECT 1 FROM retired_fragments d WHERE d.fragment=f.id)
        ORDER BY f.id""", (target['stripe'], target['id']))
    if len(remaining) < 2:
        return {'decision': 'retirement_held', 'remaining': [row['id'] for row in remaining]}
    db.execute('INSERT INTO retired_fragments VALUES(?,?)', (target['id'], command['event_id']))
    return {'decision': 'fragment_retired', 'remaining': [row['id'] for row in remaining]}
