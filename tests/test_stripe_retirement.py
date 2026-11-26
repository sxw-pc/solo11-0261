import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from deletecourt.store import act, connect, replay


class StripeRetirementTest(unittest.TestCase):
    def test_current_readbacks_drive_physical_retirement(self):
        fixtures = Path(__file__).resolve().parents[1] / 'fixtures'
        files = [('graph', 'stripe_registration'), ('finalizer', 'stripe_observation'), ('cascade', 'stripe_retirement')]
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / 'stripe.sqlite'
            with closing(connect(database)) as db:
                for subsystem, file in files:
                    commands = json.loads((fixtures / f'{file}.json').read_text(encoding='utf-8'))
                    result = [act(db, subsystem, command) for command in commands]
                self.assertEqual([item['decision'] for item in result], ['fragment_retired', 'fragment_retired', 'retirement_held'])
                self.assertEqual(result[1]['remaining'], ['a', 'b'])
            self.assertTrue(replay(database)['verified'])
