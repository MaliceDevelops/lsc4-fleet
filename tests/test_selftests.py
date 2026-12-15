"""Each module's built-in self-check (python -I X.py --selftest), one subtest each, so that one command runs every
test: python -m unittest discover -s tests. CHECKS are modules' checks moved out of them (tests/<module>_checks.py):
they swap the module's functions for stubs, so they too run in a process of their own. Phase 3
of docs/AUDIT_REFACTOR_PLAN.md moves the others out too."""
import os, subprocess, sys, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODULES = ['scripts/holders.py', 'scripts/sandbox.py']
CHECKS = ['tests/config_checks.py', 'tests/fleet_checks.py', 'tests/harness_checks.py', 'tests/report_checks.py',
          'tests/server_checks.py', 'tests/worker_view_checks.py']


class SelfTests(unittest.TestCase):
    def test_every_module_selftest_passes(self):
        for f, args in [(f, ['--selftest']) for f in MODULES] + [(f, []) for f in CHECKS]:
            with self.subTest(module=f):
                r = subprocess.run([sys.executable, '-I', os.path.join(ROOT, f)] + args, cwd=ROOT, capture_output=True,
                                   text=True, encoding='utf-8', errors='replace', timeout=900)
                self.assertEqual(r.returncode, 0, '%s failed:\n%s' % (' '.join([f] + args), (r.stdout + r.stderr)[-3000:]))


if __name__ == '__main__':
    unittest.main()
