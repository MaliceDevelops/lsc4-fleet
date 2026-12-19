"""Tests for rewordings/wrapval.py: an integer argument passed as a one-field class by value."""
import unittest

from lsc4fleet.matching import rewordings

HEAD = """struct Obj { int a; int b; Obj* next; };
void Sink(Obj* o, int v, unsigned char k, float f);
void Pair(void* obj, signed char index, int a3, int a4);
"""


def fn(*lines, head="void Sub_82000000(Obj* self, int n)", pre=HEAD):
    return pre + head + "\n{\n" + "\n".join("    " + l for l in lines) + "\n}\n"


def es(src):
    return dict(rewordings.edits("wrapval", src, "82000000"))


def find(d, part):
    return [t for l, t in d.items() if part in l]


class TestWrapval(unittest.TestCase):
    def test_ctor_single(self):
        d = es(fn("Sink(self, n, 3, 1.0f);"))
        t = find(d, "wrapval Sink#1 ctor")[0]
        self.assertIn("struct WrapVal0 { int v; WrapVal0(int x) : v(x) {} };\nvoid Sink(Obj* o, WrapVal0 v, unsigned char k, float f);", t)
        self.assertIn("Sink(self, WrapVal0(n), 3, 1.0f);", t)
        t = find(d, "wrapval Sink#2 ctor")[0]
        self.assertIn("{ unsigned char v;", t)
        self.assertIn("Sink(self, n, WrapVal0(3), 1.0f);", t)

    def test_float_and_pointer_params_not_wrapped(self):
        d = es(fn("Sink(self, n, 3, 1.0f);"))
        self.assertEqual([l for l in d if ("#0" in l or "#3" in l) and "ptr" not in l], [])

    def test_all_ctor_one_struct_per_type(self):
        d = es(fn("Sink(self, n, 3, 1.0f);"))
        t = find(d, "wrapval Sink all ctor")[0]
        self.assertIn("void Sink(Obj* o, WrapVal0 v, WrapVal1 k, float f);", t)
        self.assertIn("Sink(self, WrapVal0(n), WrapVal1(3), 1.0f);", t)

    def test_fill_form(self):
        d = es(fn("Sink(self, n, 3, 1.0f);"))
        t = find(d, "wrapval Sink#1 fill")[0]
        self.assertIn("struct WrapVal0 { int v; };", t)
        self.assertIn("    WrapVal0 wv0;\n    wv0.v = n;\n    Sink(self, wv0, 3, 1.0f);", t)

    def test_pair_forms(self):
        d = es(fn("Pair(self, 2, n, 1);"))
        t = find(d, "wrapval Pair#2 pair fill")[0]
        self.assertIn("struct WrapVal0 { unsigned __int64 a; unsigned __int64 b; };", t)
        self.assertIn("void Pair(void* obj, signed char index, WrapVal0 a3);", t)
        self.assertIn("    WrapVal0 wv0;\n    wv0.a = n;\n    wv0.b = 1;\n    Pair(self, 2, wv0);", t)
        t = find(d, "wrapval Pair#2 pair ctor")[0]
        self.assertIn("Pair(self, 2, WrapVal0(n, 1));", t)

    def test_constructor_via_new(self):
        pre = "struct Cmd { char d[8]; Cmd(int a, int b, float c); };\nvoid Take(Cmd*);\n"
        d = es(fn("Take(new Cmd(n, 0, 2.0f));", pre=pre))
        t = find(d, "wrapval Cmd#1 ctor")[0]
        self.assertLess(t.index("struct WrapVal0"), t.index("struct Cmd"))
        self.assertIn("Cmd(int a, WrapVal0 b, float c);", t)
        self.assertIn("new Cmd(n, WrapVal0(0), 2.0f)", t)

    def test_helper_calls_changed_too(self):
        pre = HEAD + "inline void Help(Obj* o) { Sink(o, 1, 2, 0.0f); }\n"
        d = es(fn("Help(self);", "Sink(self, n, 3, 1.0f);", pre=pre))
        t = find(d, "wrapval Sink#1 ctor")[0]
        self.assertIn("Sink(o, WrapVal0(1), 2, 0.0f);", t)
        self.assertIn("Sink(self, WrapVal0(n), 3, 1.0f);", t)

    def test_skip_address_taken(self):
        d = es(fn("void (*f)(Obj*, int, unsigned char, float) = Sink;", "Sink(self, n, 3, 1.0f);"))
        self.assertEqual([l for l in d if "Sink" in l], [])

    def test_skip_varargs(self):
        pre = "int Log(const char* s, int a, ...);\n"
        self.assertEqual(es(fn("Log(\"x\", n, 3);", pre=pre)), {})

    def test_skip_two_declarations(self):
        pre = HEAD + "void Sink(Obj* o, int v, unsigned char k, float f);\n"
        self.assertEqual([l for l in es(fn("Sink(self, n, 3, 1.0f);", pre=pre)) if "Sink" in l], [])

    def test_skip_callee_with_body(self):
        pre = "int Twice(int a) { return a * 2; }\n"
        self.assertEqual(es(fn("Twice(n);", pre=pre)), {})

    def test_skip_wrong_argument_count(self):
        self.assertEqual([l for l in es(fn("Sink(self, n);")) if "Sink" in l], [])

    def test_fill_skipped_in_conditional_but_ctor_kept(self):
        d = es(fn("if (n && Sink2(n)) { n = 0; }", pre="int Sink2(int a);\n"))
        self.assertTrue(find(d, "wrapval Sink2#0 ctor"))
        self.assertFalse(find(d, "wrapval Sink2#0 fill"))

    def test_fill_skipped_with_effect_argument(self):
        d = es(fn("Sink(self, n++, 3, 1.0f);"))
        self.assertTrue(find(d, "wrapval Sink#1 ctor"))
        self.assertFalse(find(d, "wrapval Sink#1 fill"))

    def test_labels_and_no_duplicates(self):
        d = rewordings.edits("wrapval", fn("Sink(self, n, 3, 1.0f);", "Pair(self, 2, n, 1);"), "82000000")
        self.assertTrue(all(l.startswith("wrapval") for l, _ in d))
        self.assertEqual(len({t for _, t in d}), len(d))

    def test_fresh_names(self):
        pre = HEAD + "struct WrapVal0 { int z; };\n"
        t = find(es(fn("Sink(self, n, 3, 1.0f);", pre=pre)), "wrapval Sink#1 ctor")[0]
        self.assertIn("WrapVal1(n)", t)

    def test_pointer_forms(self):
        d = es(fn("Sink(self, n, 3, 1.0f);"))
        t = find(d, "wrapval Sink#0 ptr ctor")[0]
        self.assertIn("struct WrapVal0 { Obj * v; WrapVal0(Obj * x) : v(x) {} };\nvoid Sink(WrapVal0 o, int v,", t)
        self.assertIn("Sink(WrapVal0(self), n", t)
        t = find(d, "wrapval Sink#0 ptr make")[0]
        self.assertIn("__forceinline WrapVal0 MakeWrapVal0(Obj * x) { WrapVal0 r; r.v = x; return r; }", t)
        self.assertIn("Sink(MakeWrapVal0(self), n", t)
        t = find(d, "wrapval Sink#0 ptr fill")[0]
        self.assertIn("WrapVal0 wv0;\n    wv0.v = self;\n    Sink(wv0, n", t)

    def test_const_pointer_skipped(self):
        d = es(fn("Take(self);", pre="struct Obj { int a; };\nvoid Take(const Obj* o);\n"))
        self.assertEqual(find(d, "ptr"), [])


if __name__ == "__main__":
    unittest.main()
