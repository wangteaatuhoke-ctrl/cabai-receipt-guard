import json, os, tempfile, unittest
from ledger import Ledger
from github_public_sync import (build_public_summary, write_summary_file,
                                load_summary_file)

class TestPublicSummary(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = Ledger(os.path.join(self.tmp.name, "t.db"))
        self.ledger.db.executemany(
            "INSERT INTO entries VALUES (?,?,?,?,?,?)",
            [("fp1", "Warung Secret", 115000, "OK", "[]", 1),
             ("fp2", "Toko Secret", 18000, "QUARANTINE", "[]", 2),
             ("fp3", "Warung Secret", 5000, "VOICE", "[]", 3)])
        self.ledger.db.commit()
    def tearDown(self):
        self.tmp.cleanup()
    def test_counts_only_no_private_fields(self):
        s = build_public_summary(self.ledger, provider_names=["box", "github", "Bad Name"])
        self.assertEqual(s["entries_total"], 3)
        self.assertEqual(s["counts_by_status"], {"OK": 1, "QUARANTINE": 1, "VOICE": 1})
        self.assertEqual(s["provider_names"], ["box", "github"])
        blob = json.dumps(s)
        for leak in ("Warung", "115000", "fp1", "merchant", "amount", "fingerprint"):
            self.assertNotIn(leak, blob)
    def test_write_load_roundtrip_and_poisoned_file(self):
        path = os.path.join(self.tmp.name, "summary.json")
        write_summary_file(path, build_public_summary(self.ledger))
        self.assertEqual(load_summary_file(path)["entries_total"], 3)
        with open(path, "w") as fh:
            json.dump({"entries_total": 3, "merchant": "Warung Secret",
                       "amount": 115000, "token": "x",
                       "sprite_role": "private merchant=Warung"}, fh)
        clean = load_summary_file(path)
        self.assertNotIn("merchant", clean)
        self.assertNotIn("amount", clean)
        self.assertNotIn("token", clean)
        self.assertNotIn("sprite_role", clean)
    def test_missing_or_broken_file_is_none(self):
        self.assertIsNone(load_summary_file(os.path.join(self.tmp.name, "nope.json")))
        bad = os.path.join(self.tmp.name, "bad.json")
        open(bad, "w").write("{not json")
        self.assertIsNone(load_summary_file(bad))
    def test_endpoint_gates_in_code(self):
        src = open("app.py").read()
        self.assertIn('"/public-summary"', src)
        self.assertIn("private Sprite only", src)
        self.assertIn("__SUMMARY__", src)
if __name__ == "__main__":
    unittest.main()
