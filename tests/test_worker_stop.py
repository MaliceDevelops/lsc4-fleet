"""Workers enforce stop_at even while their supervisor is occupied with GitHub."""
import os
import sys
import threading
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from lsc4fleet.core import common
from lsc4fleet.fleet import fleet


class EndWorker(BaseException):
    pass


class WorkerStopTests(unittest.TestCase):
    def test_deadline_checked_before_dequeue(self):
        # (an error: settings.json can't be read just now, which must not end the worker)
        for stopped, answer in ((True, [True]), (False, [False]), (True, ValueError), (True, PermissionError)):
            with self.subTest(stopped=stopped, answer=answer):
                batch = dict(queue=['82000010'], running={}, rows=[['-', '82000010', 4, '']], issue='1')
                agent = types.SimpleNamespace(name='test', batches=[batch], busy={'test': 0}, matched={})
                lock = threading.Condition()
                with patch.object(common, 'LOCK', lock), \
                     patch.object(common, 'regular_paused', return_value=False), \
                     patch.dict(fleet.harness.BACKENDS, {'test': {}}), \
                     patch.object(fleet.holds, 'on_hold', return_value=[]), \
                     patch.object(fleet.holds, 'current_guide', return_value='guide'), \
                     patch.object(fleet.cli_limits, 'paused', return_value=''), \
                     patch.object(fleet.lifecycle, 'proxy_up', return_value=True), \
                     patch.object(fleet.claiming, 'past_stop', side_effect=answer), \
                     patch.object(fleet, 'ramp_slots', return_value=1), \
                     patch.object(common, 'slots', return_value=1), \
                     patch.object(lock, 'wait', side_effect=EndWorker) as wait, \
                     patch.object(fleet.routing, 'visit', side_effect=EndWorker) as visit:
                    with self.assertRaises(EndWorker):
                        fleet.worker(agent, 'test')
                self.assertEqual(wait.called, stopped)
                self.assertEqual(visit.called, not stopped)
                self.assertEqual(batch['queue'], ['82000010'] if stopped else [])
                self.assertEqual(agent.busy['test'], 0 if stopped else 1)


if __name__ == '__main__':
    unittest.main()
