"""AI step: reads one document and returns structured facts about it.

The model only extracts and interprets facts (amounts, items, purpose).
The final decision is made by the rules in rules.py.
"""

import os
import time
from pathlib import Path
from typing import Literal, Optional

from google import genai
from google.genai import errors, types
from pydantic import BaseModel

MODEL = os.getenv("GEMINI_MODEL", "gemini-flash-lite-latest")

# Free tier allows ~15 requests per minute. We stay safely below it.
SECONDS_BETWEEN_CALLS = 60 / 12
MAX_RETRIES = 5
RETRYABLE_STATUS_CODES = {429, 500, 503}

CACHE_DIR = Path("cache")

Category = Literal[
    "meal", "transport", "accommodation", "equipment", "software", "services", "other"
]


class LineItem(BaseModel):
    description: str
    amount: float
    category: Category


class DocumentInfo(BaseModel):
    document_type: Literal["invoice", "receipt", "ticket", "credit_note", "other"]
    vendor: str
    document_number: str
    total_amount: float
    currency: str
    line_items: list[LineItem]
    contains_alcohol: bool
    is_client_meal: bool
    client_name: Optional[str]
    nights: Optional[int]
    is_taxi: bool
    is_personal: bool
    business_purpose_clear: bool
    notes: str


PROMPT = """You are helping to check employee expense claims.

Company expense policy:
{policy}

Category guide:
- meal: food and drinks
- transport: bus, train, taxi, flights, city transport passes, parking
- accommodation: hotel or other overnight stay (room nights only)
- equipment: hardware such as laptops, monitors, keyboards, headsets
- software: software licenses and subscriptions
- services: work done or space rented for the business, e.g. meeting or
  conference room rental, coworking, translation, printing, training courses, books
- other: anything that fits none of the above

The employee submitted this claim:
- Description: {description}
- Claimed amount: {amount} EUR
- Submitted on: {submitted_date}

Text of the attached document:
---
{document_text}
---

Extract the facts from the document and judge the claim:
- line_items: every line item with its amount and category.
- total_amount: the document total (negative for a credit note).
- document_number: the invoice/receipt number exactly as printed.
- contains_alcohol: true if any line item is an alcoholic drink.
- is_client_meal / client_name: only if the claim says the meal was with a client.
- nights: number of hotel nights, if any.
- is_personal: true if the items look like private purchases rather than
  work expenses, or if the document clearly does not match the claim description.
- business_purpose_clear: false if the description is vague (e.g. "misc",
  "expenses"), the document items are generic, or the details (date, time,
  items) make the stated business purpose implausible.
- notes: one short sentence about anything suspicious, otherwise empty.
"""


class GeminiExtractor:
    def __init__(self, policy_text: str):
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is not set. Add it to the .env file.")
        # Use the v1beta API: the SDK defaults to v1, which returned 404 for this model.
        self.client = genai.Client(api_key=api_key, http_options=types.HttpOptions(api_version="v1beta"))
        self.policy_text = policy_text
        self.last_call_time = 0.0
        CACHE_DIR.mkdir(exist_ok=True)

    def extract(self, claim: dict, document_text: str) -> DocumentInfo:
        """Returns facts for one claim, using the cache when possible."""
        cache_file = CACHE_DIR / f"claim_{claim['id']}.json"
        if cache_file.exists():
            return DocumentInfo.model_validate_json(cache_file.read_text(encoding="utf-8"))

        prompt = PROMPT.format(
            policy=self.policy_text,
            description=claim["description"],
            amount=claim["amount_eur"],
            submitted_date=claim["submitted_date"],
            document_text=document_text,
        )
        info = self._call_with_retries(prompt)
        cache_file.write_text(info.model_dump_json(indent=2), encoding="utf-8")
        return info

    def _call_with_retries(self, prompt: str) -> DocumentInfo:
        for attempt in range(1, MAX_RETRIES + 1):
            self._wait_for_rate_limit()
            try:
                response = self.client.models.generate_content(
                    model=MODEL,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        temperature=0,
                        response_mime_type="application/json",
                        response_schema=DocumentInfo,
                    ),
                )
                return DocumentInfo.model_validate_json(response.text)
            except errors.APIError as e:
                if e.code not in RETRYABLE_STATUS_CODES or attempt == MAX_RETRIES:
                    raise
                print(f"  API error {e.code}, retrying ({attempt}/{MAX_RETRIES})...")
            except ValueError:
                # The model returned invalid or incomplete JSON; try again.
                if attempt == MAX_RETRIES:
                    raise
                print(f"  Invalid response, retrying ({attempt}/{MAX_RETRIES})...")
            time.sleep(min(5 * 2 ** (attempt - 1), 60))  # 5, 10, 20, 40, 60 s
        raise RuntimeError("unreachable")

    def _wait_for_rate_limit(self):
        elapsed = time.time() - self.last_call_time
        if elapsed < SECONDS_BETWEEN_CALLS:
            time.sleep(SECONDS_BETWEEN_CALLS - elapsed)
        self.last_call_time = time.time()
