"""
evidence_verifier.py — Evidence Verification & Hallucination Reduction (Week 5)

Performs post-generation verification of LLM answers against retrieved RAG chunks
or SQL query results before returning them to the user:
1. Deterministic Claim & Entity Grounding:
   - Extracts content claims, numbers, percentages, years, and emails from the answer.
   - Verifies numeric/entity facts appear verbatim in the retrieved evidence.
   - Computes meaningful token-overlap support score per sentence.
2. Optional Secondary Smaller-LLM Check:
   - Uses a fast smaller model (e.g. llama3.2:1b) to verify entailment/support
     against the retrieved evidence, with transparent fallback when Ollama is offline.
3. Flag or Reject Unsupported Answers:
   - Returns structured verification metadata (`status`: 'verified' | 'flagged' | 'rejected').
   - Optionally replaces critically unsupported answers with a safe grounded fallback.
"""

import os
import re
import json
import threading
from typing import Dict, Any, List, Optional


_STOPWORDS = {
    "the", "a", "an", "and", "or", "but", "if", "then", "else", "when", "where",
    "who", "what", "which", "whom", "whose", "why", "how", "is", "are", "was",
    "were", "be", "been", "being", "have", "has", "had", "do", "does", "did",
    "will", "would", "shall", "should", "can", "could", "may", "might", "must",
    "for", "from", "into", "onto", "of", "in", "on", "at", "by", "to", "with",
    "about", "above", "below", "between", "through", "during", "before", "after",
    "under", "over", "again", "further", "here", "there", "all", "any", "both",
    "each", "few", "more", "most", "other", "some", "such", "no", "nor", "not",
    "only", "own", "same", "so", "than", "too", "very", "just", "also", "this",
    "that", "these", "those", "it", "its", "they", "their", "them", "we", "our",
    "you", "your", "he", "she", "his", "her", "as", "per", "vjti", "campus",
    "student", "students", "college", "institute", "information", "retrieved",
    "official", "source", "document", "documents", "database", "based",
}

_ABSTENTION_PHRASES = (
    "couldn't find",
    "could not find",
    "not available in",
    "no matching records",
    "not mentioned in",
    "not provided in",
    "cannot verify",
    "unable to verify",
    "does not contain",
    "do not have information",
)

VERIFIER_SYSTEM_PROMPT = """You are a strict factual evidence verifier for a university assistant.
Compare the DRAFT ANSWER against the RETRIEVED EVIDENCE only.
Do NOT use outside knowledge.
Respond with ONE JSON object and nothing else:
{"supported": true or false, "unsupported_claims": ["short list of unsupported claims if any"], "confidence": 0.0 to 1.0}"""


def _normalize_number_token(num_str: str) -> str:
    """Normalize numeric tokens (e.g. '35,000' -> '35000', '75%' -> '75')."""
    cleaned = num_str.replace(",", "").strip()
    if cleaned.endswith("%"):
        cleaned = cleaned[:-1].strip()
    if "." in cleaned:
        cleaned = cleaned.rstrip("0").rstrip(".")
    return cleaned


def _extract_numbers(text: str) -> List[str]:
    """Extract numeric tokens (integers, decimals, percentages) from text."""
    raw = re.findall(r"\b\d[\d,]*(?:\.\d+)?%?", text or "")
    normalized = []
    for token in raw:
        norm = _normalize_number_token(token)
        if norm:
            normalized.append(norm)
    return list(dict.fromkeys(normalized))


def _extract_emails(text: str) -> List[str]:
    """Extract email addresses from text."""
    return list(dict.fromkeys(
        m.lower() for m in re.findall(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", text or "")
    ))


def _tokenize_content(text: str) -> List[str]:
    """Extract meaningful lowercase content tokens excluding stopwords."""
    words = re.findall(r"[a-z0-9]{3,}", (text or "").lower())
    return [w for w in words if w not in _STOPWORDS]


def _split_claims(answer: str) -> List[str]:
    """Split answer into candidate factual sentences, stripping citation boilerplate."""
    cleaned = re.sub(r"\[OFFICIAL SOURCE:[^\]]*\]", "", answer or "", flags=re.IGNORECASE)
    cleaned = re.sub(r"Source:\s*[^\n]+", "", cleaned, flags=re.IGNORECASE)
    parts = re.split(r"(?<=[.!?])\s+|\n+", cleaned.strip())
    return [p.strip() for p in parts if len(p.strip()) >= 12]


class EvidenceVerifier:
    """
    Post-generation evidence verification layer to reduce hallucinations.
    Combines fast deterministic grounding (overlap + numeric/email checks)
    with an optional secondary small-LLM check.
    """

    def __init__(
        self,
        verifier_llm=None,
        min_support_score: Optional[float] = None,
        reject_threshold: Optional[float] = None,
        strict_reject: Optional[bool] = None,
        use_llm_verifier: Optional[bool] = None,
    ):
        self.verifier_llm = verifier_llm
        self.min_support_score = float(
            min_support_score
            if min_support_score is not None
            else os.environ.get("HALLUCINATION_MIN_SUPPORT_SCORE", 0.40)
        )
        self.reject_threshold = float(
            reject_threshold
            if reject_threshold is not None
            else os.environ.get("HALLUCINATION_REJECT_THRESHOLD", 0.20)
        )
        env_strict = os.environ.get("HALLUCINATION_STRICT_REJECT", "false").lower() in ("true", "1", "yes")
        self.strict_reject = env_strict if strict_reject is None else bool(strict_reject)

        env_use_llm = os.environ.get("HALLUCINATION_LLM_CHECK", "false").lower() in ("true", "1", "yes")
        self.use_llm_verifier = env_use_llm if use_llm_verifier is None else bool(use_llm_verifier)

        self._lock = threading.Lock()
        self.metrics = {
            "total_checks": 0,
            "verified": 0,
            "flagged": 0,
            "rejected": 0,
            "abstentions": 0,
            "llm_checks": 0,
            "deterministic_fallbacks": 0,
        }

    def verify(
        self,
        query: str,
        answer: str,
        evidence_text: str,
        source_type: str = "pdf",
    ) -> Dict[str, Any]:
        """
        Verify `answer` against `evidence_text`.

        Returns a dict:
          {
            "status": "verified" | "flagged" | "rejected",
            "supported": bool,
            "support_score": float (0.0 - 1.0),
            "unsupported_claims": list[str],
            "ungrounded_numbers": list[str],
            "ungrounded_emails": list[str],
            "method": "deterministic" | "llm+deterministic" | "abstention",
            "final_answer": str,
            "warning": str | None,
          }
        """
        answer_str = (answer or "").strip()
        evidence_str = (evidence_text or "").strip()

        # Safe abstentions should not be penalized as hallucinations
        lower_ans = answer_str.lower()
        if any(phrase in lower_ans for phrase in _ABSTENTION_PHRASES):
            with self._lock:
                self.metrics["total_checks"] += 1
                self.metrics["verified"] += 1
                self.metrics["abstentions"] += 1
            return {
                "status": "verified",
                "supported": True,
                "support_score": 1.0,
                "unsupported_claims": [],
                "ungrounded_numbers": [],
                "ungrounded_emails": [],
                "method": "abstention",
                "final_answer": answer_str,
                "warning": None,
            }

        # Empty evidence when the answer makes claims -> ungrounded
        if not evidence_str or "No matching records" in evidence_str:
            unsupported = _split_claims(answer_str) or [answer_str]
            return self._finalize_result(
                answer_str=answer_str,
                evidence_str=evidence_str,
                support_score=0.0,
                unsupported_claims=unsupported[:3],
                ungrounded_numbers=_extract_numbers(answer_str),
                ungrounded_emails=_extract_emails(answer_str),
                method="deterministic",
                force_unsupported=True,
            )

        # 1. Deterministic grounding check
        det = self._deterministic_grounding_check(answer_str, evidence_str)

        # 2. Optional secondary LLM verification
        llm_res = None
        method = "deterministic"
        if self.use_llm_verifier and self.verifier_llm is not None:
            llm_res = self._llm_verification_check(query, answer_str, evidence_str)
            if llm_res is not None:
                method = "llm+deterministic"
                with self._lock:
                    self.metrics["llm_checks"] += 1
            else:
                with self._lock:
                    self.metrics["deterministic_fallbacks"] += 1
        else:
            with self._lock:
                self.metrics["deterministic_fallbacks"] += 1

        support_score = det["support_score"]
        unsupported_claims = list(det["unsupported_claims"])
        force_unsupported = False

        if llm_res is not None:
            llm_conf = float(llm_res.get("confidence", 0.5))
            # Blend deterministic overlap and small-LLM confidence
            support_score = round((0.6 * det["support_score"]) + (0.4 * llm_conf), 4)
            if llm_res.get("supported") is False:
                force_unsupported = True
                for c in llm_res.get("unsupported_claims", []):
                    if c and c not in unsupported_claims:
                        unsupported_claims.append(str(c))

        return self._finalize_result(
            answer_str=answer_str,
            evidence_str=evidence_str,
            support_score=support_score,
            unsupported_claims=unsupported_claims,
            ungrounded_numbers=det["ungrounded_numbers"],
            ungrounded_emails=det["ungrounded_emails"],
            method=method,
            force_unsupported=force_unsupported,
            source_type=source_type,
        )

    def _deterministic_grounding_check(self, answer: str, evidence: str) -> Dict[str, Any]:
        """Compute token overlap + numeric/email grounding against evidence."""
        evidence_tokens = set(_tokenize_content(evidence))
        evidence_numbers = set(_extract_numbers(evidence))
        evidence_emails = set(_extract_emails(evidence))

        ans_numbers = _extract_numbers(answer)
        ans_emails = _extract_emails(answer)

        # Ignore trivial step/list numbering (1, 2, 3) unless it's a single-number answer
        ungrounded_numbers = [
            n for n in ans_numbers
            if n not in evidence_numbers and (len(ans_numbers) == 1 or len(n) >= 2 or float(n) > 10)
        ]
        ungrounded_emails = [e for e in ans_emails if e not in evidence_emails]

        claims = _split_claims(answer)
        if not claims:
            ans_tokens = _tokenize_content(answer)
            overlap = (
                sum(1 for t in ans_tokens if t in evidence_tokens) / len(ans_tokens)
                if ans_tokens
                else 1.0
            )
            sentence_scores = [overlap]
            unsupported_claims = []
        else:
            sentence_scores = []
            unsupported_claims = []
            for claim in claims:
                c_tokens = _tokenize_content(claim)
                if not c_tokens:
                    continue
                matched = sum(1 for t in c_tokens if t in evidence_tokens)
                ratio = matched / len(c_tokens)
                sentence_scores.append(ratio)
                if ratio < self.min_support_score:
                    unsupported_claims.append(claim)

        base_overlap = (
            sum(sentence_scores) / len(sentence_scores)
            if sentence_scores
            else 0.0
        )

        # Penalize ungrounded numbers or emails strongly
        penalty = (0.35 * len(ungrounded_numbers)) + (0.40 * len(ungrounded_emails))
        final_score = max(0.0, min(1.0, base_overlap - penalty))

        if ungrounded_numbers:
            unsupported_claims.append(
                f"Ungrounded numeric value(s): {', '.join(ungrounded_numbers)}"
            )
        if ungrounded_emails:
            unsupported_claims.append(
                f"Ungrounded email(s): {', '.join(ungrounded_emails)}"
            )

        return {
            "support_score": round(final_score, 4),
            "unsupported_claims": unsupported_claims,
            "ungrounded_numbers": ungrounded_numbers,
            "ungrounded_emails": ungrounded_emails,
        }

    def _llm_verification_check(
        self, query: str, answer: str, evidence: str
    ) -> Optional[Dict[str, Any]]:
        """Run optional secondary LLM check using smaller model; return None if unavailable."""
        try:
            from langchain_core.messages import SystemMessage, HumanMessage

            prompt = (
                f"USER QUESTION: {query}\n\n"
                f"RETRIEVED EVIDENCE:\n{evidence[:3000]}\n\n"
                f"DRAFT ANSWER:\n{answer[:1500]}\n\n"
                f"Verify whether all factual claims in DRAFT ANSWER appear in RETRIEVED EVIDENCE."
            )
            resp = self.verifier_llm.invoke([
                SystemMessage(content=VERIFIER_SYSTEM_PROMPT),
                HumanMessage(content=prompt),
            ])
            raw = (resp.content or "").strip()
            match = re.search(r"\{[\s\S]*\}", raw)
            if not match:
                return None
            parsed = json.loads(match.group(0))
            if "supported" in parsed:
                return parsed
        except Exception:
            return None
        return None

    def _finalize_result(
        self,
        answer_str: str,
        evidence_str: str,
        support_score: float,
        unsupported_claims: List[str],
        ungrounded_numbers: List[str],
        ungrounded_emails: List[str],
        method: str,
        force_unsupported: bool = False,
        source_type: str = "pdf",
    ) -> Dict[str, Any]:
        """Determine verified/flagged/rejected status and construct output."""
        has_entity_mismatch = bool(ungrounded_numbers or ungrounded_emails)
        is_supported = (
            not force_unsupported
            and not has_entity_mismatch
            and support_score >= self.min_support_score
        )

        if is_supported:
            status = "verified"
            warning = None
            final_answer = answer_str
            with self._lock:
                self.metrics["total_checks"] += 1
                self.metrics["verified"] += 1
        elif self.strict_reject or support_score < self.reject_threshold:
            status = "rejected"
            warning = (
                "This draft response could not be sufficiently verified against "
                "official campus records and was withheld to prevent misinformation."
            )
            source_hint = "campus database" if source_type == "sql" else "retrieved campus documents"
            final_answer = (
                f"I could not verify a reliable answer for that from the {source_hint}. "
                "Please check the official VJTI notice/document or rephrase your question."
            )
            with self._lock:
                self.metrics["total_checks"] += 1
                self.metrics["rejected"] += 1
        else:
            status = "flagged"
            warning = (
                "Verification notice: some details in this answer could not be "
                "fully confirmed in the retrieved source text. Please verify against the official document."
            )
            final_answer = f"{answer_str}\n\n[Note: {warning}]"
            with self._lock:
                self.metrics["total_checks"] += 1
                self.metrics["flagged"] += 1

        return {
            "status": status,
            "supported": is_supported,
            "support_score": round(support_score, 4),
            "unsupported_claims": unsupported_claims,
            "ungrounded_numbers": ungrounded_numbers,
            "ungrounded_emails": ungrounded_emails,
            "method": method,
            "final_answer": final_answer,
            "warning": warning,
        }

    def get_stats(self) -> Dict[str, Any]:
        """Return verification telemetry metrics."""
        with self._lock:
            total = self.metrics["total_checks"]
            flagged_or_rejected = self.metrics["flagged"] + self.metrics["rejected"]
            return {
                **self.metrics,
                "min_support_score": self.min_support_score,
                "reject_threshold": self.reject_threshold,
                "strict_reject": self.strict_reject,
                "flag_rate_percent": round((flagged_or_rejected / total * 100.0), 2) if total > 0 else 0.0,
            }
