"""Tests for rewordings/thisparam.py (no compiler needed)."""
import unittest

from lsc4fleet.matching.rewordings import thisparam as t

SRC = """#include <ppcintrinsics.h>
extern int Sub_82300000(void* p, int a); // Sub_82100000(x)
void Sub_82100000(void* self, int a)
{
    if (((Obj*)self)->self == a) // self stays here
        Sub_82300000(self, a);
}
"""


def forms(text, addr="82100000"):
    return {l.split()[1]: n for l, n in t.edits(text, addr, "Sub_" + addr)}


class TestThisParam(unittest.TestCase):
    def test_both_forms(self):
        f = forms(SRC)
        self.assertEqual(sorted(f), ["cast", "local"])
        self.assertIn("struct Self_82100000 { void Sub_82100000(int a); };\nvoid Self_82100000::Sub_82100000(int a)\n{", f["cast"])
        self.assertIn("if (((Obj*)((void*)this))->self == a) // self stays here", f["cast"])
        self.assertIn("Sub_82300000(((void*)this), a);", f["cast"])
        self.assertIn("{\n    void* self = (void*)this;\n    if (((Obj*)self)->self == a)", f["local"])

    def test_rest_of_the_file_is_kept(self):
        for n in forms(SRC).values():
            self.assertTrue(n.startswith(SRC[:SRC.index("void Sub_82100000")]))

    def test_assigned_parameter_keeps_a_local(self):
        self.assertEqual(sorted(forms("void Sub_82100000(char* p)\n{\n    p += 4;\n    *p = 0;\n}\n")), ["local"])
        self.assertEqual(sorted(forms("void Sub_82100000(char* p)\n{\n    p[1] = 0;\n}\n")), ["cast", "local"])

    def test_only_parameter(self):
        self.assertIn("int Self_82100000::Sub_82100000()", forms("int Sub_82100000(const Foo* f) { return f->a; }\n")["cast"])

    def test_skipped(self):
        for src in ("void Sub_82100000(int a) { }\n", "void Sub_82100000() { }\n", "void Sub_82100000(void* p, ...) { }\n",
                    "void Foo::Sub_82100000(void* p) { }\n", "void Sub_82100000(void* p);\n"):
            self.assertEqual(forms(src), {}, src)

    def test_after_a_define(self):
        n = forms("#define A(x) \\\n    x\nvoid Sub_82100000(void* p) { A(p); }\n")["local"]
        self.assertTrue(n.startswith("#define A(x) \\\n    x\nstruct Self_82100000"))


if __name__ == "__main__":
    unittest.main()
