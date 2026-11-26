import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from deletecourt.store import act,connect,replay


class FootprintTest(unittest.TestCase):
    def test_released_finalizer_and_real_footprint_both_matter(self):
        fixtures = Path(__file__).resolve().parents[1] / 'fixtures'
        files = [('graph','footprint_graph'),('finalizer','footprint_start'),('finalizer','footprint_work'),('cascade','footprint_close')]
        with tempfile.TemporaryDirectory() as directory:
            for perform_worker in (False, True):
                path = Path(directory) / f'footprint-{perform_worker}.sqlite'
                with closing(connect(path)) as db:
                    for subsystem, file in files:
                        commands = json.loads((fixtures / f'{file}.json').read_text(encoding='utf-8'))
                        result = [act(db,subsystem,command) for command in commands if perform_worker or command['op'] != 'worker_detach']
                self.assertEqual(result[-1]['decision'], 'cascade_complete' if perform_worker else 'worker_footprint_attached')
                self.assertTrue(replay(path)['verified'])
