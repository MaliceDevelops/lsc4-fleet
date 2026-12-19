"""Tests for rewordings/calleebody.py (the callee's src file and its matches row are faked)."""
import unittest

from lsc4fleet.matching import rewordings
from lsc4fleet.matching.rewordings import calleebody

CALLEE = """struct P { int a; };
extern "C" int sub_82100100(P* p, int k) {
    return p->a + k;
}
"""
CALLS = """struct P { int a; };
int Sub_82100100(P* p, int k);
int Sub_82100200(P* p, int k);
int Sub_82100000(P* p)
{
    int x = Sub_82100100(p, 3);
    return x + Sub_82100200(p, 1);
}
"""


class T(unittest.TestCase):
    def setUp(self):
        self.o = (calleebody.load, calleebody._rows)
        calleebody.load = lambda a: calleebody.Callee(a, CALLEE) if a == "82100100" else None
        calleebody._rows = lambda: {"82100100": {"flags": "/O2"}}

    def tearDown(self):
        calleebody.load, calleebody._rows = self.o

    def test_paste(self):
        es = rewordings.edits("calleebody", "// symbol: Sub_82100000, flags: /O2\n" + CALLS, "82100000", "Sub_82100000")
        self.assertEqual([l for l, _ in es], ["calleebody Sub_82100100"])
        t = es[0][1]
        self.assertIn("__declspec(noinline) int Sub_82100100(P_cb82100100* p, int k)", t.replace("P_cb82100100", "P_cb82100100"))
        self.assertIn("Sub_82100100((P_cb82100100*)(p), 3)", t)
        self.assertIn("int Sub_82100200(P* p, int k);", t)
        self.assertNotIn("extern \"C\"", t)


if __name__ == "__main__":
    unittest.main()
