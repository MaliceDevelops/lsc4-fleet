"""Service recovery continues after a prolonged outage."""
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from lsc4fleet.fleet import lifecycle


class EndLoop(BaseException):
    pass


class ServiceRecoveryTests(unittest.TestCase):
    def test_retries_continue_past_four_attempts(self):
        attempts, ticks = [], [1]

        def start():
            attempts.append(ticks[0])

        def sleep(seconds):
            ticks[0] += 1
            if ticks[0] > 51:
                raise EndLoop

        with patch.object(lifecycle, 'services', return_value={'portal': (8787, start)}), \
             patch.object(lifecycle, 'port_up', return_value=False), \
             patch.object(lifecycle.common, 'AGENTS', []), \
             patch.object(lifecycle.common, 'log'), \
             patch.object(lifecycle.time, 'sleep', side_effect=sleep):
            with self.assertRaises(EndLoop):
                lifecycle.keepup()
        self.assertEqual(attempts, [1, 14, 26, 38, 50])


if __name__ == '__main__':
    unittest.main()
