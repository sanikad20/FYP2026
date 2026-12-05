"""
locustfile.py — Locust Load Test for Campus Chat (Week 8 Day 4)

Simulates concurrent campus users authenticating and querying chat,
cache telemetry, and campus map endpoints.

Run with Locust:
  locust -f locustfile.py --host=http://127.0.0.1:5000
Headless example (20 users, 30s):
  locust -f locustfile.py --host=http://127.0.0.1:5000 --headless -u 20 -r 5 -t 30s
"""

import random
import uuid
from locust import HttpUser, task, between


SAMPLE_QUERIES = [
    "what is the email of director?",
    "director email id?",
    "where is the canteen?",
    "how to go from quadrangle to library",
    "what is the attendance policy at VJTI?",
    "what are the hostel rules for Block C?",
    "show me the academic calendar",
    "faculty in computer department",
]


class CampusChatUser(HttpUser):
    wait_time = between(0.5, 2.0)

    def on_start(self):
        self.username = f"locust_{uuid.uuid4().hex[:8]}"
        self.password = "LoadTest123!"
        self.session_id = f"locust_sess_{self.username}"

        self.client.post(
            "/api/auth/register",
            json={
                "username": self.username,
                "password": self.password,
                "role": "student",
                "email": f"{self.username}@vjti.ac.in",
            },
            name="/api/auth/register",
        )
        self.client.post(
            "/api/auth/login",
            json={"username": self.username, "password": self.password},
            name="/api/auth/login",
        )

    @task(5)
    def ask_chat(self):
        query = random.choice(SAMPLE_QUERIES)
        self.client.post(
            "/api/chat",
            json={"message": query, "session_id": self.session_id},
            name="/api/chat",
        )

    @task(2)
    def list_campus_locations(self):
        self.client.get("/api/campus/locations", name="/api/campus/locations")

    @task(1)
    def check_cache_stats(self):
        self.client.get("/api/cache/stats", name="/api/cache/stats")

    @task(1)
    def health_check(self):
        self.client.get("/api/health", name="/api/health")
