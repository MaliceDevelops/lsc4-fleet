"""Claude Code on macOS is inside claude.app: the fleet's copy must be of the whole bundle, or macOS kills it at start."""
import os, sys, tempfile, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from lsc4fleet.core import pinning

PROGRAM = 'claude.app/Contents/MacOS/claude'
REST = ['claude.app/Contents/Info.plist', 'claude.app/Contents/_CodeSignature/CodeResources']


class Bundle(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name.replace('\\', '/')
        for f in [PROGRAM, *REST]:
            os.makedirs(os.path.dirname(self.tmp + '/src/' + f), exist_ok=True)
            open(self.tmp + '/src/' + f, 'w').close()
        os.makedirs(self.tmp + '/run')
        for target, name, value in ((pinning.sys, 'platform', 'darwin'), (pinning.os.path, 'realpath', lambda p: p),
                                    (pinning, 'RUN', self.tmp + '/run'), (pinning, 'find', lambda n: self.tmp + '/src/' + PROGRAM)):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_the_whole_bundle_is_copied_program_first(self):
        self.assertEqual(pinning.source('claude'), (self.tmp + '/src', [PROGRAM, *REST]))
        d, _ = pinning.copy_in('claude')
        self.assertTrue(all(os.path.isfile(d + '/' + f) for f in [PROGRAM, *REST]))
        self.assertEqual(pinning.root(d + '/' + PROGRAM), d)   # hashes and clean-up cover the copy, not just MacOS/

    def test_only_its_programs_need_a_signature(self):
        with mock.patch.object(pinning, 'signers', return_value={}) as signers, mock.patch.object(pinning.os, 'name', 'posix'):
            pinning.unsigned('claude', 'base', [PROGRAM, *REST])
        self.assertEqual(signers.call_args[0][0], ['base/' + PROGRAM])

    def test_a_program_outside_a_bundle_is_its_own_folder(self):
        self.assertEqual(pinning.bundle('/usr/local/bin/codex'), '')
        self.assertEqual(pinning.root('/run/codex-1/codex'), '/run/codex-1')


if __name__ == '__main__':
    unittest.main()
