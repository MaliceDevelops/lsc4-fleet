"""Tests for rewordings/fieldptr.py (pure text, no compiler)."""
import unittest

from lsc4fleet.matching import rewordings

SRC = """struct Inner { int q; };
struct Obj {
    int a;
    void* next;
    float f;
    volatile int v;
    unsigned bits : 3;
    int arr[4];
    Inner in;
    Obj* link;
    Obj(float z) { a = 0; f = z; }
};
int Sub_82100000(Obj* self, const Obj* ro, int k)
{
    int n = 0;
    if (self->next != 0 && k > 0) {
        n = (int)self->next;
        self->a = n;
    }
    return n + self->a;
}
"""


def run(text=SRC, addr="82100000"):
    return rewordings.edits("fieldptr", text, addr, "Sub_" + addr)


def labels(text=SRC):
    return [l for l, _ in run(text)]


def get(part, text=SRC):
    for l, t in run(text):
        if part in l:
            return t
    raise AssertionError("no %r in %r" % (part, labels(text)))


class T(unittest.TestCase):
    def test_all_uses_pointer_before_first_statement(self):
        t = get("self->a all")
        self.assertIn("    int* fp0 = &self->a;\n    if (self->next", t)
        self.assertIn("*fp0 = n;", t)
        self.assertIn("return n + *fp0;", t)
        self.assertNotIn("self->a", t.split("fp0 = &self->a;")[1])
        self.assertLess(t.index("fp0 = &"), t.index("if (self->next"))

    def test_all_declared_before_the_statement_holding_the_first_use(self):
        t = get("self->next all")
        self.assertIn("    void** fp0 = &self->next;\n    if (*fp0 != 0 && k > 0) {", t)
        self.assertIn("n = (int)*fp0;", t)

    def test_first_only(self):
        t = get("self->next first")
        self.assertIn("if (*fp0 != 0", t)
        self.assertIn("n = (int)self->next;", t)

    def test_one_use_has_no_first_edit(self):
        src = SRC.replace("n = (int)self->next;", "n = 1;")
        self.assertFalse([l for l in labels(src) if "self->next first" in l])
        self.assertTrue([l for l in labels(src) if "self->next all" in l])

    def test_cast_store(self):
        src = "void Sub_82100000(char* p, int v)\n{\n    v += 1;\n    *(int*)((char*)p + 0x1f0) = v;\n}\n"
        t = get("all", src)
        self.assertIn("    int* fp0 = (int*)((char*)p + 0x1f0);\n    *fp0 = v;", t)

    def test_every_path(self):
        t = get("every path")
        self.assertIn("&self->next", t)
        self.assertIn("&self->a", t)

    def test_constructor_member(self):
        t = [t for l, t in run() if l.startswith("fieldptr a all")][0]
        self.assertIn("int* fp0 = &a; *fp0 = 0;", t)

    def test_volatile_kept(self):
        src = SRC.replace("n = (int)self->next;", "n = self->v + self->v;")
        t = get("self->v all", src)
        self.assertIn("volatile int* fp0 = &self->v;", t)

    def test_const_base_keeps_const(self):
        src = SRC.replace("return n + self->a;", "return n + ro->a + ro->a;")
        t = get("ro->a all", src)
        self.assertIn("const int* fp0 = &ro->a;", t)

    def test_paren_when_base_of_arrow(self):
        src = SRC.replace("return n + self->a;", "return n + self->link->a + self->link->f;")
        t = get("self->link all", src)
        self.assertIn("(*fp0)->a", t)
        self.assertIn("Obj** fp0 = &self->link;", t)

    def test_skip_bitfield_array_struct_unknown(self):
        src = SRC.replace("return n + self->a;", "return n + self->bits + self->arr[1] + self->bits + self->in.q + self->in.q + self->zz + self->zz;")
        for bad in ("self->bits", "self->arr", "self->in all", "self->zz"):
            self.assertFalse([l for l in labels(src) if bad in l], bad)
        self.assertTrue([l for l in labels(src) if "self->in.q" in l])

    def test_skip_base_reassigned(self):
        src = SRC.replace("n = (int)self->next;", "self = self->link;\n        n = (int)self->next;")
        t = labels(src)
        # the path self->next is used before and after the reassignment: no run spans it
        self.assertFalse([l for l in t if l.startswith("fieldptr self->a all")])

    def test_runs_split_at_reassignment(self):
        src = ("struct S { int a; };\nint Sub_82100000(S* p, S* q)\n{\n    int n = p->a;\n    n += p->a;\n    p = q;\n"
               "    n += p->a;\n    n += p->a;\n    return n;\n}\n")
        ls = [l for l in labels(src) if l.startswith("fieldptr p->a all")]
        self.assertEqual(len(ls), 2)

    def test_skip_declared_inside_span(self):
        src = ("struct S { int a; };\nint Sub_82100000(S** pp)\n{\n    int n = 0;\n    for (int i = 0; i < 2; i++)\n"
               "        n += pp[i]->a;\n    n += pp[0]->a;\n    return n;\n}\n")
        self.assertFalse([l for l in labels(src) if "pp[i]" in l])

    def test_skip_function_with_goto(self):
        src = SRC.replace("return n + self->a;", "goto end;\nend:\n    return n + self->a;")
        self.assertFalse([l for l in labels(src) if "self->" in l])

    def test_skip_switch_body(self):
        src = ("struct S { int a; };\nint Sub_82100000(S* p, int k)\n{\n    switch (k) {\n    case 1:\n        p->a = 1;\n"
               "        p->a += 2;\n        break;\n    }\n    return 0;\n}\n")
        self.assertFalse([l for l in labels(src) if "p->a all" in l])

    def test_skip_side_effects_and_address(self):
        src = ("struct S { int a; };\nint Sub_82100000(S** pp, S* p)\n{\n    int* q = &p->a;\n    return pp[next()]->a + pp[next()]->a;\n}\n")
        self.assertFalse([l for l in labels(src) if "next()" in l or "p->a" in l])

    def test_labels_start_with_kind_and_no_duplicates(self):
        ls = labels()
        self.assertTrue(all(l.startswith("fieldptr") for l in ls))
        self.assertEqual(len({t for _, t in run()}), len(ls))


if __name__ == "__main__":
    unittest.main()
