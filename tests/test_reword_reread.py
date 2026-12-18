"""Tests for rewordings/reread.py (pure text, no compiler)."""
import unittest

from lsc4fleet.matching import rewordings

HEAD = "struct Obj { int a; Obj* link; float f; };\nint Other(int x);\nint Sub_82100000(Obj* self, int k)\n{\n"


def run(body):
    text = HEAD + body + "}\n"
    return {l.rsplit("@", 1)[0] + "@" + str(i): t[len(HEAD):-2] for i, (l, t) in
            enumerate(rewordings.edits("reread", text, "82100000", "Sub_82100000"))}


def bodies(body):
    return list(run(body).values())


class Reread(unittest.TestCase):
    def test_one_use_at_a_time_then_all_then_the_local_goes(self):
        got = run("    Obj* o = self->link;\n    o->a = 1;\n    return o->a;\n")
        self.assertEqual([k.split("@")[0] for k in got], ["reread o", "reread o", "reread o all", "reread o drop"])
        v = list(got.values())
        self.assertEqual(v[0], "    Obj* o = self->link;\n    self->link->a = 1;\n    return o->a;\n")
        self.assertEqual(v[1], "    Obj* o = self->link;\n    o->a = 1;\n    return self->link->a;\n")
        self.assertIn("Obj* o = self->link;\n    self->link->a = 1;\n    return self->link->a;", v[2])
        self.assertNotIn("Obj* o", v[3])

    def test_the_value_of_a_later_assignment_counts(self):
        got = bodies("    int n = 0;\n    n = self->a;\n    return n + k;\n")
        self.assertEqual(got, ["    int n = 0;\n    n = self->a;\n    return self->a + k;\n"])

    def test_expression_gets_parentheses_where_needed(self):
        self.assertIn("return (k + 1) * 2;", bodies("    int n = k + 1;\n    return n * 2;\n")[0])

    def test_a_read_in_another_locals_initialiser(self):
        self.assertIn("int m = self->a;",
                      bodies("    int n = self->a;\n    int m = n;\n    return m + n;\n")[0])

    def test_skips(self):
        for why, body in {
                "a call": "    int n = Other(k);\n    return n;\n",
                "its address is taken": "    int n = self->a;\n    int* p = &n;\n    return n;\n",
                "changed in place": "    int n = self->a;\n    n += 1;\n    return n;\n",
                "reads itself": "    int n = 0;\n    n = n + k;\n    return n;\n"}.items():
            with self.subTest(why):
                self.assertFalse([b for b in bodies(body) if "return n;" not in b], why)

    def test_no_use_after_an_input_was_written_again(self):
        got = bodies("    int n = k;\n    self->a = n;\n    k = 2;\n    return n;\n")
        self.assertTrue(got)
        self.assertTrue(all("return n;" in b for b in got))

    def test_two_locals_in_one_declaration_are_never_dropped(self):
        self.assertFalse([k for k in run("    int n = k, m = 1;\n    return n + m;\n") if "drop" in k])


if __name__ == "__main__":
    unittest.main()
