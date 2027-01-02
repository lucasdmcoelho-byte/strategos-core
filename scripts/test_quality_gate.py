import unittest

from scripts.check_crap import changed_line_numbers, crap_score, functions_in
from scripts.check_mutation_score import mutation_score


class CrapScoreTests(unittest.TestCase):
    def test_extracts_added_lines_from_diff_hunks(self):
        diff = "@@ -8,0 +9,2 @@\n+one\n+two\n@@ -20,2 +21,0 @@\n-old\n-old\n"
        self.assertEqual(changed_line_numbers(diff), {9, 10})

    def test_includes_class_methods(self):
        functions = functions_in("class Timeline:\n    def calculate(self):\n        return True\n")
        self.assertEqual([(function.name, function.lineno) for function in functions], [("calculate", 2)])

    def test_covered_function_score_is_its_complexity(self):
        self.assertEqual(crap_score(5, 1.0), 5.0)

    def test_score_penalizes_uncovered_complexity(self):
        self.assertEqual(crap_score(4, 0.5), 6.0)

    def test_rejects_invalid_inputs(self):
        with self.assertRaises(ValueError):
            crap_score(0, 0.5)
        with self.assertRaises(ValueError):
            crap_score(4, 1.1)


class MutationScoreTests(unittest.TestCase):
    def test_score_counts_uncovered_mutants_as_not_killed(self):
        stats = {
            "killed": 7,
            "survived": 1,
            "no_tests": 1,
            "skipped": 1,
            "total": 10,
        }
        self.assertAlmostEqual(mutation_score(stats), 700 / 9)

    def test_rejects_inconsistent_results(self):
        with self.assertRaises(ValueError):
            mutation_score({"killed": 2, "survived": 0, "total": 1})
