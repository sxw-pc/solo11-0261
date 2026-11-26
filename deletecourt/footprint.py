"""Local cleanup worker, with observable resource footprints."""
from .store import many, one

WORKER_SCHEMA = """
CREATE TABLE IF NOT EXISTS cleanup_slots(
  slot TEXT PRIMARY KEY, occupant TEXT, occupant_generation INT, revision INT NOT NULL
);
CREATE TABLE IF NOT EXISTS cleanup_effects(
  event TEXT PRIMARY KEY, plan TEXT NOT NULL, slot TEXT NOT NULL,
  resource TEXT NOT NULL, resource_generation INT NOT NULL, slot_revision INT NOT NULL
);
"""


def write_slot(db, command):
    slot = one(db,'SELECT * FROM cleanup_slots WHERE slot=?',(command['slot'],))
    if (slot['revision'] if slot else 0) != command['expected_revision']:
        return {'decision': 'slot_revision_changed'}
    if slot and slot['occupant']:
        return {'decision': 'slot_not_free'}
    resource = one(db, "SELECT * FROM resources WHERE uid=? AND status='active'", (command['resource'],))
    if not resource or resource['generation'] != command['generation']:
        return {'decision': 'footprint_source_unavailable'}
    revision = command['expected_revision'] + 1
    db.execute("""INSERT INTO cleanup_slots VALUES(?,?,?,?) ON CONFLICT(slot) DO UPDATE
      SET occupant=excluded.occupant,occupant_generation=excluded.occupant_generation,revision=excluded.revision""",
      (command['slot'],resource['uid'],resource['generation'],revision))
    return {'decision': 'slot_attached', 'revision': revision}


def detach_slot(db, command):
    plan = one(db, """SELECT p.*,c.status AS lease_status,r.generation FROM cleanup_plans p
       JOIN finalizer_claims c ON c.id=p.claim_id JOIN resources r ON r.uid=p.resource_uid WHERE p.id=?""", (command['plan'],))
    slot = one(db, 'SELECT * FROM cleanup_slots WHERE slot=?', (command['slot'],))
    if not plan or plan['status'] not in ('planned','retry') or plan['lease_status'] != 'active' or plan['epoch'] != command['epoch'] or plan['action_key'] != f"detach:{command['slot']}" or plan['digest'] != command['digest']:
        return {'decision': 'worker_plan_unavailable'}
    if not slot or slot['occupant'] != plan['resource_uid'] or slot['occupant_generation'] != plan['generation'] or slot['revision'] != command['expected_revision']:
        return {'decision': 'worker_slot_changed'}
    revision = slot['revision'] + 1
    db.execute('UPDATE cleanup_slots SET occupant=NULL,occupant_generation=NULL,revision=? WHERE slot=?', (revision,slot['slot']))
    db.execute('INSERT INTO cleanup_effects VALUES(?,?,?,?,?,?)', (command['event_id'],plan['id'],slot['slot'],plan['resource_uid'],plan['generation'],revision))
    return {'decision': 'slot_detached', 'revision': revision}


def blockers(db, resource, generation):
    return [row['slot'] for row in many(db, 'SELECT slot FROM cleanup_slots WHERE occupant=? AND occupant_generation=? ORDER BY slot', (resource,generation))]
