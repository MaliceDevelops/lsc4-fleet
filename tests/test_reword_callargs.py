"""Tests for rewordings/callargs.py: call arguments named before the call, and the 'globals' form."""
import unittest

from lsc4fleet.matching import rewordings

HEAD = """struct Pose { float x; float y; };
struct Obj { int a; int b; Pose* pose; Obj* next; };
extern Obj g_82D00000;
extern int g_82D00010;
extern float g_82D00020[8];
extern volatile int g_82D00030;
int Callee(Obj* o, int v, Pose* p);
int Callee2(int a, int b);
void Sink(int a);
"""


def fn(*lines, head="void Sub_82000000(Obj* self, int n)"):
    return HEAD + head + "\n{\n" + "\n".join("    " + l for l in lines) + "\n}\n"


def es(src):
    return dict(rewordings.edits("callargs", src, "82000000"))


def find(d, part):
    r = [t for l, t in d.items() if part in l]
    return r


class TestCallargs(unittest.TestCase):
    def test_all_ltr_and_rtl_with_proto_types(self):
        d = es(fn("Pose p;", "Callee(self, self->a, &p);"))
        t = [t for l, t in d.items() if l.startswith("callargs all@")][0]
        self.assertIn("    int ca1 = self->a;\n    Pose* ca2 = &p;\n    Callee(self, ca1, ca2);", t)
        t = [t for l, t in d.items() if l.startswith("callargs all rtl@")][0]
        self.assertIn("    Pose* ca2 = &p;\n    int ca1 = self->a;\n    Callee(self, ca1, ca2);", t)

    def test_addr_value_and_singles(self):
        d = es(fn("Pose p;", "Callee(self, self->a, &p);"))
        self.assertIn("Callee(self, self->a, ca2);", find(d, "callargs addr")[0])
        self.assertIn("Callee(self, ca1, &p);", find(d, "callargs value")[0])
        d = es(fn("Pose p;", "Callee(self->next, self->a, &p);"))
        self.assertEqual(len(find(d, "callargs arg")), 2)       # the third alone equals 'addr'
        self.assertEqual(len(find(d, "callargs addr")), 1)

    def test_plain_locals_and_numbers_not_named(self):
        d = es(fn("Callee2(n, 3);"))
        self.assertEqual([l for l in d if l.startswith("callargs") and "globals" not in l], [])

    def test_global_array_decays_and_type_without_proto(self):
        d = es(fn("Sink2(g_82D00020, self->a);").replace("void Sink(int a);", "void Sink2(float* a, int b);"))
        self.assertIn("float* ca0 = g_82D00020;", find(d, "callargs all@")[0])

    def test_type_from_file_when_no_proto(self):
        d = es(fn("self->next->a = Unknown(self->pose);").replace("void Sink(int a);", ""))
        self.assertIn("Pose* ca0 = self->pose;", find(d, "callargs all@")[0])

    def test_unknown_type_skipped(self):
        d = es(fn("Unknown(foo->bar);"))
        self.assertEqual([l for l in d if "callargs all" in l], [])

    def test_skip_args_with_calls_increments_assignments(self):
        for arg in ("Callee2(1, 2)", "n++", "(n = 3)"):
            d = es(fn("Callee2(self->a, %s);" % arg))
            for l, t in d.items():
                if l.startswith("callargs") and "globals" not in l:
                    self.assertNotIn(arg + ";\n", t)
                    self.assertNotIn("= %s;" % arg, t)
        d = es(fn("Callee2(self->a, Callee2(1, 2));"))
        self.assertFalse([l for l in d if "callargs" in l and "globals" not in l])      # an argument with a call: only constant addresses

    def test_skip_not_unconditional(self):
        for body in ("if (n && Callee2(self->a, 1)) n = 2;", "if (n || Callee2(self->a, 1)) n = 2;",
                     "n = n ? Callee2(self->a, 1) : 0;", "while (Callee2(self->a, 1)) n++;",
                     "for (n = Callee2(self->a, 1); n < 3; n++) n++;"):
            d = es(fn(body))
            self.assertEqual([l for l in d if "globals" not in l], [], body)

    def test_call_first_in_if_condition(self):
        d = es(fn("if (Callee2(self->a, n) == 0) return;"))
        t = find(d, "callargs all@")[0]
        self.assertIn("    int ca0 = self->a;\n    if (Callee2(ca0, n) == 0) return;", t)

    def test_assignment_return_and_declaration(self):
        d = es(fn("int r = Callee2(self->a, n);", "n = Callee2(self->b, n);"))
        ts = find(d, "callargs all@")
        self.assertEqual(len(ts), 2)
        self.assertTrue(any("int ca0 = self->a;\n    int r = Callee2(ca0, n);" in t for t in ts))
        d = es(fn("return Callee2(self->a, n);", head="int Sub_82000000(Obj* self, int n)"))
        self.assertIn("int ca0 = self->a;\n    return Callee2(ca0, n);", find(d, "callargs all@")[0])

    def test_braces_for_sole_body(self):
        d = es(fn("if (n)", "    Callee2(self->a, n);"))
        t = find(d, "callargs all@")[0]
        self.assertIn("if (n)\n        {\n            int ca0 = self->a;\n            Callee2(ca0, n);\n        }", t)

    def test_reuse_later_address(self):
        d = es(fn("Callee(&g_82D00000, self->a, 0);", "Callee(&g_82D00000, n, 0);"))
        t = find(d, "callargs all rtl reuse@")[0]
        self.assertIn("int ca1 = self->a;\n    Obj* ca0 = &g_82D00000;\n    Callee(ca0, ca1, 0);\n    Callee(ca0, n, 0);", t)

    def test_no_double_use_of_name_with_existing_ca(self):
        d = es(fn("int ca0 = 1;", "Callee2(self->a, n + ca0);"))
        t = find(d, "callargs all@")[0]
        self.assertNotIn("int ca0 = self->a", t)

    def test_labels_and_no_duplicates(self):
        d = rewordings.edits("callargs", fn("Callee(self, self->a, 0);", "Callee2(self->b, self->a);"), "82000000")
        self.assertTrue(all(l.startswith("callargs") for l, _ in d))
        self.assertEqual(len({t for _, t in d}), len(d))

    def test_helper_context(self):
        src = "struct S { int a; };\nint Hp(int a, int b);\nstruct W { int Get(S* s) { return Hp(s->a, 2); } };\nvoid Sub_82000000(S* s) { }\n"
        d = es(src)
        self.assertIn("int ca0 = s->a;", find(d, "callargs all@")[0])

    def test_every_same_and_nested(self):
        d = es(fn("Callee2(self->a, 1);", "Callee2(self->b, 2);", "Callee2(self->a, 3);"))
        t = find(d, "callargs every@")[0]
        self.assertEqual(t.count("int cas"), 3)
        t = find(d, "callargs same@")[0]
        self.assertEqual(t.count("= self->a;"), 2)
        self.assertNotIn("= self->b;", t)
        d = es(fn("Sink(Callee2(self->a, n));"))
        self.assertIn("int ca0 = self->a;\n    Sink(Callee2(ca0, n));", find(d, "callargs all@")[0])
        d = es(fn("Callee2(Callee2(self->a, 1), Callee2(self->b, 1));"))
        self.assertEqual(find(d, "callargs all@"), [])          # two effectful siblings: no hoisting out of the order

    def test_globals_form(self):
        d = es(fn("int x = g_82D00010 + n;", "g_82D00000.a = x;", "Callee(&g_82D00000, g_82D00010, 0);",
                  "int y = g_82D00030;", "float z = g_82D00020[2];"))
        t = find(d, "globals@")[0]
        self.assertIn("{\n    int* p_g_82D00010 = &g_82D00010;\n    Obj* p_g_82D00000 = &g_82D00000;\n    int x = ", t)
        self.assertIn("int x = *p_g_82D00010 + n;", t)
        self.assertIn("p_g_82D00000->a = x;", t)
        self.assertIn("Callee(p_g_82D00000, *p_g_82D00010, 0);", t)
        self.assertIn("int y = g_82D00030;", t)                      # volatile left alone
        self.assertIn("g_82D00020[2]", t)                            # arrays only in 'globals all'
        t = find(d, "globals all@")[0]
        self.assertIn("float* p_g_82D00020 = g_82D00020;", t)
        self.assertIn("p_g_82D00020[2]", t)
        self.assertEqual(len(find(d, "globals g_82D")), 3)


if __name__ == "__main__":
    unittest.main()
