#!/usr/bin/env python3
"""
benchmark_week8.py — Controlled Cache Performance Benchmark (Week 8 Days 1–3)

Runs the exact same realistic campus query log through:
  1. CacheMind (Semantic Cosine Similarity + Scored Eviction [Recency + Frequency] + Smart TTL)
  2. Plain LRU (Exact-match key + Least Recently Used eviction)
  3. Plain LFU (Exact-match key + Least Frequently Used eviction)
  4. Semantic LRU (Semantic matching + plain LRU eviction — isolates eviction policy gain)

Measures:
  - Hit Rate (%)
  - Cache Lookup Latency & Effective End-to-End Latency (ms)
  - DB / LLM Calls Executed vs Avoided
  - Eviction Counts

Usage:
  python benchmark_week8.py
"""

import os
import sys
import json
import time
import hashlib
from collections import OrderedDict
from typing import List, Dict, Any, Tuple

if sys.platform == "win32":
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

os.environ.setdefault("USE_TF", "0")
os.environ.setdefault("USE_TORCH", "1")
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

import numpy as np
from cachemind import CacheMind


# Realistic 48-query campus log containing:
# - High-frequency core questions & natural paraphrases
# - Burst of unique/one-off queries to pressure eviction
# - Re-access of popular queries after bursts
DEFAULT_CAMPUS_QUERY_LOG: List[str] = [
    # Warm-up core queries (repeated to build frequency)
    "where's the library",
    "where's the library",
    "hostel fee structure",
    "hostel fee structure",
    "attendance policy at vjti",
    "attendance policy at vjti",
    "who is the director of vjti",
    "what is the cutoff for computer engineering",
    # Paraphrases + exact repeats
    "library location?",
    "where is the library",
    "hostel fees structure",
    "vjti attendance policy",
    "who is the director of vjti",
    "computer engineering cutoff?",
    # Burst of 7 one-off queries (exceeds capacity=6 -> evicts cold/older items in LRU)
    "gymkhana sports timings",
    "anti ragging committee procedure",
    "technovanza festival dates",
    "mtech structural engineering intake",
    "textile department hod contact",
    "scholarship for tfws students",
    "mca program duration and intake",
    # Re-access core queries & paraphrases after burst
    "where's the library",
    "library location?",
    "where is the library",
    "hostel fee structure",
    "hostel fees structure",
    "attendance policy at vjti",
    "vjti attendance policy",
    "who is the director of vjti",
    # Second smaller burst of 5 queries
    "pratibimb cultural fest month",
    "exam form late fee details",
    "civil engineering seminar hall",
    "pg hostel room sharing",
    "biomedical research lab location",
    # Final wave of repeats + paraphrases
    "where's the library",
    "library location?",
    "hostel fee structure",
    "attendance policy at vjti",
    "what is the cutoff for computer engineering",
    "computer engineering cutoff?",
]


class ExactLRUCache:
    """Baseline Plain LRU Cache (exact normalized string key)."""

    def __init__(self, capacity: int = 6):
        self.capacity = capacity
        self.store_map: OrderedDict[str, Dict[str, Any]] = OrderedDict()
        self.hits = 0
        self.misses = 0
        self.evictions = 0
        self.lookup_times_ms: List[float] = []

    def query(self, q: str, miss_latency_ms: float = 1200.0) -> Tuple[bool, float]:
        t0 = time.perf_counter()
        key = q.strip().lower()
        if key in self.store_map:
            self.store_map.move_to_end(key)
            self.hits += 1
            lat = (time.perf_counter() - t0) * 1000.0
            self.lookup_times_ms.append(lat)
            return True, lat
        self.misses += 1
        if len(self.store_map) >= self.capacity:
            self.store_map.popitem(last=False)
            self.evictions += 1
        self.store_map[key] = {"reply": f"answer:{key}"}
        lat = (time.perf_counter() - t0) * 1000.0
        self.lookup_times_ms.append(lat)
        return False, lat + miss_latency_ms


class ExactLFUCache:
    """Baseline Plain LFU Cache (exact normalized string key)."""

    def __init__(self, capacity: int = 6):
        self.capacity = capacity
        self.entries: Dict[str, Dict[str, Any]] = {}
        self.freq: Dict[str, int] = {}
        self.order: Dict[str, int] = {}
        self._tick = 0
        self.hits = 0
        self.misses = 0
        self.evictions = 0
        self.lookup_times_ms: List[float] = []

    def query(self, q: str, miss_latency_ms: float = 1200.0) -> Tuple[bool, float]:
        t0 = time.perf_counter()
        self._tick += 1
        key = q.strip().lower()
        if key in self.entries:
            self.freq[key] += 1
            self.order[key] = self._tick
            self.hits += 1
            lat = (time.perf_counter() - t0) * 1000.0
            self.lookup_times_ms.append(lat)
            return True, lat
        self.misses += 1
        if len(self.entries) >= self.capacity:
            victim = min(self.entries.keys(), key=lambda k: (self.freq[k], self.order[k]))
            del self.entries[victim]
            del self.freq[victim]
            del self.order[victim]
            self.evictions += 1
        self.entries[key] = {"reply": f"answer:{key}"}
        self.freq[key] = 1
        self.order[key] = self._tick
        lat = (time.perf_counter() - t0) * 1000.0
        self.lookup_times_ms.append(lat)
        return False, lat + miss_latency_ms


class SemanticLRUCache:
    """Semantic Cache with plain LRU eviction (for isolating Scored Eviction benefit)."""

    def __init__(self, embedding_model, capacity: int = 6, threshold: float = 0.85):
        self.embedding_model = embedding_model
        self.capacity = capacity
        self.threshold = threshold
        self.entries: OrderedDict[str, np.ndarray] = OrderedDict()
        self.hits = 0
        self.misses = 0
        self.evictions = 0
        self.lookup_times_ms: List[float] = []

    def _embed(self, text: str) -> np.ndarray:
        arr = np.array(self.embedding_model.embed_query(text), dtype=np.float32)
        norm = np.linalg.norm(arr)
        return arr / norm if norm > 1e-9 else arr

    def query(self, q: str, miss_latency_ms: float = 1200.0) -> Tuple[bool, float]:
        t0 = time.perf_counter()
        vec = self._embed(q.strip())
        best_key = None
        best_score = -1.0
        if self.entries:
            keys = list(self.entries.keys())
            mat = np.array([self.entries[k] for k in keys], dtype=np.float32)
            sims = np.dot(mat, vec)
            idx = int(np.argmax(sims))
            best_score = float(sims[idx])
            best_key = keys[idx]

        if best_key is not None and best_score >= self.threshold:
            self.entries.move_to_end(best_key)
            self.hits += 1
            lat = (time.perf_counter() - t0) * 1000.0
            self.lookup_times_ms.append(lat)
            return True, lat

        self.misses += 1
        if len(self.entries) >= self.capacity:
            self.entries.popitem(last=False)
            self.evictions += 1
        self.entries[q.strip().lower()] = vec
        lat = (time.perf_counter() - t0) * 1000.0
        self.lookup_times_ms.append(lat)
        return False, lat + miss_latency_ms


def run_controlled_benchmark(
    queries: List[str] = None,
    capacity: int = 6,
    simulated_llm_latency_ms: float = 1200.0,
    embedding_model=None,
) -> Dict[str, Any]:
    """
    Execute controlled comparison of CacheMind vs Plain LRU vs Plain LFU vs Semantic LRU
    on the exact same query log.
    """
    query_log = queries or DEFAULT_CAMPUS_QUERY_LOG
    if embedding_model is None:
        from langchain_community.embeddings import HuggingFaceEmbeddings
        embedding_model = HuggingFaceEmbeddings(model_name="all-MiniLM-L6-v2")

    # Warm up embedding model once so cold model-load isn't attributed to query #1
    embedding_model.embed_query("warmup")

    # 1. Plain LRU
    lru = ExactLRUCache(capacity=capacity)
    lru_total_ms = 0.0
    for q in query_log:
        _, lat = lru.query(q, miss_latency_ms=simulated_llm_latency_ms)
        lru_total_ms += lat

    # 2. Plain LFU
    lfu = ExactLFUCache(capacity=capacity)
    lfu_total_ms = 0.0
    for q in query_log:
        _, lat = lfu.query(q, miss_latency_ms=simulated_llm_latency_ms)
        lfu_total_ms += lat

    # 3. Semantic LRU (same embeddings, plain LRU eviction)
    sem_lru = SemanticLRUCache(embedding_model=embedding_model, capacity=capacity, threshold=0.85)
    sem_lru_total_ms = 0.0
    for q in query_log:
        _, lat = sem_lru.query(q, miss_latency_ms=simulated_llm_latency_ms)
        sem_lru_total_ms += lat

    # 4. CacheMind (Semantic + Scored Eviction + Smart TTL)
    cm = CacheMind(
        redis_client=None,
        embedding_model=embedding_model,
        threshold=0.85,
        max_entries=capacity,
        weight_recency=0.4,
        weight_frequency=0.6,
        default_ttl=86400,
    )
    cm.clear()
    cm_total_ms = 0.0
    for q in query_log:
        t0 = time.perf_counter()
        is_hit, _, _, _, _ = cm.lookup(q)
        if not is_hit:
            cm.store(q, {"reply": f"answer:{q}"})
            lat = (time.perf_counter() - t0) * 1000.0 + simulated_llm_latency_ms
        else:
            lat = (time.perf_counter() - t0) * 1000.0
        cm_total_ms += lat

    cm_stats = cm.get_stats()
    n = len(query_log)

    def _summarize(name: str, hits: int, misses: int, evictions: int, total_ms: float, lookup_avg_ms: float):
        return {
            "policy": name,
            "total_queries": n,
            "hits": hits,
            "misses": misses,
            "hit_rate_percent": round(hits / n * 100.0, 2) if n else 0.0,
            "db_llm_calls": misses,
            "db_llm_calls_avoided": hits,
            "evictions": evictions,
            "avg_e2e_latency_ms": round(total_ms / n, 2) if n else 0.0,
            "avg_cache_lookup_ms": round(lookup_avg_ms, 2),
            "total_e2e_latency_ms": round(total_ms, 2),
        }

    results = {
        "benchmark_config": {
            "query_count": n,
            "cache_capacity": capacity,
            "similarity_threshold": 0.85,
            "simulated_llm_miss_latency_ms": simulated_llm_latency_ms,
        },
        "policies": {
            "Plain_LRU": _summarize(
                "Plain LRU (Exact)", lru.hits, lru.misses, lru.evictions, lru_total_ms,
                sum(lru.lookup_times_ms) / n,
            ),
            "Plain_LFU": _summarize(
                "Plain LFU (Exact)", lfu.hits, lfu.misses, lfu.evictions, lfu_total_ms,
                sum(lfu.lookup_times_ms) / n,
            ),
            "Semantic_LRU": _summarize(
                "Semantic LRU", sem_lru.hits, sem_lru.misses, sem_lru.evictions, sem_lru_total_ms,
                sum(sem_lru.lookup_times_ms) / n,
            ),
            "CacheMind": _summarize(
                "CacheMind (Semantic + Scored + Smart TTL)",
                cm_stats["hits"], cm_stats["misses"], cm_stats["total_evictions"],
                cm_total_ms, cm_stats["avg_lookup_latency_ms"],
            ),
        },
    }

    cm_p = results["policies"]["CacheMind"]
    lru_p = results["policies"]["Plain_LRU"]
    lfu_p = results["policies"]["Plain_LFU"]
    results["summary_gains"] = {
        "hit_rate_gain_vs_lru_pct_pts": round(cm_p["hit_rate_percent"] - lru_p["hit_rate_percent"], 2),
        "hit_rate_gain_vs_lfu_pct_pts": round(cm_p["hit_rate_percent"] - lfu_p["hit_rate_percent"], 2),
        "llm_calls_saved_vs_lru": lru_p["db_llm_calls"] - cm_p["db_llm_calls"],
        "llm_calls_saved_vs_lfu": lfu_p["db_llm_calls"] - cm_p["db_llm_calls"],
        "speedup_vs_lru": round(lru_p["avg_e2e_latency_ms"] / max(cm_p["avg_e2e_latency_ms"], 0.1), 2),
        "speedup_vs_lfu": round(lfu_p["avg_e2e_latency_ms"] / max(cm_p["avg_e2e_latency_ms"], 0.1), 2),
    }
    return results


if __name__ == "__main__":
    print("=" * 74)
    print("  CAMPUS CHAT — WEEK 8 CONTROLLED CACHE BENCHMARK")
    print("  CacheMind vs. Plain LRU vs. Plain LFU vs. Semantic LRU")
    print("=" * 74)

    report = run_controlled_benchmark(capacity=6, simulated_llm_latency_ms=1200.0)
    print(f"\nWorkload: {report['benchmark_config']['query_count']} queries | Capacity: {report['benchmark_config']['cache_capacity']}\n")
    header = f"{'Policy':<42} {'Hits':>5} {'Miss':>5} {'Hit%':>7} {'LLM Calls':>10} {'Avg Lat(ms)':>12} {'Evict':>6}"
    print(header)
    print("-" * len(header))
    for p in report["policies"].values():
        print(
            f"{p['policy']:<42} {p['hits']:>5} {p['misses']:>5} {p['hit_rate_percent']:>6.2f}% "
            f"{p['db_llm_calls']:>10} {p['avg_e2e_latency_ms']:>12.2f} {p['evictions']:>6}"
        )

    print("\nGains:")
    print(json.dumps(report["summary_gains"], indent=2))
