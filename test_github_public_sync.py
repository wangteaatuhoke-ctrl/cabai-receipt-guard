import unittest
from github_public_sync import (sanitize_public_summary, build_issue_payload,
    create_github_issue, handle_github_issue_endpoint, PUBLIC_DENIED_FIELDS)

class T(unittest.TestCase):
    def test_public_allowlist_strips_private(self):
        raw = {"entries_total": 3, "counts_by_status": {"OK": 1, "QUARANTINE": 2, "EVIL": 9},
               "merchant": "Warung", "amount": 115000, "fingerprint": "abc",
               "connection_id": "conn_x", "provider_names": ["box", "Bad Name!"],
               "box_upload_status": 201, "sprite_role": "private"}
        out = sanitize_public_summary(raw)
        self.assertEqual(out["counts_by_status"], {"OK": 1, "QUARANTINE": 2})
        self.assertEqual(out["provider_names"], ["box"])
        for f in PUBLIC_DENIED_FIELDS:
            self.assertNotIn(f, out)
    def test_issue_payload_no_private(self):
        p = build_issue_payload({"status": "QUARANTINE", "reasons": ["injection"],
            "parsed": {"merchant": "Warung", "stated_total": 1}, "fingerprint": "x"})
        self.assertNotIn("Warung", p["title"] + p["body"])
        self.assertIn("QUARANTINE", p["title"])
    def test_create_issue_mock_gateway(self):
        seen = {}
        def fake_call(base, provider, conn, path, method="GET", body=None):
            seen.update(base=base, provider=provider, conn=conn, path=path, method=method, body=body)
            return 201, {"number": 7}
        st, out = create_github_issue(fake_call, "http://sprite.internal/v1/gateway",
                                      "conn_1", "owner/repo", {"status": "OK", "reasons": []})
        self.assertEqual((st, out["issue_number"]), (201, 7))
        self.assertEqual(seen["path"], "repos/owner/repo/issues")
        self.assertEqual(seen["provider"], "github")
    def test_no_grant_and_bad_repo(self):
        self.assertEqual(create_github_issue(lambda *a, **k: (200, {}), None, None,
                                             "owner/repo", {})[0], 502)
        self.assertEqual(create_github_issue(lambda *a, **k: (200, {}), "b", "c",
                                             "../evil", {})[0], 400)
    def test_endpoint_gates(self):
        kw = dict(repo="o/r", verdict={}, discover=lambda: (None, []),
                  find_connection=lambda p, n: None, call=lambda *a, **k: (200, {}), environ={})
        self.assertEqual(handle_github_issue_endpoint(private=False, owner_ok=True, **kw)[0], 403)
        self.assertEqual(handle_github_issue_endpoint(private=True, owner_ok=False, **kw)[0], 401)
        self.assertEqual(handle_github_issue_endpoint(private=True, owner_ok=True, **kw)[0], 502)

    def test_verifier_attacks(self):
        out = sanitize_public_summary({"sprite_role": "private merchant=X token=y",
            "generated_at": "2026 token=y", "last_sync_at": "bukan-iso",
            "entries_total": True, "counts_by_status": {"OK": True}})
        self.assertNotIn("sprite_role", out); self.assertNotIn("token", out["generated_at"])
        self.assertNotIn("entries_total", out); self.assertEqual(out["counts_by_status"], {})
        p = build_issue_payload({"status": "FLAG", "reasons": ["merchant Warung 115000", "total_mismatch"]})
        self.assertNotIn("Warung", p["body"]); self.assertIn("total_mismatch", p["body"])
        self.assertIn("FLAG", build_issue_payload(None)["title"])
        self.assertNotIn("Reason:", build_issue_payload({"reasons": "abc"})["body"])
        def boom(*a, **k): raise RuntimeError("secret leak")
        st, out2 = create_github_issue(boom, "b", "c", "owner/repo", {})
        self.assertEqual(st, 502); self.assertNotIn("secret", str(out2))
        self.assertEqual(create_github_issue(lambda *a, **k: (201, {}), "b", "c", "owner/repo.", {})[0], 400)

if __name__ == "__main__":
    unittest.main()
