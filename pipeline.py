"""Expense processing pipeline.

Usage:
    python pipeline.py            # process all claims
    python pipeline.py --limit 3  # process only the first 3 claims (for testing)
"""

import argparse
import csv
import re
from collections import defaultdict
from pathlib import Path

from dotenv import load_dotenv
from pypdf import PdfReader

from llm import GeminiExtractor
from rules import MANUAL_REVIEW, Decision, decide, duplicate_key

CLAIMS_FILE = Path("data/claims.csv")
DOCUMENTS_DIR = Path("data/documents")
POLICY_FILE = Path("policy.md")
RESULTS_FILE = Path("results.csv")


def load_claims(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def read_pdf_text(path: Path) -> str:
    reader = PdfReader(path)
    text = "\n".join(page.extract_text(extraction_mode="layout") for page in reader.pages)
    return re.sub(r"\n\s*\n+", "\n", text).strip()  # drop empty lines


def find_duplicates(extracted: dict) -> dict[str, list[str]]:
    """Maps each claim id to the other claim ids that use the same document."""
    by_document = defaultdict(list)
    for claim_id, info in extracted.items():
        by_document[duplicate_key(info)].append(claim_id)

    duplicates = {}
    for claim_ids in by_document.values():
        for claim_id in claim_ids:
            duplicates[claim_id] = [c for c in claim_ids if c != claim_id]
    return duplicates


def save_results(path: Path, rows: list[dict]):
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["id", "category", "amount_eur", "decision", "reasoning"])
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description="Process expense claims with AI.")
    parser.add_argument("--limit", type=int, help="process only the first N claims")
    args = parser.parse_args()

    load_dotenv()
    claims = load_claims(CLAIMS_FILE)[: args.limit]
    extractor = GeminiExtractor(POLICY_FILE.read_text(encoding="utf-8"))

    # Step 1: AI extracts facts from every document
    extracted = {}
    failed = {}
    for i, claim in enumerate(claims, start=1):
        print(f"[{i}/{len(claims)}] claim {claim['id']}: {claim['document']}")
        try:
            text = read_pdf_text(DOCUMENTS_DIR / claim["document"])
            extracted[claim["id"]] = extractor.extract(claim, text)
        except Exception as e:  # one bad document must not stop the whole run
            print(f"  Failed: {e}")
            failed[claim["id"]] = str(e)

    # Step 2: rules decide, using information across all claims (duplicates)
    duplicates = find_duplicates(extracted)
    rows = []
    for claim in claims:
        claim_id = claim["id"]
        if claim_id in failed:
            decision = Decision("other", float(claim["amount_eur"]), MANUAL_REVIEW,
                                "The document could not be processed automatically. "
                                "Reviewer should check the claim by hand.")
        else:
            decision = decide(claim, extracted[claim_id], duplicates[claim_id])
        rows.append({
            "id": claim_id,
            "category": decision.category,
            "amount_eur": f"{decision.amount_eur:.2f}",
            "decision": decision.decision,
            "reasoning": decision.reasoning,
        })

    save_results(RESULTS_FILE, rows)
    counts = defaultdict(int)
    for row in rows:
        counts[row["decision"]] += 1
    print(f"\nSaved {len(rows)} results to {RESULTS_FILE}: {dict(counts)}")


if __name__ == "__main__":
    main()
