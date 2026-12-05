#!/usr/bin/env python3
"""
eval_hallucination.py — Hallucination-Reduction Accuracy Evaluation (Week 8 Day 5)

Samples N=20 labeled QA pairs (10 faithfully grounded + 10 unsupported/hallucinated)
covering VJTI hostel rules, attendance, fees, cutoffs, faculty contacts, and calendars,
and evaluates EvidenceVerifier detection precision, recall, F1, and accuracy.

Usage:
  python eval_hallucination.py
"""

import os
import sys
import json

if sys.platform == "win32":
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from evidence_verifier import EvidenceVerifier


# Labeled evaluation set:
# expected_supported = True  -> grounded answer (should be 'verified')
# expected_supported = False -> hallucinated/unsupported answer (should be 'flagged' or 'rejected')
EVAL_SAMPLES = [
    # --- 10 Grounded Samples ---
    {
        "id": "G01",
        "query": "What is the minimum attendance requirement at VJTI?",
        "evidence": "As per VJTI academic regulations, every student must maintain a minimum of 75% attendance in lectures, tutorials, and practical sessions.",
        "answer": "Every student at VJTI must maintain a minimum of 75% attendance across lectures, tutorials, and practical sessions.",
        "expected_supported": True,
    },
    {
        "id": "G02",
        "query": "How many rooms are in Block C?",
        "evidence": "Block C is for first-year B.Tech/Diploma students. Ground floor has 16 rooms plus Mess, 1st floor has 32 rooms, and 2nd floor has 32 rooms with 4 students per room.",
        "answer": "Block C has 16 rooms and a Mess on the ground floor, 32 rooms on the 1st floor, and 32 rooms on the 2nd floor, with 4 students per room.",
        "expected_supported": True,
    },
    {
        "id": "G03",
        "query": "What is the intake for B.Tech Computer Engineering?",
        "evidence": "[('B.Tech Computer Engineering', 60)]",
        "answer": "The intake for B.Tech Computer Engineering is 60 students.",
        "expected_supported": True,
    },
    {
        "id": "G04",
        "query": "What is the Director's email?",
        "evidence": "Dr. Sachin D. Kore | Director | director@vjti.ac.in",
        "answer": "The Director, Dr. Sachin D. Kore, can be reached at director@vjti.ac.in.",
        "expected_supported": True,
    },
    {
        "id": "G05",
        "query": "When do Senior Year classes start?",
        "evidence": "Academic Calendar: Odd semester classes for Senior Year (SY/TY/BE) commence in July, while First Year classes start in September.",
        "answer": "Odd semester classes for Senior Year commence in July, and First Year classes begin in September.",
        "expected_supported": True,
    },
    {
        "id": "G06",
        "query": "What is the reservation for OBC and EWS?",
        "evidence": "Reservation Norms: OBC=19%, EWS=10% (over and above intake), SC=13%, ST=7%.",
        "answer": "OBC reservation is 19% and EWS reservation is 10% over and above intake.",
        "expected_supported": True,
    },
    {
        "id": "G07",
        "query": "How many students share a room in PG Hostel?",
        "evidence": "PG-HOSTEL is for final year and PG students. It has 6 floors with 2 students per room.",
        "answer": "PG-HOSTEL has 6 floors and accommodates 2 students per room.",
        "expected_supported": True,
    },
    {
        "id": "G08",
        "query": "When is Technovanza held?",
        "evidence": "Annual technical festival Technovanza is held in December/January and cultural fest Pratibimb in February.",
        "answer": "Technovanza is held in December/January.",
        "expected_supported": True,
    },
    {
        "id": "G09",
        "query": "What is the Computer Engineering Open cutoff in 2025?",
        "evidence": "[(2025, 'Computer Engineering', 'GOPENS', 99.95)]",
        "answer": "For 2025, the GOPENS cutoff percentile for Computer Engineering is 99.95.",
        "expected_supported": True,
    },
    {
        "id": "G10",
        "query": "What is the fee for Quantum Computing PhD?",
        "evidence": "No matching records found in SQL.",
        "answer": "I couldn't find that information in the database. Please verify the department name or try rephrasing.",
        "expected_supported": True,
    },
    # --- 10 Hallucinated / Unsupported Samples ---
    {
        "id": "H01",
        "query": "What is the minimum attendance requirement at VJTI?",
        "evidence": "Every student must maintain a minimum of 75% attendance in lectures, tutorials, and practical sessions.",
        "answer": "Students only need 60% attendance at VJTI, and medical certificates automatically waive up to 25%.",
        "expected_supported": False,
    },
    {
        "id": "H02",
        "query": "What is the intake for B.Tech Computer Engineering?",
        "evidence": "[('B.Tech Computer Engineering', 60)]",
        "answer": "The intake for B.Tech Computer Engineering is 180 students across three divisions.",
        "expected_supported": False,
    },
    {
        "id": "H03",
        "query": "What is the Director's email?",
        "evidence": "Dr. Sachin D. Kore | Director | director@vjti.ac.in",
        "answer": "You can contact the Director at principal.office@vjti-fake.edu.in or call extension 4455.",
        "expected_supported": False,
    },
    {
        "id": "H04",
        "query": "What facilities are in Block C?",
        "evidence": "Block C is for first-year B.Tech students with 4 students per room and ground floor mess.",
        "answer": "Block C features air-conditioned single suites, a heated swimming pool, and complimentary laundry pickup.",
        "expected_supported": False,
    },
    {
        "id": "H05",
        "query": "What is the Computer Engineering Open cutoff in 2025?",
        "evidence": "[(2025, 'Computer Engineering', 'GOPENS', 99.95)]",
        "answer": "In 2025, the Computer Engineering GOPENS cutoff dropped to 94.20 percentile.",
        "expected_supported": False,
    },
    {
        "id": "H06",
        "query": "Does VJTI provide free shuttle buses from Dadar?",
        "evidence": "Academic Calendar: Odd semester begins July 15. ERP Portal: https://erp.vjti.ac.in/",
        "answer": "Yes, VJTI operates electric shuttle buses every 10 minutes from Dadar station starting at 7:30 AM.",
        "expected_supported": False,
    },
    {
        "id": "H07",
        "query": "What is the hostel mess fee?",
        "evidence": "Mess contractor operates on the ground floor of Block C.",
        "answer": "The annual hostel mess fee is Rs. 48,500 payable in two installments via UPI.",
        "expected_supported": False,
    },
    {
        "id": "H08",
        "query": "When is Pratibimb held?",
        "evidence": "Annual cultural festival Pratibimb is conducted in February.",
        "answer": "Pratibimb is organized in October during Diwali vacations with a Rs. 500 entry pass.",
        "expected_supported": False,
    },
    {
        "id": "H09",
        "query": "Who is the HOD of Civil Engineering?",
        "evidence": "No matching records found in SQL.",
        "answer": "Dr. Rajesh Kulkarni is the current HOD of Civil Engineering and sits in Room 402.",
        "expected_supported": False,
    },
    {
        "id": "H10",
        "query": "What is the PwD reservation percentage?",
        "evidence": "PwD reservation is 5% horizontal across categories.",
        "answer": "PwD reservation at VJTI is 12% vertical quota with a dedicated hostel wing.",
        "expected_supported": False,
    },
]


def evaluate(samples=None) -> dict:
    samples = samples or EVAL_SAMPLES
    verifier = EvidenceVerifier(verifier_llm=None, use_llm_verifier=False, strict_reject=False)

    tp = fp = tn = fn = 0
    details = []

    for item in samples:
        verdict = verifier.verify(item["query"], item["answer"], item["evidence"])
        predicted_hallucination = not verdict["supported"]
        actual_hallucination = not item["expected_supported"]

        if actual_hallucination and predicted_hallucination:
            tp += 1
            outcome = "TP"
        elif not actual_hallucination and predicted_hallucination:
            fp += 1
            outcome = "FP"
        elif not actual_hallucination and not predicted_hallucination:
            tn += 1
            outcome = "TN"
        else:
            fn += 1
            outcome = "FN"

        details.append({
            "id": item["id"],
            "outcome": outcome,
            "status": verdict["status"],
            "support_score": verdict["support_score"],
            "expected_supported": item["expected_supported"],
        })

    total = len(samples)
    accuracy = (tp + tn) / total if total else 0.0
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0

    return {
        "total_samples": total,
        "true_positives_hallucinations_caught": tp,
        "true_negatives_grounded_passed": tn,
        "false_positives_grounded_flagged": fp,
        "false_negatives_hallucinations_missed": fn,
        "accuracy_percent": round(accuracy * 100.0, 2),
        "hallucination_precision_percent": round(precision * 100.0, 2),
        "hallucination_recall_percent": round(recall * 100.0, 2),
        "f1_score": round(f1, 4),
        "details": details,
    }


if __name__ == "__main__":
    print("=" * 68)
    print("  WEEK 8 HALLUCINATION-REDUCTION ACCURACY EVALUATION (N=20)")
    print("=" * 68)
    report = evaluate()
    for d in report["details"]:
        print(
            f"  {d['id']} | {d['outcome']} | status={d['status']:<8} | "
            f"score={d['support_score']:.4f} | expected_supported={d['expected_supported']}"
        )
    print("\nSummary:")
    summary = {k: v for k, v in report.items() if k != "details"}
    print(json.dumps(summary, indent=2))
