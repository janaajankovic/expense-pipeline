"""Expense policy rules. Turns extracted facts into a final decision.

The rules are plain Python so every decision is predictable and easy to explain.
Checks run in order; the first one that applies decides the result.
"""

from collections import defaultdict
from dataclasses import dataclass

from llm import DocumentInfo

MEAL_LIMIT = 30.0
CLIENT_MEAL_LIMIT = 80.0
NIGHT_LIMIT = 120.0
PURCHASE_LIMIT = 200.0  # equipment, software, services

APPROVED = "APPROVED"
REJECTED = "REJECTED"
MANUAL_REVIEW = "MANUAL_REVIEW"


@dataclass
class Decision:
    category: str
    amount_eur: float
    decision: str
    reasoning: str


def main_category(info: DocumentInfo) -> str:
    """The category with the largest total amount across line items."""
    totals = defaultdict(float)
    for item in info.line_items:
        totals[item.category] += item.amount
    if not totals:
        return "other"
    return max(totals, key=lambda c: abs(totals[c]))


def duplicate_key(info: DocumentInfo) -> str:
    """Identifies the same document even if the PDF file name is different."""
    return f"{info.document_number.strip()}|{info.total_amount:.2f}"


def decide(claim: dict, info: DocumentInfo, duplicate_ids: list[str]) -> Decision:
    category = main_category(info)
    amount = round(info.total_amount, 2)
    claimed = float(claim["amount_eur"])

    def result(decision: str, reasoning: str) -> Decision:
        return Decision(category, amount, decision, reasoning)

    # Rule 10: credit notes
    if amount < 0 or info.document_type == "credit_note":
        return result(MANUAL_REVIEW, (
            f"Credit note of {amount:.2f} EUR. Reviewer should check which earlier "
            "expense it refunds and whether that expense was reimbursed."
        ))

    # Rule 9: same document submitted more than once
    if duplicate_ids:
        others = ", ".join(duplicate_ids)
        return result(MANUAL_REVIEW, (
            f"Document {info.document_number} from {info.vendor.strip()} was also submitted "
            f"in claim(s) {others}. Reviewer should check it is not reimbursed twice."
        ))

    # Rule 8: claimed amount must match the document
    if abs(claimed - amount) > 0.01:
        return result(MANUAL_REVIEW, (
            f"Claimed {claimed:.2f} EUR but the document shows {amount:.2f} EUR. "
            "Reviewer should check the correct amount with the employee."
        ))

    if info.currency.upper() != "EUR":
        return result(MANUAL_REVIEW, (
            f"Document is in {info.currency}, not EUR. Reviewer should check the conversion."
        ))

    # Rule 5: alcohol
    if info.contains_alcohol:
        return result(REJECTED, "The document contains alcohol, which is not reimbursed.")

    # Rule 6: personal expenses
    if info.is_personal:
        details = info.notes.strip().rstrip(".") or "the items do not look like a business expense"
        return result(REJECTED, f"Personal expenses are not reimbursed: {details}.")

    # Rules 1-4: category limits
    decision, reasoning = check_category_limit(category, amount, info)

    # A clear limit violation is rejected even if the purpose is also unclear.
    if decision == REJECTED:
        return result(decision, reasoning)

    # Rule 7: clear business purpose
    if not info.business_purpose_clear:
        details = info.notes.strip().rstrip(".") or f"the description '{claim['description']}' is too vague"
        details = details[:1].lower() + details[1:]
        return result(MANUAL_REVIEW, (
            f"The business purpose is not clear: {details}. "
            "Reviewer should ask the employee what the expense was for."
        ))

    return result(decision, reasoning)


def check_category_limit(category: str, amount: float, info: DocumentInfo) -> tuple[str, str]:
    """Applies the limit for the expense category. Returns (decision, reasoning)."""
    if category == "meal":
        if info.is_client_meal:
            if not info.client_name:
                return MANUAL_REVIEW, "Client meal without a client name. Reviewer should ask which client attended."
            if amount > CLIENT_MEAL_LIMIT:
                return REJECTED, f"Client meal of {amount:.2f} EUR is over the {CLIENT_MEAL_LIMIT:.0f} EUR limit."
            return APPROVED, (
                f"Client meal with {info.client_name}, {amount:.2f} EUR, "
                f"within the {CLIENT_MEAL_LIMIT:.0f} EUR limit."
            )
        if amount > MEAL_LIMIT:
            return REJECTED, f"Meal of {amount:.2f} EUR is over the {MEAL_LIMIT:.0f} EUR limit for meals without a client."
        return APPROVED, f"Meal of {amount:.2f} EUR, within the {MEAL_LIMIT:.0f} EUR limit."

    if category == "transport":
        if info.is_taxi:
            return APPROVED, "Taxi ride with a clear business purpose."
        return APPROVED, "Public transport, which is always reimbursed."

    if category == "accommodation":
        nights = info.nights or 1
        room_total = sum(i.amount for i in info.line_items if i.category == "accommodation")
        per_night = room_total / nights
        if per_night > NIGHT_LIMIT:
            return REJECTED, f"Accommodation costs {per_night:.2f} EUR per night, over the {NIGHT_LIMIT:.0f} EUR limit."
        return APPROVED, (
            f"Accommodation of {per_night:.2f} EUR per night ({nights} night(s)), "
            f"within the {NIGHT_LIMIT:.0f} EUR limit."
        )

    if category in ("equipment", "software", "services"):
        if amount > PURCHASE_LIMIT:
            return MANUAL_REVIEW, (
                f"{category.capitalize()} of {amount:.2f} EUR is over {PURCHASE_LIMIT:.0f} EUR. "
                "Reviewer should confirm the purchase was needed and pre-approved."
            )
        return APPROVED, f"{category.capitalize()} of {amount:.2f} EUR, within the {PURCHASE_LIMIT:.0f} EUR limit."

    return MANUAL_REVIEW, (
        "The expense does not fit any policy category. "
        "Reviewer should check whether it is a valid business expense."
    )
