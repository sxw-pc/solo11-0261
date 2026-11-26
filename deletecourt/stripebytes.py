"""Store and read real one-byte XOR projections in the synthetic stripe."""
from .store import one, many

SCHEMA = """
CREATE TABLE IF NOT EXISTS fragment_bytes(
    fragment TEXT PRIMARY KEY,
    revision INTEGER NOT NULL,
    value INTEGER NOT NULL CHECK(value BETWEEN 0 AND 255),
    event TEXT NOT NULL UNIQUE
);
"""


def physical_fragment(db, fragment):
    return one(db, """
        SELECT f.* FROM stripe_fragments f JOIN resources r ON r.uid=f.resource
        WHERE f.id=? AND f.readable=1 AND r.status='active'
          AND NOT EXISTS(SELECT 1 FROM retired_fragments d WHERE d.fragment=f.id)
    """, (fragment,))


def write_byte(db, command):
    fragment = physical_fragment(db, command['fragment'])
    if not fragment or fragment['observed_revision'] != command['observed_revision']:
        return {'decision': 'fragment_byte_unavailable'}
    revision, value = command['revision'], command['value']
    if type(revision) is not int or revision < 1 or type(value) is not int or not 0 <= value <= 255:
        return {'decision': 'invalid_fragment_byte'}
    previous = one(db, 'SELECT revision FROM fragment_bytes WHERE fragment=?', (fragment['id'],))
    if previous and revision <= previous['revision']:
        return {'decision': 'stale_fragment_byte'}
    db.execute("""INSERT INTO fragment_bytes VALUES(?,?,?,?)
        ON CONFLICT(fragment) DO UPDATE SET revision=excluded.revision,
        value=excluded.value,event=excluded.event""",
        (fragment['id'], revision, value, command['event_id']))
    return {'decision': 'fragment_byte_written', 'revision': revision}


def read(db, command):
    ids = command['fragments']
    if not isinstance(ids, list) or not 1 <= len(ids) <= 3 or len(set(ids)) != len(ids):
        return {'decision': 'invalid_read_route'}
    mask = value = 0
    for fragment_id in ids:
        fragment = physical_fragment(db, fragment_id)
        byte = one(db, 'SELECT value FROM fragment_bytes WHERE fragment=?', (fragment_id,))
        if not fragment or not byte or fragment['stripe'] != command['stripe']:
            return {'decision': 'stripe_route_unavailable'}
        mask ^= fragment['coefficient']
        value ^= byte['value']
    if mask != command['coefficient'] or mask == 0:
        return {'decision': 'wrong_stripe_projection'}
    return {'decision': 'stripe_byte_read', 'value': value}
