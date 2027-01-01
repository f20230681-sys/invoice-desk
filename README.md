# Invoice Desk: PDF invoice in, reasoned decision out (PS-1)

AI and OCR only **read** the invoice. Plain Python rules **decide**. Every decision has a written reason and an audit trail.

## Run it on your laptop
```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
streamlit run app.py             # opens http://localhost:8501
python -m pytest -q              # optional: pip install pytest
```
For scanned invoices (Edge case 2) install Tesseract OCR (`brew install tesseract`, `apt install tesseract-ocr`,
or the Windows installer) and make sure `tesseract` is on your PATH. Alternatively set `GEMINI_API_KEY`.

## Put it online (your "live and runnable" link)
**Option A, Render with Docker (recommended: OCR included)**
1. Create a GitHub repository and upload this folder's contents.
2. On render.com: New > Web Service > pick the repository. It detects the Dockerfile. Choose the Free instance.
3. Optional: add the environment variable `GEMINI_API_KEY`.

Free instances sleep after 15 idle minutes, take about a minute to wake, and lose the run history when they do.
Open the link a few minutes before any demo.

**Option B, Streamlit Community Cloud (quicker)**
Deploy `app.py` from the repository. There is no local OCR there, so add `GEMINI_API_KEY = "..."` under Secrets,
or the scanned invoice will be held as unreadable. I left out `packages.txt` on purpose because system-package
installs there have recently been failing.

A Gemini key comes from Google AI Studio. The model defaults to `gemini-3.8-flash` (override with `GEMINI_MODEL`).
**The Gemini path has not been run against the real service**, so test it before relying on it.
With a key set on a public link, strangers' uploads use your quota.

## Process map
```mermaid
flowchart LR
  A[PDF] --> B{Text layer?}
  B -- yes --> D[Extract with rules]
  B -- scan --> C[OCR] --> D
  D -. gaps or scan, if key set .-> G[Gemini reads only]
  D --> V[Validate: fields, arithmetic, document type]
  G --> V
  V --> W[Vendor: approved, GSTIN, bank]
  W --> X[Duplicate check]
  X --> Y[PO match: price, quantity, receipt, balance, GST]
  Y --> Z{Decision}
  Z --> OK[Approved: uses up PO balance]
  Z --> H[On hold: review queue]
  Z --> R[Rejected]
  H --> OK
  H --> R
```
All checks run even after one fails, so the reviewer sees every problem at once.

## Decision policy
| Outcome | When |
|---|---|
| Rejected | Blocked vendor; invoice already approved |
| On hold | Anything missing, unclear, inconsistent or outside tolerance |
| Approved | Every check passes |

The principle: **when unsure, hold.** A wrong payment costs more than a few minutes of review.
Thresholds live in `data/policy.json`.

## The four edge cases
| # | Scenario | Why it is hard | What catches it |
|---|---|---|---|
| 1 | Split PO, second invoice over-bills | Each invoice looks fine alone | Quantity and value counted across approved invoices |
| 2 | Same invoice resent as a scan, number reformatted | Different file, different text | Normalised invoice number per vendor |
| 3 | Total equals PO, line prices do not | A total-only check passes it | Line-level price check |
| 4 | Invoice number and date missing | Tempting to guess | Held, with a drafted request to the vendor |

Also shown: lump-sum tax-inclusive invoice with no PO quoted (approved), changed bank account (held, sender not
alerted), blocked vendor (rejected).

## Assumptions (say these in the interview)
- INR, GST. One PO per invoice. Goods-receipt quantities are held on the PO data.
- Price tolerance 2%, with a ₹1,000 cap so small increases cannot add up.
- A missing PO is inferred only when exactly one open PO for that vendor fits. This can be switched off.
- All vendors, POs and invoices are fictional.

## Known limits (be upfront)
- The rules reader handles the table layouts of a fairly standard invoice. Unfamiliar layouts are usually held,
  but **it has not been tested on real vendor invoices, and unfamiliar wording can still slip through.**
  Two rounds of adversarial testing each found wrong approvals; the found cases are now tests.
- Item matching is word-for-word (typos and plurals allowed). "Office chair (black)" is held.
- Invoices in a review queue do not reserve PO balance.
- Any invoice mentioning "received", "paid" or "balance" next to a number is held.
- No logins. A reviewer types their name, which is not verified.

## What I would build next
Email intake, vendor-specific templates learned from reviewer corrections, real ERP and goods-receipt data,
user roles, a measured accuracy set of real invoices.

## Where things are
`pipeline/reader.py` PDF/OCR · `extract.py` fields · `rules.py` checks · `runner.py` stages and review ·
`store.py` ledger · `app.py` screens · `make_samples.py` test invoices · `tests/`
