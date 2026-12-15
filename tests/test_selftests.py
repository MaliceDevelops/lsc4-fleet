"""Each module's built-in self-check (python -I X.py --selftest), one subtest each, so that one command runs every
test: python -m unittest discover -s tests. Phase 3 of AUDIT_REFACTOR_PLAN.md moves these checks into test files."""
import os, subprocess, sys, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODULES = ['config.py', 'fleet.py', 'harness.py', 'holders.py', 'report.py', 'sandbox.py', 'portal/server.py', 'portal/workers.py']


class SelfTests(unittest.TestCase):
    def test_every_module_selftest_passes(self):
        for f in MODULES:
            with self.subTest(module=f):
                r = subprocess.run([sys.executable, '-I', os.path.join(ROOT, f), '--selftest'], cwd=ROOT, capture_output=True,
                                   text=True, encoding='utf-8', errors='replace', timeout=900)
                self.assertEqual(r.returncode, 0, '%s --selftest failed:\n%s' % (f, (r.stdout + r.stderr)[-3000:]))


if __name__ == '__main__':
    unittest.main()
