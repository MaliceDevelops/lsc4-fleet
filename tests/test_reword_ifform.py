"""Tests for rewordings/ifform.py (pure text, no compiler)."""
import unittest

from lsc4fleet.matching import rewordings

HEAD = "int Other(int x);\nint Sub_82100000(int a, int b, float f, int n, int* p)\n{\n"


def run(body):
    text = HEAD + body + "}\n"
    return [(l.split("@")[0], t[len(HEAD):-2]) for l, t in rewordings.edits("ifform", text, "82100000", "Sub_82100000")]


def of(kind, body):
    return [t for l, t in run(body) if l == "ifform " + kind]


class IfForm(unittest.TestCase):
    def test_unguard(self):
        got = of("unguard", "    if (n > 0) {\n for (int i = 0; i < n; ++i) p[i] = 0;\n }\n    return 0;\n")
        self.assertEqual(got, ["    for (int i = 0; i < n; ++i) p[i] = 0;\n    return 0;\n"])
        self.assertFalse(of("unguard", "    if (n > 0) { for (int i = 1; i < n; ++i) p[i] = 0; }\n"))
        self.assertFalse(of("unguard", "    if (n > 0) { for (int i = 0; i < b; ++i) p[i] = 0; }\n"))

    def test_flatten(self):
        got = of("flatten", "    if (a) { if (b || n) Other(1); }\n    return 0;\n")
        self.assertEqual(got, ["    if (a && (b || n)) Other(1);\n    return 0;\n"])
        self.assertFalse(of("flatten", "    if (a) { if (b) Other(1); else Other(2); }\n"))

    def test_chain(self):
        got = of("chain", "    if (a) { if (b) { Other(1); } else Other(9); } else Other(9);\n    return 0;\n")
        self.assertEqual(got[0], "    if (a && b) { Other(1); } else Other(9);\n    return 0;\n")
        self.assertIn("if (!a || !b) { Other(9); } else { Other(1); }", got[1])

    def test_or_and_split(self):
        s = "    if (a) return 1;\n    if (b) return 1;\n    return 0;\n"
        self.assertEqual(of("or", s)[0], "    if ((a) || (b)) return 1;\n    return 0;\n".replace("(a) || (b)", "a || b"))
        self.assertFalse(of("or", "    if (a) Other(1);\n    if (b) Other(1);\n"))      # does not leave: twice != once
        got = of("splitor", "    if (a || b) return 1;\n    return 0;\n")
        self.assertEqual(got, ["    if (a) return 1; if (b) return 1;\n    return 0;\n"])
        self.assertFalse(of("splitor", "    if (a || b) Other(1);\n"))
        self.assertEqual(of("splitand", "    if (a && b) Other(1);\n"), ["    if (a) { if (b) Other(1); }\n"])

    def test_unchain(self):
        got = of("unchain", "    if (a && b) Other(1); else Other(2);\n")
        self.assertEqual(got, ["    if (a) { if (b) Other(1); else Other(2); } else Other(2);\n"])

    def test_early_late(self):
        self.assertEqual(of("early", "    if (a) { Other(1); return 1; }\n    Other(2);\n    return 0;\n"),
                         ["    if (a) { Other(1); return 1; } else { Other(2);\n    return 0; }\n"])
        self.assertFalse(of("early", "    if (a) Other(1);\n    return 0;\n"))
        self.assertFalse(of("early", "    if (a) return 1;\n    int k = 2;\n    return k;\n"))   # declaration moves scope
        self.assertEqual(of("late", "    if (a) return 1; else { Other(2); }\n    return 0;\n"),
                         ["    if (a) return 1; Other(2);\n    return 0;\n"])

    def test_swap_negates_with_care(self):
        self.assertIn("if (n >= 3) { Other(2); } else { Other(1); }", of("swap", "    if (n < 3) Other(1); else Other(2);\n")[0])
        self.assertIn("if (!(f < 3.0f))", of("swap", "    if (f < 3.0f) Other(1); else Other(2);\n")[0])
        self.assertIn("if (!a)", of("swap", "    if (a) Other(1); else Other(2);\n")[0])
        self.assertIn("if (a) { Other(2); }", of("swap", "    if (!a) Other(1); else Other(2);\n")[0])
        self.assertIn("if (!a && !b)", of("swap", "    if (a || b) Other(1); else Other(2);\n")[0])

    def test_goto(self):
        got = of("goto", "    if (a) Other(1);\n    return 0;\n")
        self.assertEqual(len(got), 1)
        self.assertIn("if (!a) goto skip_", got[0])
        self.assertIn(": ;", got[0])


if __name__ == "__main__":
    unittest.main()
