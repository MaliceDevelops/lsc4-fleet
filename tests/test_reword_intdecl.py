"""Tests for rewordings/intdecl.py."""
import unittest

from lsc4fleet.matching import rewordings

SRC = """struct S { int a; unsigned int b; int bits : 3; short c; };
extern int g_x;
extern int g_unused;
int Sub_82100000(S* s, int n)
{
    return s->a + s->b + s->c + g_x + n;
}
"""


def get():
    return dict(rewordings.edits("intdecl", SRC, "82100000", "Sub_82100000"))


class T(unittest.TestCase):
    def test_labels(self):
        self.assertEqual(sorted(get()), ["intdecl field a", "intdecl field b", "intdecl field c", "intdecl global g_x", "intdecl param n"])

    def test_field(self):
        self.assertIn("struct S { unsigned int a;", get()["intdecl field a"])
        self.assertIn("int a; int b;", get()["intdecl field b"])
        self.assertIn("unsigned short c;", get()["intdecl field c"])

    def test_global_and_param(self):
        self.assertIn("extern unsigned int g_x;", get()["intdecl global g_x"])
        self.assertIn("(S* s, unsigned int n)", get()["intdecl param n"])

    def test_bitfield_untouched(self):
        self.assertTrue(all("int bits : 3" in t or "unsigned" not in t for t in get().values()))


if __name__ == "__main__":
    unittest.main()
