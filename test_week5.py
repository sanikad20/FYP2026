#!/usr/bin/env python3
"""
test_week5.py — Comprehensive Test Suite for Week 5 (Versioning + Hallucination Reduction)

Tests Week 5 Checkpoints from the 2-Month Completion Plan:
  [Day 1–2] Document Versioning: when v2 supersedes v1, v1 is marked inactive and
            no longer surfaces in RAG retrieval (pdf_search).
  [Day 3–5] Evidence Verification: grounded answers pass as 'verified'; deliberately
            unsupported/hallucinated answers get 'flagged' or 'rejected'.
  [API]     /api/verification/stats and end-to-end /api/chat verification payload.
"""

import os
import sys
import time
import tempfile
import unittest

if sys.platform == "win32":
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        if hasattr(sys.stderr, "reconfigure"):
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

os.environ.setdefault("USE_TF", "0")
os.environ.setdefault("USE_TORCH", "1")
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

import fitz  # PyMuPDF
from evidence_verifier import EvidenceVerifier
from backend_api_original import (
    app,
    get_db_connection,
    vector_db,
    pdf_search,
    document_manager_w4,
    ingestion_pipeline_w4,
    evidence_verifier,
)


def _make_pdf_bytes(text: str) -> str:
    """Create a temporary PDF with given text and return its path."""
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
        path = tmp.name
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((50, 72), text, fontsize=12)
    doc.save(path)
    doc.close()
    return path


class TestWeek5Implementation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.created_doc_ids = []
        cls.client = app.test_client()

    @classmethod
    def tearDownClass(cls):
        # Clean up test documents from ChromaDB and PostgreSQL
        for doc_id in cls.created_doc_ids:
            try:
                records = vector_db._collection.get(where={"document_id": doc_id})
                if records and records.get("ids"):
                    vector_db._collection.delete(ids=records["ids"])
            except Exception:
                pass
            try:
                conn = get_db_connection()
                cur = conn.cursor()
                cur.execute("DELETE FROM documents WHERE id = %s;", (doc_id,))
                conn.commit()
                cur.close()
                conn.close()
            except Exception:
                pass

    # ── Day 1–2: Versioning & Outdated Document Suppression ───────────────────

    def test_01_superseded_document_version_does_not_surface(self):
        """Checkpoint: when v2 supersedes v1, outdated v1 no longer surfaces in pdf_search()."""
        marker = f"W5TEST{int(time.time())}"
        v1_text = (
            f"{marker} VJTI Exam Late Fee Policy Version 1.\n"
            f"Under regulation {marker}, the exam late fee is Rs. 9911 per course."
        )
        v2_text = (
            f"{marker} VJTI Exam Late Fee Policy Version 2.\n"
            f"Under updated regulation {marker}, the exam late fee is Rs. 9922 per course."
        )

        p1 = _make_pdf_bytes(v1_text)
        p2 = _make_pdf_bytes(v2_text)
        try:
            # 1. Ingest v1 and approve it
            r1 = ingestion_pipeline_w4.process_file(
                filepath=p1,
                title=f"Week5 Policy {marker}",
                upload_source="test_runner",
                uploaded_by="week5_test",
                auto_approve=True,
            )
            doc_id = r1["document_id"]
            self.created_doc_ids.append(doc_id)

            res_before = pdf_search(f"{marker} exam late fee")
            self.assertIn("9911", res_before, "v1 should surface while active")

            # 2. Ingest v2 replacing doc_id and promote via approve_document
            r2 = ingestion_pipeline_w4.process_file(
                filepath=p2,
                title=f"Week5 Policy {marker}",
                upload_source="test_runner",
                uploaded_by="week5_test",
                auto_approve=False,
                replace_doc_id=doc_id,
            )
            self.assertEqual(r2["version_number"], 2)

            approval_res = document_manager_w4.approve_document(
                document_id=doc_id,
                approved_by="week5_admin",
                version_id=r2["version_id"],
            )
            self.assertTrue(approval_res["is_active"])
            self.assertEqual(approval_res["version_number"], 2)

            # 3. Verify PostgreSQL flags v1 inactive and v2 active
            conn = get_db_connection()
            cur = conn.cursor()
            cur.execute(
                "SELECT version_number, is_active FROM document_versions WHERE document_id = %s ORDER BY version_number ASC;",
                (doc_id,),
            )
            rows = cur.fetchall()
            cur.close()
            conn.close()
            self.assertEqual(rows, [(1, False), (2, True)])

            # 4. Verify RAG retrieval returns v2 and excludes outdated v1
            res_after = pdf_search(f"{marker} exam late fee")
            self.assertIn("9922", res_after, "Active v2 must surface in retrieval")
            self.assertNotIn("9911", res_after, "Outdated v1 must NOT surface after supersession")
        finally:
            for p in (p1, p2):
                if os.path.exists(p):
                    os.remove(p)

    # ── Day 3–5: Evidence Verification & Hallucination Reduction ──────────────

    def test_02_grounded_answer_passes_verification(self):
        """Grounded answer matching retrieved chunks is marked verified."""
        verifier = EvidenceVerifier(verifier_llm=None, use_llm_verifier=False)
        evidence = (
            "[OFFICIAL SOURCE: Attendance Policy.pdf]\n"
            "Every student is expected to maintain a minimum of 75% attendance "
            "in lectures, tutorials, and practical sessions."
        )
        answer = (
            "Students at VJTI must maintain at least 75% attendance across "
            "lectures, tutorials, and practical sessions [OFFICIAL SOURCE: Attendance Policy.pdf]."
        )
        verdict = verifier.verify("What is the attendance rule?", answer, evidence)
        self.assertTrue(verdict["supported"])
        self.assertEqual(verdict["status"], "verified")
        self.assertGreaterEqual(verdict["support_score"], 0.40)

    def test_03_unsupported_hallucinated_answer_is_flagged_or_rejected(self):
        """Checkpoint: deliberately unsupported answer gets flagged/rejected."""
        verifier = EvidenceVerifier(
            verifier_llm=None,
            use_llm_verifier=False,
            strict_reject=False,
        )
        evidence = (
            "[OFFICIAL SOURCE: Hostel_Block_C.pdf]\n"
            "Block C is for first-year B.Tech students with 4 students per room and ground floor mess."
        )
        hallucinated = (
            "Block C has an Olympic swimming pool, private air-conditioned single rooms "
            "costing Rs. 125000 per semester, and bookings go to fakehostel@example.com."
        )
        verdict = verifier.verify("What facilities are in Block C?", hallucinated, evidence)
        self.assertFalse(verdict["supported"])
        self.assertIn(verdict["status"], ("flagged", "rejected"))
        self.assertTrue(len(verdict["ungrounded_numbers"]) > 0 or len(verdict["ungrounded_emails"]) > 0)
        self.assertTrue(len(verdict["unsupported_claims"]) > 0)

    def test_04_strict_reject_withholds_hallucinated_text(self):
        """When strict_reject=True, unsupported answers are replaced with a safe refusal."""
        verifier = EvidenceVerifier(
            verifier_llm=None,
            use_llm_verifier=False,
            strict_reject=True,
        )
        evidence = "[OFFICIAL SOURCE: Calendar.pdf]\nOdd semester classes begin in July."
        hallucinated = "The campus shuttle bus runs every 15 minutes from Dadar station."
        verdict = verifier.verify("Shuttle timing?", hallucinated, evidence)
        self.assertEqual(verdict["status"], "rejected")
        self.assertFalse(verdict["supported"])
        self.assertIn("could not verify", verdict["final_answer"].lower())

    def test_05_safe_abstention_is_allowed(self):
        """Explicit abstention when records are missing should not be flagged as hallucination."""
        verifier = EvidenceVerifier(verifier_llm=None, use_llm_verifier=False)
        verdict = verifier.verify(
            "What is the space program fee?",
            "I couldn't find that information in the database. Please verify the department name.",
            "No matching records found in SQL.",
            source_type="sql",
        )
        self.assertTrue(verdict["supported"])
        self.assertEqual(verdict["status"], "verified")
        self.assertEqual(verdict["method"], "abstention")

    def test_06_verification_stats_and_chat_endpoint_integration(self):
        """Verify /api/verification/stats and /api/chat return verification metadata."""
        self.client.post("/api/auth/register", json={
            "username": "week5_tester",
            "password": "Password123!",
            "role": "student",
            "email": "week5@vjti.ac.in",
        })
        login_res = self.client.post("/api/auth/login", json={
            "username": "week5_tester",
            "password": "Password123!",
        })
        self.assertEqual(login_res.status_code, 200)

        chat_res = self.client.post("/api/chat", json={
            "message": "what is the attendance policy at VJTI?",
            "session_id": "week5_test_session",
        })
        self.assertEqual(chat_res.status_code, 200)
        data = chat_res.get_json()
        self.assertIn("reply", data)
        # On tool-backed RAG responses, verification metadata is attached
        if "verification" in data:
            self.assertIn("status", data["verification"])
            self.assertIn("support_score", data["verification"])

        stats_res = self.client.get("/api/verification/stats")
        self.assertEqual(stats_res.status_code, 200)
        stats_json = stats_res.get_json()
        self.assertEqual(stats_json.get("status"), "ok")
        self.assertIn("total_checks", stats_json.get("verification", {}))


if __name__ == "__main__":
    unittest.main(verbosity=2)
