from contextlib import closing
import json
from pathlib import Path
import tempfile
import unittest

from deletecourt.store import act, connect, replay


class OwnerWatchTest(unittest.TestCase):
    def test_owner_edge_revisions_change_real_watch_delivery(self):
        fixtures = Path(__file__).resolve().parents[1] / 'fixtures'
        def step(db, module, name):
            commands = json.loads((fixtures/(name+'.json')).read_text(encoding='utf-8'))
            return [act(db,module,cmd) for cmd in commands]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'watch.sqlite'
            with closing(connect(path)) as db:
                step(db,'graph','watch_graph_initial')
                self.assertEqual(step(db,'watch','watch_before')[-1], {'decision':'watch_delivered','owner':'P'})
                step(db,'graph','watch_graph_retire')
                self.assertEqual(step(db,'watch','watch_middle')[-1], {'decision':'watch_delivery_held'})
                step(db,'graph','watch_graph_replace')
                self.assertEqual(step(db,'watch','watch_after')[-1], {'decision':'watch_delivered','owner':'Q'})
            self.assertTrue(replay(path)['verified'])
