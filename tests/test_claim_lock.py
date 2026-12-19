import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from lsc4fleet.core import common


class ClaimLockTests(unittest.TestCase):
    def test_orphan_recovery_waits_for_grace_and_never_reaps_a_live_owner(self):
        with tempfile.TemporaryDirectory() as root, patch.object(common, 'STATE_DIR', root):
            path = Path(root) / 'fleet-rn.lock'
            with subprocess.Popen([sys.executable, '-c', 'pass']) as owner:
                owner.wait(timeout=10)
                abandoned = f'{owner.pid} abandoned'

                for marker, age in ((abandoned, 0), (f'{os.getpid()} live', 30)):
                    with self.subTest(marker=marker):
                        path.write_text(marker, encoding='utf-8')
                        then = time.time() - age
                        os.utime(path, (then, then))
                        with patch.object(common.time, 'sleep', side_effect=TimeoutError):
                            with self.assertRaises(TimeoutError), common.flock('fleet-rn', 90, orphan_after=20):
                                self.fail('The lock should still be held')
                        self.assertEqual(path.read_text(encoding='utf-8'), marker)

                path.write_text(abandoned, encoding='utf-8')
                then = time.time() - 30
                os.utime(path, (then, then))
                with patch.object(common.time, 'sleep', side_effect=TimeoutError):
                    with common.flock('fleet-rn', 90, orphan_after=20):
                        self.assertEqual(path.read_text(encoding='utf-8').split()[0], str(os.getpid()))
                self.assertFalse(path.exists())
