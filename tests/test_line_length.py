"""No line of the fleet's own code (lsc4fleet/, fleet.py and scripts/, sandbox/ and the portal's TypeScript in
portal-src/) is over 160 characters. CONTRIBUTING.md's rule is 120 for the lines you write or change; this only keeps the older ones from
getting longer."""
import glob
import os
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAX = 160


def too_long(limit=MAX):
    files = (glob.glob(HERE + '/lsc4fleet/**/*.py', recursive=True) + glob.glob(HERE + '/sandbox/*.py')
             + glob.glob(HERE + '/*.py') + glob.glob(HERE + '/scripts/*.py')
             + [f for f in glob.glob(HERE + '/portal-src/**/*.ts', recursive=True)
                if 'node_modules' not in f.replace('\\', '/').split('/')])   # (TypeScript's own, which npm installs there)
    return files, ['%s:%d is %d characters' % (os.path.relpath(f, HERE), i, len(line)) for f in files
                   for i, line in enumerate(open(f, encoding='utf-8').read().split('\n'), 1) if len(line) > limit]


class LineLength(unittest.TestCase):
    def test_no_line_over_160(self):
        files, long = too_long()
        self.assertGreater(len(files), 40)   # it found the package, not an empty folder
        self.assertTrue(any(f.endswith('.ts') for f in files))   # and the portal's TypeScript
        self.assertEqual(long, [])


if __name__ == '__main__':
    unittest.main()
