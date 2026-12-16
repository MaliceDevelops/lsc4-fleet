"""rust_context: the Rust item whose doc block cites a row (the index and git stubbed here)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # the repo root
from lsc4fleet.matching import rust_context

RS = """use x;
/// Port of "set the thread's last error" at `(0x82A19E30)`: store `err`.
#[inline]
pub fn set_last_error(err: u32) {
    if err != 0 { store(err); }
}

/// What [`set_last_error`] asks of the game: the store 0x82A1_9E30.
pub const STORE: u32 = 0x82A1_9E30;

/// Not this row: 0x82A19E300.
fn caller() { set_last_error(0x82A19E30); }
"""
FILES = {'rust/crates/a/src/h.rs': RS, 'rust/crates/a/tests/t.rs': '/// 0x82A19E30\nfn stray() {}\n'}
CITED = lambda: {'82A19E30': list(FILES) + ['tools/x.py']}


class Port(unittest.TestCase):
    def test_doc_cited_items_only(self):
        got = rust_context.port('82a19e30', CITED, FILES.get)
        self.assertTrue(got.startswith('// rust/crates/a/src/h.rs:2\n/// Port of'))
        self.assertIn('#[inline]\npub fn set_last_error(err: u32) {\n    if err != 0 { store(err); }\n}', got)
        self.assertIn('pub const STORE: u32 = 0x82A1_9E30;', got)
        self.assertNotIn('fn caller', got)   # a call isn't a port, nor a longer number
        self.assertNotIn('stray', got)       # nor a test's doc

    def test_none(self):
        self.assertEqual(rust_context.port('82000000', CITED, FILES.get), '')

    def test_capped(self):
        long = '/// 0x82000000\nfn f() {\n' + 'x;\n' * 400 + '}\n'
        got = rust_context.port('82000000', lambda: {'82000000': ['rust/crates/a/src/l.rs']}, lambda f: long)
        self.assertEqual(len(got.split('\n')), rust_context.MAX_LINES + 1)
        self.assertTrue(got.endswith('// ... (cut)'))


if __name__ == '__main__':
    unittest.main()
