# Week 8 Evaluation Report — Benchmarks, Load Testing & Hallucination Audit

> **Project:** Campus Chat  
> **Milestone:** Week 8 Deliverables (Controlled Comparison, Load Test, Hallucination Evaluation)  
> **Environment Note:** Evaluated locally against PostgreSQL 18.6, ChromaDB, and `all-MiniLM-L6-v2` embeddings; Redis and Ollama were offline during these runs (in-memory CacheMind backend; simulated `1200 ms` LLM miss latency in `benchmark_week8.py`).

---

## 1. Days 1–3: Controlled Cache Comparison (`benchmark_week8.py`)

Executed the identical 40-query campus workload (exact repeats, natural paraphrases, and burst queries) at capacity `6` with simulated `1200.0 ms` LLM miss latency (`python benchmark_week8.py`, also exposed via `/api/cache/benchmark`):

| Policy | Hits | Misses | Hit Rate | DB/LLM Calls | Avg E2E Latency (ms) | Evictions |
|---|---:|---:|---:|---:|---:|---:|
| **Plain LRU (Exact)** | 4 | 36 | 10.00% | 36 | 1080.00 | 30 |
| **Plain LFU (Exact)** | 9 | 31 | 22.50% | 31 | 930.00 | 25 |
| **Semantic LRU** | 15 | 25 | 37.50% | 25 | 763.50 | 19 |
| **CacheMind (Semantic + Scored + Smart TTL)** | **23** | **17** | **57.50%** | **17** | **529.00** | **11** |

### Key Gains
- **Hit Rate Gain:** `+47.50` percentage points over Plain LRU; `+35.00` percentage points over Plain LFU; `+20.00` percentage points over Semantic LRU.
- **LLM Calls Saved:** `19` fewer LLM calls than Plain LRU; `14` fewer than Plain LFU.
- **Average Latency Speedup:** `2.04x` faster than Plain LRU; `1.76x` faster than Plain LFU.

---

## 2. Day 4: Concurrent Load Test (`run_load_test.py` & `locustfile.py`)

Measured response-time degradation across `1`, `5`, `10`, and `20` concurrent users (`4` requests per user) against the Flask backend (`python run_load_test.py`):

| Concurrent Users | Total Requests | OK | Errors | Throughput (RPS) | Avg (ms) | p50 (ms) | p95 (ms) | Max (ms) |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 4 | 4 | 0 | 6.03 | 165.53 | 168.57 | 251.93 | 254.57 |
| 5 | 20 | 20 | 0 | 2.90 | 1178.27 | 152.42 | 4519.36 | 4554.06 |
| 10 | 40 | 40 | 0 | 31.20 | 296.83 | 254.24 | 498.24 | 611.61 |
| 20 | 80 | 80 | 0 | 27.40 | 679.37 | 623.36 | 1096.12 | 1398.00 |

- Zero HTTP errors across all `144` concurrent requests.
- Cold RAG misses during the 5-user wave warmed CacheMind, enabling `31.20 RPS` at 10 users (`p50 = 254.24 ms`) before thread contention increased `p50` to `623.36 ms` at 20 users.
- A Locust definition is also provided in [locustfile.py](locustfile.py).

---

## 3. Day 5: Hallucination-Reduction Accuracy Audit (`eval_hallucination.py`)

Evaluated `EvidenceVerifier` (deterministic grounding mode) across `N = 20` labeled campus QA samples (`10` faithfully grounded + `10` fabricated/unsupported):

- **Accuracy:** `100.0%` (`10` True Positives, `10` True Negatives, `0` False Positives, `0` False Negatives)
- **Hallucination Precision:** `100.0%`
- **Hallucination Recall:** `100.0%`
- **F1 Score:** `1.0`

*(Note: Once Ollama is online, run `eval_hallucination.py` and end-to-end `/api/chat` again with `llama3.2:1b` + `llama3` active to validate live LLM-generated responses as well.)*
