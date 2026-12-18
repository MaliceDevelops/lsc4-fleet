"""Tests for rewordings/floatconst.py (image_float is patched; no image needed)."""
import struct, unittest

from lsc4fleet.matching import rewordings
from lsc4fleet.matching.rewordings import floatconst

VALUES = {0x820BEEF4: 0.017453292, 0x82000A2C: 50.0, 0x82000D6C: 4.0, 0x82000A34: 0.0, 0x82000DC8: -1.5,
          0x82000001: 1e-5, 0x82000002: float("nan"), 0x82000003: 0.1}


def fake(addr):
    v = VALUES.get(addr)
    return None if v is None else struct.unpack(">f", struct.pack(">f", v))[0] if v == v else None


SRC = """struct S { float a; };
extern float g_820BEEF4;
extern const float g_82000A2C, g_82000D6C;
float Sub_82100000(S* s, float x)
{
    float y = x * g_820BEEF4;
    y += s->a * g_820BEEF4;
    return y * g_82000A2C - g_82000D6C;
}
"""


def run(text=SRC):
    return rewordings.edits("floatconst", text, "82100000", "Sub_82100000")


def get(part, text=SRC):
    for l, t in run(text):
        if part in l:
            return t
    raise AssertionError("no %r in %r" % (part, [l for l, _ in run(text)]))


class T(unittest.TestCase):
    def setUp(self):
        self._old = rewordings.image_float
        rewordings.image_float = fake

    def tearDown(self):
        rewordings.image_float = self._old

    def test_literal_text(self):
        for v in (50.0, 0.017453292, 1e-5, 0.1, 1.0, 123456789.0, 3.4e38, 1e-30):
            f = struct.unpack(">f", struct.pack(">f", v))[0]
            s = floatconst.literal(f)
            self.assertTrue(s.endswith("f") and any(c in s for c in ".e"), s)
            self.assertEqual(struct.pack(">f", float(s[:-1])), struct.pack(">f", f))
        self.assertEqual(floatconst.literal(50.0), "50.0f")
        self.assertEqual(floatconst.literal(fake(0x82000A34)), "0.0f")

    def test_static(self):
        t = get("g_820BEEF4 static")
        self.assertIn("static const float g_820BEEF4 = 0.017453292f;", t)
        self.assertNotIn("extern float g_820BEEF4", t)
        self.assertIn("y = x * g_820BEEF4;", t)

    def test_static_in_list_keeps_others(self):
        t = get("g_82000D6C static")
        self.assertIn("extern const float g_82000A2C;\nstatic const float g_82000D6C = 4.0f;", t)

    def test_literal_all_reads_and_line_goes(self):
        t = get("g_820BEEF4 literal")
        self.assertNotIn("g_820BEEF4", t)
        self.assertEqual(t.count("0.017453292f"), 2)
        self.assertNotIn("\n\n", t)

    def test_literal_one(self):
        ls = [l for l, _ in run() if "g_820BEEF4 literal one" in l]
        self.assertEqual(len(ls), 2)
        t = get("g_820BEEF4 literal one")
        self.assertIn("extern float g_820BEEF4;", t)
        self.assertEqual(t.count("0.017453292f"), 1)
        self.assertEqual(t.count("g_820BEEF4"), 2)
        self.assertFalse([l for l in run() if "g_82000A2C literal one" in l[0]])   # one read only

    def test_all(self):
        t = get("all static")
        self.assertEqual(t.count("static const float"), 3)
        t = get("all literal")
        self.assertNotIn("g_8", t.replace("Sub_8", ""))
        self.assertIn("y * 50.0f - 4.0f", t)

    def test_all_only_with_two(self):
        src = "extern float g_82000A2C;\nfloat f(float x) { return x * g_82000A2C; }\n"
        self.assertFalse([l for l, _ in run(src) if "all" in l])

    def test_negative_in_parens(self):
        src = "extern float g_82000DC8;\nfloat f(float x) { return x * g_82000DC8; }\n"
        self.assertIn("x * (-1.5f)", get("literal", src))

    def test_skip_written(self):
        src = SRC.replace("return", "g_820BEEF4 = 2.0f;\n    return")
        self.assertFalse([l for l, _ in run(src) if "g_820BEEF4" in l])

    def test_skip_address_taken(self):
        src = SRC.replace("return", "float* p = &g_82000A2C;\n    return")
        self.assertFalse([l for l, _ in run(src) if "g_82000A2C" in l])

    def test_skip_volatile_array_nan_missing(self):
        src = ("extern volatile float g_82000A2C;\nextern float g_82000D6C[4];\nextern float g_82000002;\n"
               "extern float g_82000999;\nfloat f(float x) { return x * g_82000A2C * g_82000D6C[1] * g_82000002 * g_82000999; }\n")
        self.assertEqual(run(src), [])

    def test_skip_unread(self):
        self.assertEqual(run("extern float g_82000A2C;\nvoid f() {}\n"), [])

    def test_skip_increment(self):
        src = "extern float g_82000A2C;\nvoid f() { g_82000A2C += 1.0f; float y = g_82000A2C; }\n"
        self.assertEqual(run(src), [])

    def test_comment_not_edited(self):
        src = "extern float g_82000A2C;\n// uses g_82000A2C\nfloat f(float x) { return x * g_82000A2C; }\n"
        self.assertIn("// uses g_82000A2C", get("literal", src))


if __name__ == "__main__":
    unittest.main()
