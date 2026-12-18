"""Tests for rewordings/floatsplit.py: float sums regrouped or computed in named steps."""
import unittest

from lsc4fleet.matching import rewordings

HEAD = """struct V { float x; float y; float z; float c[4]; };
extern float g_82D00000;
"""


def fn(*lines, head="float Sub_82000000(V* v, float* d, float s, int n)"):
    return HEAD + head + "\n{\n" + "\n".join("    " + l for l in lines) + "\n}\n"


def es(src):
    return dict(rewordings.edits("floatsplit", src, "82000000"))


def find(d, part):
    return [t for l, t in d.items() if part in l]


def body(t):
    return t[t.index("{\n", t.index("Sub_82000000")):]


SUM3 = fn("return v->x * v->x + (v->y * v->y + v->z * v->z);")


class TestFloatsplit(unittest.TestCase):
    def test_order_both_groupings_skip_original(self):
        d = es(SUM3)
        o = [l for l in d if l.startswith("floatsplit order")]
        self.assertEqual(len(o), 11)                                    # 6 orders x 2 groupings, the original left out
        self.assertTrue(all(l.startswith("floatsplit") for l in d))
        self.assertTrue(find(d, "order 201 right"))
        self.assertIn("return v->z * v->z + (v->x * v->x + v->y * v->y);", find(d, "order 201 right")[0])
        self.assertIn("return v->x * v->x + v->y * v->y + v->z * v->z;", find(d, "order 012 left")[0])
        self.assertNotIn(SUM3, d.values())

    def test_name_each_product(self):
        d = es(SUM3)
        names = [l for l in d if l.startswith("floatsplit name")]
        self.assertEqual(len(names), 3)
        t = find(d, "name 1@")[0]
        self.assertIn("    float fs0 = v->y * v->y;\n    return v->x * v->x + (fs0 + v->z * v->z);", t)

    def test_steps_accumulator(self):
        d = es(fn("float r = d[0] * d[0] + d[1] * d[1] + d[2] * d[2];", "return r;"))
        steps = [l for l in d if l.startswith("floatsplit steps")]
        self.assertEqual(len(steps), 6)
        t = find(d, "steps 210@")[0]
        self.assertIn("float fs0 = d[0] * d[0];\n    fs0 = d[1] * d[1] + fs0;\n    fs0 = d[2] * d[2] + fs0;\n    float r = fs0;", t)

    def test_minus_term_keeps_sign(self):
        d = es(fn("return v->x * s - v->y;"))
        t = find(d, "order 10 right")
        self.assertEqual(t, [])                                          # a negative term may not come first
        d = es(fn("return v->x - v->y * s + v->z * s;"))
        self.assertIn("return v->x + v->z * s - v->y * s;", find(d, "order 021 left")[0])
        self.assertIn("return v->x - (v->y * s - v->z * s);", find(d, "order 012 right")[0])

    def test_two_terms_and_four_terms(self):
        d = es(fn("return v->x * s + v->y;"))
        self.assertEqual([l.split("@")[0] for l in d if l.startswith("floatsplit order")], ["floatsplit order 10 right"])
        d = es(fn("return d[0] * s + d[1] * s + d[2] * s + d[3] * s;"))
        self.assertLessEqual(len([l for l in d if l.startswith("floatsplit order")]), 40)
        self.assertTrue(find(d, "order 3210 right"))

    def test_five_terms_inner_group_only(self):
        d = es(fn("return d[0] * s + d[1] * s + d[2] * s + d[3] * s + d[4] * s;"))
        self.assertFalse([l for l in d if "order" in l and len(l.split()[2]) > 4])     # no order of 5 terms
        self.assertTrue(d)

    def test_only_float_terms(self):
        d = es(fn("int a = n * n + 3;", "return (float)a;"))
        self.assertEqual(d, {})
        d = es(fn("return v->x * 2.0 + v->y;"))                          # a double literal: not float
        self.assertEqual(d, {})
        d = es(fn("return v->c[1] * s + v->c[2];"))                      # float array fields are known
        self.assertTrue(d)
        d = es(fn("float t[4];", "return t[0] * s + t[1];"))
        self.assertTrue(d)

    def test_no_product_no_edit(self):
        self.assertEqual(es(fn("return v->x + v->y + v->z;")), {})

    def test_hoist_only_when_unconditional(self):
        for line in ("if (n && (v->x * s + v->y > 1.0f)) return 1.0f;", "while (v->x * s + v->y > 1.0f) n++;",
                     "float q = n ? v->x * s + v->y : 0.0f;"):
            d = es(fn(line, "return 0.0f;"))
            self.assertEqual([l for l in d if "name" in l or "steps" in l or "inner" in l], [], line)
            if "while" in line:
                self.assertTrue([l for l in d if "order" in l])         # reordering in place is fine anywhere

    def test_no_hoist_past_other_effects(self):
        d = es(fn("return Other(n) + v->x * s + v->y;").replace("float Sub_82000000", "float Other(int);\nfloat Sub_82000000"))
        self.assertEqual([l for l in d if "name" in l or "steps" in l], [])

    def test_braces_for_sole_body(self):
        d = es(fn("if (n)", "    d[0] = v->x * s + v->y;"))
        t = find(d, "name 0@")[0]
        self.assertIn("if (n)\n        {\n            float fs0 = v->x * s;\n            d[0] = fs0 + v->y;\n        }", t)

    def test_scale_split(self):
        d = es(fn("float h = v->x * 0.5f;", "return h;"))
        self.assertIn("float h = v->x;\n    h *= 0.5f;", find(d, "floatsplit scale")[0])
        d = es(fn("float h;", "h = d[n] * s;", "return h;"))
        self.assertIn("h = d[n];\n    h *= s;", find(d, "floatsplit scale")[0])
        d = es(fn("float h = s * s;", "return h;"))                       # not a load
        self.assertEqual(find(d, "floatsplit scale"), [])

    def test_inner_product(self):
        d = es(fn("return (d[0] * d[1]) * s + v->z;"))
        self.assertIn("float fs0 = d[0] * d[1];\n    return fs0 * s + v->z;", find(d, "floatsplit inner 0@")[0])
        self.assertIn("return s * fs0 + v->z;", find(d, "inner swap")[0])

    def test_swap_named_product(self):
        d = es(fn("float p = d[2] * d[2];", "float acc = d[0] * d[0] + p;", "return acc;"))
        t = find(d, "floatsplit swap")[0]
        self.assertIn("float p = d[0] * d[0];\n    float acc = d[2] * d[2] + p;", t)

    def test_accumulate_pairs(self):
        d = es(fn("d[1] = (d[4] - d[5]) * s + d[1];", "d[0] = (d[2] - d[3]) * s + d[0];"))
        a = find(d, "accum@")[0]
        self.assertIn("float fs0 = d[4] - d[5];\n    float fs1 = d[2] - d[3];\n    d[1] += fs0 * s;\n    d[0] += fs1 * s;", a)
        r = find(d, "accum stores rev")[0]
        self.assertIn("    d[1] += fs0 * s;\n", r)
        self.assertTrue(r.index("d[0] += fs1 * s;") < r.index("d[1] += fs0 * s;"))
        self.assertTrue(find(d, "accum names rev"))

    def test_helper_context(self):
        src = ("struct W { float x; float y; float z;\n float Dot() const { return x * x + (y * y + z * z); } };\n"
               "float Sub_82000000(W* w) { return 1.0f; }\n")
        d = es(src)
        self.assertTrue(find(d, "name"))

    def test_labels_unique_texts(self):
        d = rewordings.edits("floatsplit", SUM3, "82000000")
        self.assertTrue(all(l.startswith("floatsplit") for l, _ in d))
        self.assertEqual(len({t for _, t in d}), len(d))
        self.assertLessEqual(len(d), 60)


if __name__ == "__main__":
    unittest.main()
