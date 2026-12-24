import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addons" / "shift_rescue"))
from engine.impact import dependent_risks


class DependencyRiskTest(unittest.TestCase):
    def test_multiple_paths_no_duplicates(self):
        self.assertEqual(dependent_risks({1: [], 2: [1], 3: [1], 4: [2, 3]}, [1]), {2, 3, 4})

    def test_selection_boundary(self):
        self.assertEqual(dependent_risks({1: [], 3: [2]}, [1]), set())

    def test_no_direct_hit(self):
        self.assertEqual(dependent_risks({1: [], 2: [1]}, []), set())

    def test_do_not_recount_directly_affected_orders(self):
        self.assertEqual(dependent_risks({1: [], 2: [1], 3: [2]}, [1, 2]), {3})

    def test_reject_unknown_direct(self):
        with self.assertRaises(ValueError):
            dependent_risks({1: []}, [2])
