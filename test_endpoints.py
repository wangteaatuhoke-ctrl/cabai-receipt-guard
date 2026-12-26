import os, unittest
os.environ["CABAI_PRIVATE"] = "1"
os.environ["CABAI_OWNER_TOKEN"] = "test-token"
import app
from core import parse_receipt, verdict_receipt

class TestNewPaths(unittest.TestCase):
    def test_single_space_item(self):
        r = parse_receipt("Warung\n2026-12-26\nTelur 28.000\nTOTAL: 28.000")
        self.assertEqual(r["computed_total"], 28000)
    def test_mismatch_only_reason(self):
        v = verdict_receipt(app.SAMPLES["mismatch"])
        self.assertEqual([x.split()[0] for x in v["reasons"]], ["TOTAL_MISMATCH"])
    def test_badge_dynamic(self):
        self.assertIn("__KEY_BADGE__", app.PAGE)
    def test_owner_token_gate_in_code(self):
        src = open("app.py").read()
        self.assertIn("X-Cabai-Token", src)
        self.assertIn("owner token required", src)
if __name__ == "__main__":
    unittest.main()
