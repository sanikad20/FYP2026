#!/usr/bin/env python3
"""
run_load_test.py — Concurrent Load & Response-Time Degradation Runner (Week 8 Day 4)

Measures latency degradation (avg, p50, p95, max, throughput req/s, error rate)
across increasing concurrency levels (1, 5, 10, 20 simulated users) against the
real Flask backend server.

Usage:
  python run_load_test.py
"""

import os
import sys
import time
import json
import subprocess
import statistics
from concurrent.futures import ThreadPoolExecutor, as_completed

if sys.platform == "win32":
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import requests

REPO = os.path.dirname(os.path.abspath(__file__))
BASE_URL = os.environ.get("LOAD_TEST_URL", "http://127.0.0.1:5000")

WORKLOAD_QUERIES = [
    "what is the email of director?",
    "director email id?",
    "where is the canteen?",
    "how to go from quadrangle to library",
    "faculty in computer",
    "what is the attendance policy at VJTI?",
]


def _percentile(sorted_vals, pct: float) -> float:
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * (pct / 100.0)
    f = int(k)
    c = min(f + 1, len(sorted_vals) - 1)
    return sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f)


def _prepare_session(worker_idx: int) -> tuple:
    s = requests.Session()
    uname = f"loaduser_{worker_idx}_{int(time.time())}"
    s.post(
        f"{BASE_URL}/api/auth/register",
        json={"username": uname, "password": "Password123!", "role": "student"},
        timeout=30,
    )
    login_r = s.post(
        f"{BASE_URL}/api/auth/login",
        json={"username": uname, "password": "Password123!"},
        timeout=30,
    )
    return (s, uname) if login_r.status_code == 200 else (None, uname)


def _worker_requests(session_pair: tuple, worker_idx: int, requests_per_user: int) -> dict:
    s, uname = session_pair
    if s is None:
        return {"latencies": [], "errors": requests_per_user}

    latencies = []
    errors = 0
    for i in range(requests_per_user):
        q = WORKLOAD_QUERIES[(worker_idx + i) % len(WORKLOAD_QUERIES)]
        t0 = time.perf_counter()
        try:
            r = s.post(
                f"{BASE_URL}/api/chat",
                json={"message": q, "session_id": f"load_sess_{uname}"},
                timeout=30,
            )
            dt_ms = (time.perf_counter() - t0) * 1000.0
            if r.status_code == 200:
                latencies.append(dt_ms)
            else:
                errors += 1
        except Exception:
            errors += 1
    return {"latencies": latencies, "errors": errors}


def run_concurrency_sweep(concurrency_levels=(1, 5, 10, 20), requests_per_user: int = 4) -> list:
    max_users = max(concurrency_levels)
    prepared_sessions = [_prepare_session(i) for i in range(max_users)]

    results = []
    for users in concurrency_levels:
        t_start = time.perf_counter()
        all_latencies = []
        total_errors = 0

        with ThreadPoolExecutor(max_workers=users) as pool:
            futs = [
                pool.submit(_worker_requests, prepared_sessions[i], i, requests_per_user)
                for i in range(users)
            ]
            for fut in as_completed(futs):
                res = fut.result()
                all_latencies.extend(res["latencies"])
                total_errors += res["errors"]

        elapsed_s = max(0.001, time.perf_counter() - t_start)
        all_latencies.sort()
        ok_count = len(all_latencies)
        results.append({
            "concurrent_users": users,
            "total_requests": users * requests_per_user,
            "successful": ok_count,
            "errors": total_errors,
            "throughput_rps": round(ok_count / elapsed_s, 2),
            "avg_ms": round(statistics.mean(all_latencies), 2) if all_latencies else 0.0,
            "p50_ms": round(_percentile(all_latencies, 50), 2),
            "p95_ms": round(_percentile(all_latencies, 95), 2),
            "max_ms": round(max(all_latencies), 2) if all_latencies else 0.0,
        })
    return results


if __name__ == "__main__":
    env = os.environ.copy()
    env["USE_TF"] = "0"
    env["SYNC_ENABLED"] = "false"
    env["HF_HUB_OFFLINE"] = "1"
    env["TRANSFORMERS_OFFLINE"] = "1"

    print("Starting Flask backend for Week 8 load test...")
    proc = subprocess.Popen(
        [sys.executable, "backend_api.py"],
        cwd=REPO,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    try:
        ready = False
        for _ in range(90):
            try:
                if requests.get(f"{BASE_URL}/api/health", timeout=2).status_code == 200:
                    ready = True
                    break
            except Exception:
                pass
            time.sleep(1)

        if not ready:
            print("Backend did not become ready in time.")
            sys.exit(1)

        # Warm up cache once before concurrency sweep
        sweep = run_concurrency_sweep(concurrency_levels=(1, 5, 10, 20), requests_per_user=4)
        print("\n" + "=" * 78)
        print("  WEEK 8 CONCURRENT LOAD TEST RESULTS")
        print("=" * 78)
        hdr = f"{'Users':>6} {'Reqs':>6} {'OK':>5} {'Err':>4} {'RPS':>7} {'Avg(ms)':>10} {'p50(ms)':>10} {'p95(ms)':>10} {'Max(ms)':>10}"
        print(hdr)
        print("-" * len(hdr))
        for row in sweep:
            print(
                f"{row['concurrent_users']:>6} {row['total_requests']:>6} {row['successful']:>5} "
                f"{row['errors']:>4} {row['throughput_rps']:>7.2f} {row['avg_ms']:>10.2f} "
                f"{row['p50_ms']:>10.2f} {row['p95_ms']:>10.2f} {row['max_ms']:>10.2f}"
            )
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
