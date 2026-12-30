import unittest

from pinecone_memory import (amount_band, build_feature_text,
                             handle_pinecone_memory_endpoint,
                             local_hashed_vector, reason_codes,
                             sanitize_status)

VERDICT = {"status": "QUARANTINE",
           "reasons": ["PROMPT_INJECTION_QUARANTINE", "TOTAL_MISMATCH stated=1"],
           "parsed": {"merchant": "Warung Rahasia", "stated_total": 75000,
                      "computed_total": 70000,
                      "items": [{"name": "Beras premium", "qty": 1},
                                {"name": "Sabun cair", "qty": 1}]},
           "fingerprint": "deadbeefcafe"}


class PineconeMemoryTest(unittest.TestCase):
    def test_feature_text_redacted(self):
        text = build_feature_text(VERDICT, hour=9)
        for leaked in ("Warung", "Rahasia", "75000", "deadbeef", "Beras",
                       "Sabun"):
            self.assertNotIn(leaked, text)
        self.assertIn("quarantine", text)
        self.assertIn("50k_100k", text)
        self.assertIn("food", text)
        self.assertIn("household", text)

    def test_endpoint_stub_upsert_query(self):
        calls = []

        def call(base, provider, conn, path, method="GET", body=None, headers=None):
            calls.append((provider, path, body, headers))
            if path.endswith("/documents/upsert"):
                return 200, {"upserted_count": 1}
            if path.endswith("/documents/search"):
                return 200, {"matches": [{"_id": "receipt-x", "_score": 0.9,
                                          "fields": {"status": "FLAG",
                                                     "reason_codes": []}}]}
            if path == "inference/embed":
                return 200, {"data": [{"values": [0.1, 0.2]}]}
            if path.endswith("/query"):
                return 200, {"matches": [{"id": "receipt-x", "score": 0.9,
                                          "metadata": {"status": "FLAG",
                                                       "reason_codes": []}}]}
            return 200, {}

        code, payload = handle_pinecone_memory_endpoint(
            private=True, owner_ok=True, verdict=VERDICT,
            discover=lambda: ("http://gw", {}),
            find_connection=lambda providers, name: "conn-test",
            call=call, environ={}, hour=9)
        self.assertEqual(code, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["neighbors"][0]["status"], "FLAG")
        self.assertEqual(payload["api"], "documents")
        doc_up = [c for c in calls if c[1].endswith("/documents/upsert")][0]
        self.assertEqual(doc_up[3], {"X-Pinecone-Api-Version": "2026-10"})
        self.assertEqual(doc_up[2]["documents"][0]["chunk_text"], payload["feature_text"])
        doc_search = [c for c in calls if c[1].endswith("/documents/search")][0]
        self.assertEqual(doc_search[2]["score_by"][0]["type"], "embed")
        self.assertEqual(doc_search[2]["score_by"][0]["fields"], ["chunk_text"])
        sent = str(calls)
        for leaked in ("Warung", "75000", "deadbeef", "Beras"):
            self.assertNotIn(leaked, sent)

    def test_poisoned_verdict_redacted(self):
        poisoned = {"status": "QUARANTINE; merchant=TOKO-RAHASIA-XYZ "
                              "token=sk-secret123abc",
                    "reasons": ["sk-secret123abc", "TOTAL_MISMATCH stated=1",
                                "merchant TOKO-RAHASIA-XYZ"],
                    "parsed": {"merchant": "TOKO-RAHASIA-XYZ",
                               "stated_total": 75000,
                               "items": [{"name": "Beras premium"}]},
                    "fingerprint": "deadbeefcafe"}
        self.assertEqual(sanitize_status(poisoned["status"]), "unknown")
        self.assertEqual(sanitize_status("flag"), "FLAG")
        self.assertEqual(reason_codes(poisoned), ["total_mismatch"])
        text = build_feature_text(poisoned, hour=9)
        calls = []

        def call(base, provider, conn, path, method="GET", body=None, headers=None):
            calls.append((provider, path, body, headers))
            if path.endswith("/documents/upsert"):
                return 200, {"upserted_count": 1}
            if path.endswith("/documents/search"):
                return 200, {"matches": [{"_id": "receipt-x", "_score": 0.9,
                                          "fields": {"status": "FLAG; token=sk-secret123abc",
                                                     "reason_codes": ["sk-secret123abc", "duplicate_receipt"]}}]}
            if path == "inference/embed":
                return 200, {"data": [{"values": [0.1, 0.2]}]}
            if path.endswith("/query"):
                return 200, {"matches": [{"id": "receipt-y", "score": 0.5,
                    "metadata": {"status": "FLAG; token=sk-secret123abc",
                                 "reason_codes": ["sk-secret123abc",
                                                  "duplicate_receipt"]}}]}
            return 200, {}

        code, payload = handle_pinecone_memory_endpoint(
            private=True, owner_ok=True, verdict=poisoned,
            discover=lambda: ("http://gw", {}),
            find_connection=lambda providers, name: "conn-test",
            call=call, environ={}, hour=9)
        self.assertEqual(code, 200)
        self.assertEqual(payload["neighbors"][0]["status"], "unknown")
        self.assertEqual(payload["neighbors"][0]["reason_codes"],
                         ["duplicate_receipt"])
        for leaked in ("TOKO-RAHASIA-XYZ", "sk-secret123abc", "75000",
                       "deadbeef", "Beras"):
            self.assertNotIn(leaked, text)
            self.assertNotIn(leaked, str(calls))
            self.assertNotIn(leaked, str(payload))

    def test_embed_403_local_hashed_fallback(self):
        calls = []

        def call(base, provider, conn, path, method="GET", body=None, headers=None):
            calls.append((provider, path, body, headers))
            if "/documents/" in path:
                return 404, {"error": "documents unavailable"}
            if path == "inference/embed":
                return 403, {"error": "forbidden"}
            if path.endswith("/query"):
                return 200, {"matches": []}
            return 200, {}

        code, payload = handle_pinecone_memory_endpoint(
            private=True, owner_ok=True, verdict=VERDICT,
            discover=lambda: ("http://gw", {}),
            find_connection=lambda providers, name: "conn-test",
            call=call, environ={"CABAI_PINECONE_DIM": "16"}, hour=9)
        self.assertEqual(code, 200)
        self.assertEqual(payload["embed_source"], "local_hashed_fallback")
        self.assertEqual(payload["embed_status"], 403)
        self.assertEqual(payload["api"], "legacy_vectors_fallback")
        self.assertEqual(payload["documents_upsert_status"], 404)
        upsert = [b for _, path, b, _h in calls if path.endswith("/vectors/upsert")][0]
        vector = upsert["vectors"][0]["values"]
        self.assertEqual(len(vector), 16)
        self.assertEqual(vector, local_hashed_vector(
            payload["feature_text"], 16))
        self.assertEqual(upsert["vectors"][0]["metadata"]["status"],
                         "QUARANTINE")
        self.assertEqual(upsert["vectors"][0]["metadata"]["embed_source"],
                         "local_hashed_fallback")
        for leaked in ("Warung", "75000", "deadbeef", "Beras"):
            self.assertNotIn(leaked, str(calls))

    def test_non_dict_verdict_and_parsed_do_not_crash(self):
        def call(base, provider, conn, path, method="GET", body=None, headers=None):
            if path.endswith("/documents/upsert"):
                return 200, {"upserted_count": 1}
            if path.endswith("/documents/search"):
                return 200, {"matches": [{"_id": "receipt-z", "_score": 0.1, "fields": "bukan dict"}]}
            if path == "inference/embed":
                return 200, {"data": [{"values": [0.1, 0.2]}]}
            if path.endswith("/query"):
                return 200, {"matches": [{"id": "receipt-z", "score": 0.1,
                                          "metadata": "bukan dict"}]}
            return 200, {}

        for bad in ("bukan dict", None, 42, ["x"],
                    {"status": "FLAG", "parsed": "bukan dict"},
                    {"status": "FLAG", "parsed": {"items": "bukan list"}},
                    {"status": "FLAG",
                     "parsed": {"items": ["bukan dict", None]}}):
            code, payload = handle_pinecone_memory_endpoint(
                private=True, owner_ok=True, verdict=bad,
                discover=lambda: ("http://gw", {}),
                find_connection=lambda providers, name: "conn-test",
                call=call, environ={}, hour=9)
            self.assertEqual(code, 200, bad)
            self.assertEqual(payload["neighbors"][0]["status"], "unknown")
            self.assertIn("unknown", payload["feature_text"]
                          if not isinstance(bad, dict)
                          else payload["feature_text"] + "unknown")
        self.assertIn("unknown", build_feature_text("bukan dict"))
        self.assertIn("unknown",
                      build_feature_text({"parsed": "bukan dict"}))

    def test_crash_family_amount_matches_hour(self):
        self.assertEqual(amount_band("abc"), "unknown")
        self.assertEqual(amount_band("75000"), "50k_100k")
        self.assertEqual(amount_band(None), "unknown")
        self.assertEqual(amount_band([75000]), "unknown")
        self.assertEqual(amount_band(float("nan")), "unknown")
        self.assertEqual(amount_band(True), "unknown")
        self.assertIn("amount band unknown", build_feature_text(
            {"status": "FLAG", "parsed": {"stated_total": "abc"}}))
        for bad_hour in ("pagi", None, 24, -1, 9.5, True):
            self.assertIn("time unknown",
                          build_feature_text(VERDICT, hour=bad_hour))
        self.assertIn("time morning", build_feature_text(VERDICT, hour=9))

        def make_call(matches):
            def call(base, provider, conn, path, method="GET", body=None, headers=None):
                if "/documents/" in path:
                    return 404, {}
                if path == "inference/embed":
                    return 200, {"data": [{"values": [0.1, 0.2]}]}
                if path.endswith("/query"):
                    return 200, {"matches": matches}
                return 200, {}
            return call

        for bad_matches in (123, {"id": "x"}, "abc", None):
            code, payload = handle_pinecone_memory_endpoint(
                private=True, owner_ok=True, verdict=VERDICT,
                discover=lambda: ("http://gw", {}),
                find_connection=lambda providers, name: "conn-test",
                call=make_call(bad_matches), environ={}, hour="pagi")
            self.assertEqual(code, 200, bad_matches)
            self.assertEqual(payload["neighbors"], [])

    def test_gates(self):
        code, _ = handle_pinecone_memory_endpoint(
            private=False, owner_ok=True, verdict=VERDICT,
            discover=lambda: (None, []),
            find_connection=lambda p, n: None, call=None)
        self.assertEqual(code, 403)
        code, _ = handle_pinecone_memory_endpoint(
            private=True, owner_ok=False, verdict=VERDICT,
            discover=lambda: (None, []),
            find_connection=lambda p, n: None, call=None)
        self.assertEqual(code, 401)
        code, _ = handle_pinecone_memory_endpoint(
            private=True, owner_ok=True, verdict=VERDICT,
            discover=lambda: (None, []),
            find_connection=lambda p, n: None, call=None)
        self.assertEqual(code, 502)


if __name__ == "__main__":
    unittest.main()
