from contextlib import closing
import json
from pathlib import Path
import tempfile
import unittest

from deletecourt.store import act, connect, replay


class StripePayloadTest(unittest.TestCase):
    def test_writing_one_projection_changes_real_reads_on_that_route(self):
        fixtures = Path(__file__).resolve().parents[1] / 'fixtures'

        def apply(db, component, name):
            commands = json.loads((fixtures / f'{name}.json').read_text(encoding='utf-8'))
            return [act(db, component, command) for command in commands]

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'payloads.sqlite'
            with closing(connect(path)) as db:
                apply(db,'graph','stripe_registration')
                apply(db,'finalizer','stripe_observation')
                apply(db,'finalizer','stripe_bytes_initial')
                before = apply(db,'cascade','stripe_bytes_before_reads')
                self.assertEqual(before, [{'decision':'stripe_byte_read','value':3}]*2)
                self.assertEqual(apply(db,'finalizer','stripe_bytes_update'),
                                 [{'decision':'fragment_byte_written','revision':2}])
                after = apply(db,'cascade','stripe_bytes_after_reads')
                self.assertEqual(after, [{'decision':'stripe_byte_read','value':3},
                                         {'decision':'stripe_byte_read','value':4}])
            self.assertTrue(replay(path)['verified'])
