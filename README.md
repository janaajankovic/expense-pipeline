# Expense processing pipeline

A command-line pipeline that reads employee expense claims and their PDF documents,
and decides for each claim whether it is `APPROVED`, `REJECTED` or needs `MANUAL_REVIEW`,
with a short explanation. An AI model reads and interprets each document; the
expense policy is applied by plain Python rules.

## How to run

Requirements: Python 3.10+.

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows
# source .venv/bin/activate       # macOS / Linux
pip install -r requirements.txt
```

Set the API key: copy `.env.example` to `.env` and put your Gemini API key in it
(free key: https://aistudio.google.com/api-keys).

```
GEMINI_API_KEY=your_key_here
```

Run:

```bash
python pipeline.py            # all claims
python pipeline.py --limit 3  # only the first 3 claims, for a quick test
```

Input: `data/claims.csv`, `data/documents/*.pdf`, `policy.md`.
Output: `results.csv` with columns `id, category, amount_eur, decision, reasoning`.

The `results.csv` in this repository is from one full run.

## Project structure

| File | Purpose |
|---|---|
| `pipeline.py` | Entry point: loads claims, reads PDFs, calls the AI, applies rules, writes `results.csv` |
| `llm.py` | Gemini call: prompt, structured output schema, rate limiting, retries, cache |
| `rules.py` | Expense policy as code: limits, checks and the final decision |
| `policy.md` | The expense policy text, given to the model as context |

## AI model

`gemini-flash-lite-latest` through the Google Gemini API (`google-genai` SDK).

- Free tier with the highest limits (~15 requests/minute, ~500/day); one run needs 40 requests.
- The task (reading short invoices and returning structured data) does not need a larger model.
- Supports structured output: the response must match a JSON schema, so the categories
  and fields are always valid values.

The model can be changed without touching the code by setting `GEMINI_MODEL` in `.env`.

## How the pipeline arrives at its results

1. **Read.** Text is extracted from each PDF with `pypdf` (the documents contain real text, no OCR needed).
2. **Extract with AI** (`llm.py`). For each claim, the model gets the policy, the claim
   (description, amount, date) and the document text. It returns structured facts:
   line items with a category each, total, currency, document number, whether there is
   alcohol, whether it looks personal, whether the business purpose is clear, number of
   hotel nights, client name, and a short note. Temperature is 0 for stable answers.
3. **Find duplicates** (`pipeline.py`). Claims are grouped by document number + total,
   so the same receipt is detected even when it was uploaded as a different PDF file.
4. **Decide with rules** (`rules.py`). The category is the one with the largest total
   across line items. Checks run in this order; the first that applies decides:

   | Check | Result |
   |---|---|
   | Credit note / negative amount | MANUAL_REVIEW |
   | Same document in another claim | MANUAL_REVIEW |
   | Claimed amount differs from document | MANUAL_REVIEW |
   | Currency is not EUR | MANUAL_REVIEW |
   | Contains alcohol | REJECTED |
   | Personal expense | REJECTED |
   | Over the category limit (meal, client meal, accommodation per night) | REJECTED |
   | Business purpose not clear | MANUAL_REVIEW |
   | Equipment / software / services over 200 EUR | MANUAL_REVIEW |
   | Otherwise within policy | APPROVED |

5. **Write** `results.csv`. Every `MANUAL_REVIEW` reason says what the reviewer should check.

**Why this split:** the model does what it is good at (reading and interpreting
unstructured text), while the decisions are deterministic code. The same facts always
give the same decision, the limits are exact, and every rule can be unit tested.

### Rate limits and errors

- At most 12 requests per minute (a fixed pause between calls), below the free tier limit.
- HTTP 429, 500 and 503, and invalid JSON responses are retried with exponential backoff
  (5, 10, 20, 40, 60 s).
- If a document still fails, the claim gets `MANUAL_REVIEW` and the run continues.
- Model answers are cached in `cache/`, so a re-run does not use the API quota again.
  Delete `cache/` after changing the prompt or model.

## Assumptions

Where the policy does not say what the outcome is, I chose:

- **Amount mismatch and unclear purpose → MANUAL_REVIEW**, not REJECTED: both can be a
  simple mistake that the employee can explain.
- **"Not reimbursed" → REJECTED** (alcohol, personal expenses, meal and accommodation over limit).
  A receipt with alcohol is rejected as a whole.
- **A clear limit violation wins over an unclear purpose:** the claim is rejected rather
  than sent to review.
- **Accommodation limit** is checked on room nights only; other items on a hotel invoice
  (dinner, parking) are not counted toward the 120 EUR per night.
- **Category `other`** has no policy rule, so it goes to manual review.
- **Duplicates:** all claims that share a document go to manual review, not only the later one.
- **Category guide** (given to the model): room/venue rental, coworking, translation,
  printing, courses and books are `services`; parking is `transport`.

## Notes from development

The `google-genai` SDK used API version `v1` by default, where `gemini-flash-lite-latest`
returned HTTP 404. The client is set to `v1beta`, where the model is available.

During the full run, the API returned HTTP 503 (service busy) five times.
Each request was retried automatically and succeeded, and no claim was lost.

## Results of the committed run

22 APPROVED, 5 REJECTED, 13 MANUAL_REVIEW. All 40 results were compared with the
documents by hand. Cases the pipeline catches include: a "client lunch" receipt with only beer
and brandy, a "headset" claim whose receipt shows a game controller and a video game,
the same receipt submitted twice under different file names (two pairs), a claim of
30 EUR for a 10 EUR bus ticket, a "business" taxi on Saturday at 03:10, and a hotel at
150 EUR per night.

## What I would improve with more time

- **Automated tests** for `rules.py` (each policy rule and its edge cases, e.g. exactly 200 EUR).
- **Partial reimbursement:** reject only the alcohol line instead of the whole receipt.
- **More context for the model:** the employee's other claims (e.g. a trip and its hotel),
  so purpose checks are better informed.
- **OCR fallback** for scanned documents, and currency conversion for non-EUR receipts.
- **Confidence / second opinion:** run uncertain cases twice or with a larger model.
- **Batching:** send several documents per request to use fewer requests.
- A small web view for reviewers with the PDF next to the decision.

## Bonus: protecting the pipeline from regressions

1. **Golden dataset.** Keep a file with the expected `category`, `amount_eur` and
   `decision` for every claim in this set, checked by a person once. Add each new
   tricky case found in production.
2. **Two levels of tests.**
   - Unit tests for `rules.py` with fixed extracted facts (no API calls): fast and
     deterministic, they cover the policy logic.
   - An evaluation script that runs the full pipeline (with the new prompt or model) on
     the golden dataset and compares the results field by field.
3. **Compare before merging.** Run the evaluation in CI on every change to the prompt,
   schema or model. Report accuracy per field and list every claim whose decision changed.
   Block the change if accuracy drops or if any `REJECTED`/`MANUAL_REVIEW` case becomes
   `APPROVED` (the costly direction).
4. **Stability.** Run each case a few times to detect answers that change between runs,
   and pin the exact model version in production instead of a `-latest` alias.
