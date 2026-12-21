import unittest
from lsc4fleet.matching.beta_experiment import Trial, paired


class ExperimentTest(unittest.TestCase):
    def test_report_pairs_and_incomplete(self):
        score = paired(
            ['A', 'B', 'C', 'D'],
            [Trial('A', 'miss', (8, 10)), Trial('B', 'exact', (10, 10)), Trial('C', 'error')],
            [Trial('A', 'exact', (10, 10)), Trial('B', 'miss', (9, 10)), Trial('C', 'exact', (5, 5))],
        )
        self.assertEqual((score['total'], score['valid_pairs'], score['aligned_pairs']), (4, 2, 2))
        self.assertEqual((score['exact_alpha'], score['exact_beta']), (1, 2))
        self.assertEqual((score['gained'], score['lost']), (['A'], ['B']))
        self.assertEqual(score['incomplete'], ['C', 'D'])
        self.assertAlmostEqual(score['alignment_alpha'], .9)
        self.assertAlmostEqual(score['alignment_beta'], .95)

    def test_no_invention_on_timeouts(self):
        summary = paired(['A'], [Trial('A', 'error')], [Trial('A', 'error')])
        self.assertEqual(summary['valid_pairs'], 0)
        self.assertIsNone(summary['alignment_alpha'])

    def test_malformed_evidence(self):
        with self.assertRaises(ValueError):
            paired(['A'], [Trial('B', 'pending')], [])
        with self.assertRaises(ValueError):
            paired(['A'], [], [Trial('A', 'exact'), Trial('A', 'exact')])
        with self.assertRaises(ValueError):
            Trial('A', 'error', (1, 1))
        with self.assertRaises(ValueError):
            Trial('A', 'exact', (5, 4))