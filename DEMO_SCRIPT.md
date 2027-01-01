# 5-minute demo video

Before recording: clear run history, set the stage pause to 0.5 s, and run through once. Say it in your own words.

| Time | Show | Say |
|---|---|---|
| 0:00 | App home | "AP teams open each PDF, find the PO and judge it by hand. This does that and explains itself. AI and OCR read; fixed rules decide." |
| 0:30 | Happy path | Narrate each stage as it ticks. Open "PO comparison". |
| 1:30 | Edge 1a, then 1b | "Each half looks fine. Together they bill 220 of 200 brackets." |
| 2:20 | Edge 2a, then 2b (open the scan PDF first) | "Different file, scanned, number written differently. Still rejected." |
| 3:10 | Edge 3 | "The total matches the PO exactly. One line is 15% over." |
| 3:45 | Edge 4, Message tab | "It does not guess. It drafts the question to the vendor." |
| 4:15 | Review queue, then Dashboard | Resolve one with a reason. Show the audit trail and PO balances. |
| 4:45 | Close | One limit and one next step. |

## Questions to be ready for
**Why not let the AI decide?** Payment decisions must be repeatable and auditable. A model can misread or be
steered by text inside a document; the rules cannot be talked into approving.

**Why hold instead of reject?** Most mismatches have innocent causes, such as an amended PO. Reject is kept for
cases with no legitimate route: blocked vendor and already-approved invoice.

**How did you test it?** Automated tests for each scenario, plus a separate adversarial pass that found wrong
approvals (unit words hiding a price rise, new bank details in unusual wording). Those are now tests.

**What breaks it?** Unfamiliar layouts and wording, and poor scans. Most should be held, but not provably all.

**What happens with two uploads at once?** The ledger is locked while a decision is made and saved, so both
cannot spend the same PO balance.

**How would this scale?** Replace SQLite with a server database, queue the OCR, and load vendors and POs from the ERP.

## Read before the interview
`rules.py` from top to bottom. Change a tolerance in `data/policy.json` and predict the result before running it.
