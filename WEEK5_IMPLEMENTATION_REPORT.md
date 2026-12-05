# Week 5 Implementation Report — Document Versioning & Hallucination Reduction

> **Project:** Campus Chat  
> **Milestone:** Week 5 Checkpoint Completed (Days 1–7)  
> **Status:** Superseded document suppression + post-generation Evidence Verification verified end-to-end.

---

## 1. Deliverables Implemented

### Days 1–2: Document Versioning & Outdated Document Suppression
- Built on the relational versioning schema in `documents` and `document_versions` ([migrations_week4.sql](migrations_week4.sql)) and lifecycle manager [document_manager.py](document_manager.py).
- When `approve_document()` promotes a newer version (`v2`), older versions (`v1`) are deactivated (`is_active = FALSE`) in PostgreSQL and updated in ChromaDB via `_sync_chroma_approval()` (`is_active = False`, `approval_status = "superseded"`).
- `pdf_search()` in [backend_api_original.py](backend_api_original.py) excludes any chunk where `approval_status != "approved"` or `is_active is False`, ensuring outdated policy versions no longer surface.

### Days 3–5: Evidence Verification & Hallucination Reduction
- Created [evidence_verifier.py](evidence_verifier.py) (`EvidenceVerifier`):
  - **Deterministic Claim & Entity Grounding:** Extracts meaningful content tokens, numbers, percentages, and email addresses from the draft answer and checks grounding against the retrieved RAG chunks or SQL output.
  - **Optional Secondary Smaller-LLM Check:** Uses `routing_llm` (`llama3.2:1b`) when Ollama is online (`HALLUCINATION_LLM_CHECK=true`), gracefully falling back to deterministic grounding when Ollama is offline.
  - **Flag or Reject Policy:** Classifies each tool-backed answer as `verified`, `flagged`, or `rejected` (`HALLUCINATION_MIN_SUPPORT_SCORE`, `HALLUCINATION_REJECT_THRESHOLD`, `HALLUCINATION_STRICT_REJECT`). Safe abstentions (e.g., *"I couldn't find..."*) are recognized as `verified` (`method: "abstention"`).
- Wired `_verify_tool_answer()` into both `/api/chat` and `/api/chat/stream` in [backend_api_original.py](backend_api_original.py):
  - Attaches `verification` metadata to API responses.
  - Prevents `rejected` answers from being stored in `CacheMind`.
  - Added `GET /api/verification/stats` and included `evidence_verification` telemetry in `GET /api/admin/status`.

---

## 2. Verification Results (`python test_week5.py`)

| Test | Scope | Result |
|---|---|---|
| `test_01_superseded_document_version_does_not_surface` | Ingest `v1`, verify retrieval, replace & approve `v2`, confirm `v1` marked inactive in DB/ChromaDB and excluded from `pdf_search()` | **PASS** |
| `test_02_grounded_answer_passes_verification` | Grounded RAG answer passes as `verified` | **PASS** |
| `test_03_unsupported_hallucinated_answer_is_flagged_or_rejected` | Fabricated facilities, numbers, and email get caught (`supported=False`) | **PASS** |
| `test_04_strict_reject_withholds_hallucinated_text` | `strict_reject=True` withholds unsupported text with safe refusal | **PASS** |
| `test_05_safe_abstention_is_allowed` | Explicit missing-data abstention passes as `verified` | **PASS** |
| `test_06_verification_stats_and_chat_endpoint_integration` | End-to-end `/api/chat` + `/api/verification/stats` integration | **PASS** |

**Total:** 6 / 6 passed (`Ran 6 tests in 6.522s — OK`).
