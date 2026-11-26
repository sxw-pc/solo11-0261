from contextlib import closing
import json
from pathlib import Path
import tempfile
import unittest
from deletecourt.store import act, connect, replay


class ScratchTest(unittest.TestCase):
    def test_real_wipe_releases_claimed_physical_extent(self):
        fixtures=Path(__file__).resolve().parents[1]/'fixtures'
        def apply(db,module,name):
            source=json.loads((fixtures/(name+'.json')).read_text(encoding='utf-8'))
            return [act(db,module,x)['decision'] for x in source]
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'scratch.sqlite'
            with closing(connect(path)) as db:
                self.assertEqual(apply(db,'graph','scratch_initial')[-1],'scratch_extent_held')
                self.assertEqual(apply(db,'finalizer','scratch_wipe'),['scratch_wiped'])
                self.assertEqual(apply(db,'graph','scratch_retry'),['scratch_reserved'])
            self.assertTrue(replay(path)['verified'])
