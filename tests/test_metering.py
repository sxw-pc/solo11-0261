import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from deletecourt.store import act,connect,replay


class WorkerMeterTest(unittest.TestCase):
    def test_actual_worker_usage_is_required_for_a_completed_case_invoice(self):
        fixtures=Path(__file__).resolve().parents[1]/'fixtures'
        files=[('graph','meter_graph'),('finalizer','meter_work'),('finalizer','meter_intervals'),('cascade','meter_close')]
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'billing.sqlite'
            with closing(connect(path)) as db:
                for subsystem,name in files:
                    cmds=json.loads((fixtures/f'{name}.json').read_text(encoding='utf-8'))
                    if name == 'meter_intervals':
                        delayed=cmds.pop(0)
                    results=[act(db,subsystem,cmd) for cmd in cmds]
                self.assertEqual(results[-1],{'decision':'cleanup_meter_incomplete'})
                self.assertEqual(act(db,'finalizer',delayed),{'decision':'cleanup_metered','ticks':6})
                self.assertEqual(act(db,'cascade',dict(cmds[-1],event_id='invoice-recheck')),{'decision':'cleanup_invoice_issued','ticks':12,'cents':60})
            self.assertTrue(replay(path)['verified'])
