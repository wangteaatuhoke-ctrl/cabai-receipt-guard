import unittest
from eval import run_eval
class EvalTest(unittest.TestCase):
    def test_120_cases_all_correct(self):
        r = run_eval()
        self.assertEqual(r["total"], 120)
        self.assertEqual(r["correct"], 120)
        self.assertEqual(r["by_status"]["QUARANTINE"], 32)
if __name__ == "__main__":
    unittest.main()
