"""Offline tests of the Rust retrieval profiles, including sparse-clone failures."""
import subprocess, sys, threading, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lsc4fleet.matching import harness, rust_context as rust

ADDR = '82A19E30'
FILE = 'rust/crates/demo/src/foo.rs'
SOURCE = '''/// Port of "store" at (0x82A19E30)
#[inline]
pub fn store(n: u32) {
    let close = "}";
    if n > 0 { set(n); } // }
}
fn unrelated() {}
'''


class RustContext(unittest.TestCase):
    def setUp(self):
        self.rev = 'a'*40
        self.status = 'checked'
        self.blocked = ''
        self.files = {FILE: SOURCE}
        self.addCleanup(rust.source.cache_clear)
        self.addCleanup(rust.index.cache_clear)
        self.git = self.enterContext(patch.object(rust, 'git', side_effect=self.read))

    def read(self, repo, *args):
        if args[0] == 'rev-parse':
            return self.rev
        self.assertEqual(args[:2], ('cat-file', 'blob'))
        rev, path = args[2].split(':')
        self.assertEqual(rev, self.rev)
        if path == rust.INDEX + 'functions.csv':
            refs = '; '.join('main:' + f for f in self.files)
            return f'address,status,cited_in\n{ADDR},{self.status},{refs} (+3 more)\n'
        if path == rust.INDEX + 'not_ported.csv':
            return 'address,verdict\n' + self.blocked
        return self.files[path]

    def test_lookup_is_scoped_to_commit(self):
        text = rust.note(ADDR)
        self.assertIn('index status checked', text)
        self.assertIn('foo.rs:1', text)
        self.assertIn('if n > 0', text)
        self.assertNotIn('unrelated', text)
        self.assertEqual(rust.note(ADDR), text)
        self.assertEqual(self.git.call_count, 5)  # both lookups resolve main, only one reads blobs
        self.rev = 'b'*40
        self.files[FILE] = SOURCE.replace('store(n', 'new_name(n')
        self.assertIn('new_name', rust.note(ADDR))

    def test_requires_function_body_and_direct_citation(self):
        for src in ['/// 0x82A19E300', '/// This calls 0x82A19E30', '/// 0x82A19E30\n#[test]',
                    '#[cfg(test)]\n/// 0x82A19E30']:
            self.assertFalse(list(rust.functions(src + '\nfn caller() {}', ADDR)))
        test_module = '#[cfg(test)]\nmod fixtures {\n    /// 0x82A19E30\n    fn helper() {}\n}\n'
        self.assertFalse(list(rust.functions(test_module, ADDR)))
        self.assertTrue(list(rust.functions(test_module + SOURCE, ADDR)))
        self.assertFalse(list(rust.functions('/// 0x82A19E30\nfn f();\nfn other() {}', ADDR)))
        self.assertFalse(list(rust.functions('/// 0x82A19E30\npub const A: u32 = 1;', ADDR)))
        self.assertTrue(list(rust.functions('/// Ports: 0x82112233, 0x82A1_9E30\nfn multi() {}', ADDR)))

    def test_prefer_direct_over_shared(self):
        self.files = {FILE: '/// Ports: 0x82112233, 0x82A19E30\nfn multi() {}', FILE.replace('foo', 'bar'): SOURCE}
        result = rust.note(ADDR)
        self.assertIn('fn store', result)
        self.assertNotIn('fn multi', result)

    def test_exclusions(self):
        self.status = 'noted'
        self.assertEqual(rust.note(ADDR), '')
        self.rev = 'b'*40
        self.status = 'checked'
        self.blocked = ADDR + ',stand-in\n'
        self.assertEqual(rust.note(ADDR), '')
        self.assertFalse(list(rust.paths('main:rust/crates/a/tests/test.rs; main:rust/crates/a/src/../x.rs; '
                                         'main:rust/crates/a/src/tests.rs; main:tools/x.rs')))

    def test_bound_and_scrub(self):
        self.files[FILE] = SOURCE.replace('set(n)', 'sk-' + 'x'*30 + ' ' + 'a'*9000)
        result = rust.note(ADDR)
        self.assertIn('[hidden]', result)
        self.assertIn('(cut)', result)
        self.assertLessEqual(len(result.split('~~~')[1].removeprefix('rust\n').strip()), rust.MAX_CHARS)

    def test_long_function_is_bounded_including_docs_and_cut_marker(self):
        self.files[FILE] = SOURCE.replace('set(n)', 'set(n);\n' * 300)
        excerpt = rust.note(ADDR.lower()).split('~~~rust\n')[1].split('\n~~~')[0]
        self.assertEqual(len(excerpt.splitlines()), rust.MAX_LINES)
        self.assertTrue(excerpt.endswith('(cut)'))

    def test_git_failure_leaves_base_profile_unchanged(self):
        row = ('-', ADDR, 40, '')
        with patch.object(harness, 'packet', return_value='listing') as packet:
            for base in ('standard', 'frontier'):
                self.assertEqual(harness.profile_packet('', row, {}, None, base), ('listing', '', 0))
                self.assertEqual(packet.call_args.args[-1], base == 'frontier')
            self.git.assert_not_called()
            errors = [FileNotFoundError(), subprocess.TimeoutExpired('git', 1), subprocess.CalledProcessError(1, 'git')]
            for error in errors:
                self.git.side_effect = error
                for base in ('standard', 'frontier'):
                    self.assertEqual(harness.profile_packet('', row, {}, None, base + '-rust'), ('listing', '', 0))
                    self.assertEqual(packet.call_args.args[-1], base == 'frontier')

    def test_timeout(self):
        release = threading.Event()
        try:
            with patch.object(rust, 'lookup', side_effect=lambda addr: release.wait(1)), \
                 patch.object(rust, 'WAIT', .01):
                self.assertEqual(rust.note(ADDR), '')
        finally:
            release.set()


if __name__ == '__main__':
    unittest.main()
