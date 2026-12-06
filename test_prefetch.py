import sys
import time
import unittest

sys.path.insert(0, r"c:\Users\DIVYA\FYP2026")

from cachemind import CacheMind
from prefetch_engine import PredictivePrefetchEngine, normalize_query
from backend_api_original import app, cachemind, embeddings, prefetch_engine_w4


class TestPredictivePrefetching(unittest.TestCase):
    def setUp(self):
        self.cm = CacheMind(redis_client=None, embedding_model=embeddings, threshold=0.85, max_entries=50)
        self.gen_calls = []

        def fake_gen(q, auth_role="student"):
            self.gen_calls.append((q, auth_role))
            if "fail_me" in q:
                raise RuntimeError("Simulated generator failure")
            return {"reply": f"Prefetched answer for {q}", "role": auth_role}

        self.engine = PredictivePrefetchEngine(
            cachemind_instance=self.cm,
            db_connection_factory=None,
            rag_answer_generator=fake_gen,
            confidence_threshold=0.40,
            max_concurrent=2,
            budget_per_minute=2,
            enabled=True,
        )

    def test_01_transition_and_threshold_prediction(self):
        self.engine.record_user_query("s1", "Query A?")
        self.engine.record_user_query("s1", "Query B!")
        self.assertEqual(self.engine.metrics["total_transitions_recorded"], 1)

        pred = self.engine.predict_next_query("query a")
        self.assertIsNotNone(pred)
        self.assertEqual(pred[0], "query b")
        self.assertGreaterEqual(pred[1], 0.40)

        # Exact 0.8718 confidence (34/39) -> produces prediction
        self.engine._transitions.clear()
        self.engine.record_transition("where is the canteen", "how to go from quadrangle to library")
        for _ in range(33):
            self.engine.record_transition("where is the canteen", "how to go from quadrangle to library")
        for idx in range(5):
            self.engine.record_transition("where is the canteen", f"other query {idx}")
        pred_high = self.engine.predict_next_query("where is the canteen")
        self.assertIsNotNone(pred_high)
        self.assertEqual(pred_high[0], "how to go from quadrangle to library")
        self.assertAlmostEqual(pred_high[1], 34 / 39, places=4)

        # Below 0.40 confidence: 2/6 = 0.3333 < 0.40
        for idx in range(4):
            self.engine.record_transition("query x", f"dest {idx}")
        self.engine.record_transition("query x", "dest 0")
        self.engine.record_transition("query x", "dest 5")
        self.assertIsNone(self.engine.predict_next_query("query x"))

    def test_02_skip_cached_and_normal_hit_vs_prefetch_hit(self):
        self.cm.store("cached target", {"reply": "normal cached"})
        self.engine.record_transition("trigger 1", "cached target")
        self.engine.trigger_prefetch_if_applicable("trigger 1", "s_skip")
        self.assertEqual(self.engine.metrics["prefetches_skipped_cached"], 1)
        self.assertEqual(self.engine.metrics["prefetches_triggered"], 0)

        # Normal cache hit must NOT increment prefetch_hits
        hit, resp, _, lat, _ = self.cm.lookup("cached target")
        self.assertTrue(hit)
        self.engine.notify_cache_hit("cached target", resp, latency_ms=lat)
        self.assertEqual(self.engine.metrics["prefetch_hits"], 0)

    def test_03_background_prefetch_and_verified_hit(self):
        self.engine.record_transition("alpha query", "beta target")
        self.engine.trigger_prefetch_if_applicable("alpha query", "s_bg")
        time.sleep(0.3)

        self.assertEqual(self.engine.metrics["prefetches_triggered"], 1)
        self.assertEqual(self.engine.metrics["prefetches_completed"], 1)

        hit, resp, _, lat, _ = self.cm.lookup("beta target")
        self.assertTrue(hit)
        self.assertTrue(resp.get("_prefetched"))
        self.engine.notify_cache_hit("beta target", resp, latency_ms=lat)
        self.assertEqual(self.engine.metrics["prefetch_hits"], 1)
        self.assertEqual(self.engine.metrics["avoided_llm_calls"], 1)

    def test_04_budget_disabled_and_error_handling(self):
        self.engine.budget_per_minute = 2
        self.engine._minute_prefetch_count = 0
        self.engine.record_transition("t1", "p1")
        self.engine.record_transition("t2", "p2")
        self.engine.record_transition("t3", "p3")
        self.engine.trigger_prefetch_if_applicable("t1", "sb1")
        self.engine.trigger_prefetch_if_applicable("t2", "sb2")
        self.engine.trigger_prefetch_if_applicable("t3", "sb3")
        self.assertEqual(self.engine.metrics["prefetches_skipped_budget"], 1)

        # Disabled engine
        self.engine.enabled = False
        self.assertIsNone(self.engine.trigger_prefetch_if_applicable("t1", "sb_dis"))

        # Background failure updates errors safely
        self.engine.enabled = True
        self.engine._minute_prefetch_count = 0
        self.engine.record_transition("terr", "fail_me")
        self.engine.trigger_prefetch_if_applicable("terr", "s_err")
        time.sleep(0.3)
        self.assertEqual(self.engine.metrics["errors"], 1)

    def test_05_live_canteen_to_quadrangle_library_and_stream_triggers(self):
        client = app.test_client()
        cachemind.clear()

        # Ensure transition exists in predictor
        norm_a = normalize_query("where is the canteen")
        norm_b = normalize_query("how to go from quadrangle to library")
        prefetch_engine_w4.record_transition(norm_a, norm_b)

        before = dict(prefetch_engine_w4.metrics)
        r1 = client.post("/api/chat", json={"message": "where is the canteen"})
        self.assertEqual(r1.status_code, 200)
        for _ in range(20):
            if prefetch_engine_w4.metrics["prefetches_completed"] > before["prefetches_completed"]:
                break
            time.sleep(0.2)
        after = dict(prefetch_engine_w4.metrics)

        self.assertGreater(after["predictions_attempted"], before["predictions_attempted"])
        self.assertGreater(after["predictions_made"], before["predictions_made"])
        self.assertGreater(after["prefetches_triggered"], before["prefetches_triggered"])
        self.assertGreater(after["prefetches_completed"], before["prefetches_completed"])

        # Ask predicted Query B -> served from prefetched cache
        r2 = client.post("/api/chat", json={"message": "how to go from quadrangle to library"})
        self.assertEqual(r2.status_code, 200)
        d2 = r2.get_json()
        self.assertTrue(d2.get("cached"))
        self.assertGreater(prefetch_engine_w4.metrics["prefetch_hits"], before["prefetch_hits"])

        # Also verify /api/chat/stream triggers prediction on early-return campus query
        before_stream = prefetch_engine_w4.metrics["predictions_attempted"]
        r3 = client.post("/api/chat/stream", json={"message": "where is the canteen"})
        self.assertEqual(r3.status_code, 200)
        self.assertGreater(prefetch_engine_w4.metrics["predictions_attempted"], before_stream)


if __name__ == "__main__":
    unittest.main(verbosity=2)
