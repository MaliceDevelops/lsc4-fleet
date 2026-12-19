"""Tests for rewordings/inlinehelper.py (pure text, no compiler)."""
import unittest

from lsc4fleet.matching import rewordings

HEAD = ("struct Obj { int a; Obj* link; };\nstruct Conv { virtual unsigned char vf(unsigned char t, float* o); };\n"
        "extern unsigned char g_tab[];\nint Other(int x, Obj* o);\n")


def run(body, kind="inlinehelper", params="Obj* self, Conv* conv, int k"):
    text = HEAD + "int Sub_82100000(%s)\n{\n%s}\n" % (params, body)
    return dict(rewordings.edits(kind, text, "82100000", "Sub_82100000"))


class InlineHelper(unittest.TestCase):
    def test_call_gets_a_helper_typed_from_the_declaration(self):
        got = run("    return Other(k + 1, self);\n")
        t = [v for l, v in got.items() if l.startswith("inlinehelper call Other@")][0]
        self.assertIn("static __forceinline int IhCall_Other_2(int p0, Obj* p1) {\nreturn Other(p0, p1);", t)
        self.assertIn("return IhCall_Other_2(k + 1, self);", t)

    def test_virtual_call_takes_the_object(self):
        got = run("    float f;\n    return conv->vf(1, &f);\n")
        t = [v for l, v in got.items() if l.startswith("inlinehelper call vf@")][0]
        self.assertIn("(Conv * o, unsigned char p0, float* p1)", t)
        self.assertIn("IhCall_vf_2(conv, 1, &f)", t)

    def test_store_helper_over_the_index_parts(self):
        got = run("    g_tab[k * 12 + self->a] |= 2;\n    g_tab[k * 12 + 1] |= 2;\n    return 0;\n")
        t = [v for l, v in got.items() if l.startswith("inlinehelper set g_tab@")][0]
        self.assertIn("g_tab[i0 + i1] |= 2;", t)
        self.assertIn("IhSet0(k * 12, self->a);", t)

    def test_getter_needs_a_typed_local_and_skips_writes(self):
        got = run("    self->a = 1;\n    return self->link->a + self->link->a + k;\n")
        self.assertTrue([l for l in got if l.startswith("inlinehelper get link all")])
        self.assertFalse([l for l in got if l.startswith("inlinehelper get a")])

    def test_unknown_names_are_skipped(self):
        got = run("    k = mystery + 1;\n    return k;\n")
        self.assertFalse([l for l in got if l.startswith("inlinehelper stmt")])

    def test_assigned_local_goes_by_reference(self):
        got = run("    k = self->a + k * 3;\n    return k;\n")
        t = [v for l, v in got.items() if l.startswith("inlinehelper stmt")][0]
        self.assertIn("int & k", t)


    def test_block_if_by_reference_and_skips_returns(self):
        body = "    int s = 0;\n    if (k > 2) {\n        s = s + k * 2;\n        s = s + 7;\n    }\n    return s;\n"
        self.assertFalse([l for l in run(body) if "block" in l])          # not in inlinehelper (it stays cheap)
        got = run(body, "inlineblock")
        t = [v for l, v in got.items() if l.startswith("inlineblock block@")]
        self.assertTrue(any("IhBlock" in v and "& s" in v for v in t))
        got = run("    int s = 0;\n    if (k > 2) {\n        s = s + k * 2;\n        return s + 7;\n    }\n    return s;\n", "inlineblock")
        self.assertFalse([l for l in got if l.startswith("inlineblock block@")])

    def test_store_index_parts_are_promoted_to_int(self):
        got = run("    unsigned short v = 3;\n    g_tab[k * 12 + v] |= 2;\n    g_tab[k * 5 + v] |= 2;\n    return 0;\n")
        t = [x for l, x in got.items() if l.startswith("inlinehelper set g_tab")][0]
        self.assertIn("IhSet0(int i0, int i1)", t)

    def test_block_with_one_escaping_declaration_returns_it(self):
        body = ("    int s;\n    if (k > 2) {\n        s = k * 2 + 1;\n    } else {\n        s = k * 3 + 7;\n    }\n"
                "    return s;\n")
        t = [v for l, v in run(body, "inlineblock").items() if l.startswith("inlineblock block2@")]
        self.assertTrue(any("int IhBlock" in v and "return s;" in v and "int s = IhBlock" in v for v in t))

    def test_dead_written_name_goes_by_value_and_live_one_by_reference(self):
        body = ("    int s = 0;\n    int t = 0;\n    if (k > 2) {\n        s = s + k * 2;\n        t = t + s * 3 + 1;\n    }\n"
                "    return t;\n")
        t = [v for l, v in run(body, "inlineblock").items() if l.startswith("inlineblock block@")]
        self.assertTrue(any("int s, int & t" in v or "int & t, int s" in v for v in t))

    def test_reference_local_is_a_reference_parameter(self):
        body = ("    Obj* store = 0;\n    Obj*& r = store;\n    if (k > 2) {\n        r = r->link;\n        k = k + 1 + k * 3;\n    }\n"
                "    return k;\n")
        t = [v for l, v in run(body, "inlineblock").items() if l.startswith("inlineblock block@")]
        self.assertTrue(any("Obj* & r" in v for v in t))

    def test_member_block_goes_into_the_struct(self):
        text = ("struct S { int a; int b[4];\nint F(int i);\n};\nint S::F(int i) {\nint v = b[i];\nint r;\n"
                "if (v != 255) { r = a * v + 3; } else { r = 0; }\nreturn r + 1;\n}\n")
        got = dict(rewordings.edits("inlineblock", text, "82100000", "F"))
        t = [v for l, v in got.items() if "block" in l]
        self.assertTrue(any("__forceinline int IhBlock" in v and v.index("__forceinline") < v.index("};") for v in t))


if __name__ == "__main__":
    unittest.main()
