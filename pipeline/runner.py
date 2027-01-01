"""Runs the stages in order and yields each one as it finishes, so the UI can show it live."""
import hashlib
import time
from datetime import date

from . import extract, reader, rules, store
from .rules import money

STAGES = ["Intake", "Read document", "Extract fields", "Validate", "Vendor check",
          "Duplicate check", "PO match", "Decision"]


def _stage(name, findings, start, summary=None, state=None):
    mine = findings[start:]
    if state is None:
        severities = {x["severity"] for x in mine}
        state = "fail" if "reject" in severities else "warn" if "hold" in severities else "ok"
    if summary is None:
        problems = [x["detail"] for x in mine if x["severity"] != "pass"]
        summary = " ".join(problems) if problems else " ".join(x["detail"] for x in mine)
    return {"stage": name, "state": state, "summary": summary}


def _next_action(status, findings, inv):
    if status == "APPROVED":
        return f"Queue {money(inv['total'])} for payment."
    if status == "REJECTED":
        return "Do not pay. Notify the sender and keep the record."
    if any(x["check"] == "Bank account" and x["severity"] == "hold" for x in findings):
        return "AP lead to verify the bank account by phone before anything else."
    return "Send to the AP review queue."


def _message(status, findings, inv):
    if status == "APPROVED":
        return ""
    ref = inv.get("invoice_number") or "(no number)"
    greeting = f"Hello {inv.get('vendor_name') or 'team'},\n\n"
    # Fraud signals are never disclosed to the sender.
    if any(x["check"] == "Bank account" and x["severity"] == "hold" for x in findings):
        return "No vendor message: verify internally first (possible payment fraud)."
    asks = list(dict.fromkeys(x["ask"] for x in findings if x["severity"] != "pass" and x["ask"]))
    if status == "REJECTED":
        return (greeting + f"We are unable to process invoice {ref}. Please contact our accounts "
                "payable team if you believe this is an error.\n\nThank you,\nAccounts Payable")
    if not asks:
        return (greeting + f"Invoice {ref} is under review and we will update you shortly.\n\n"
                "Thank you,\nAccounts Payable")
    return (greeting + f"Thank you for invoice {ref}. To process it we need the following:\n\n"
            + "\n".join(f"- {a}" for a in asks) + "\n\nThank you,\nAccounts Payable")


def run(pdf_bytes, filename, ledger=None, policy=None, today=None, use_ai=True):
    """Generator of stage events. The last event carries the saved record under 'record'."""
    ledger, policy = ledger or store.Ledger(), policy or store.load_policy()
    today = today or date.today()
    vendors, pos = store.load_vendors(), store.load_pos()
    findings, trace, clock = rules.Findings(), [], time.time()

    def emit(event):
        trace.append(event)
        return event

    file_hash = hashlib.sha256(pdf_bytes).hexdigest()
    yield emit({"stage": "Intake", "state": "ok",
                "summary": f"{filename} received ({len(pdf_bytes) / 1024:.0f} KB, id {file_hash[:8]})."})

    doc = reader.read_pdf(pdf_bytes)
    readable = bool(doc["text"].strip())
    note = doc["error"] or (f"{doc['pages']} page(s) read by {doc['method']}"
                            + (f", confidence {doc['confidence']:.0f}%." if doc["method"] == "OCR" else "."))
    yield emit({"stage": "Read document", "state": "warn" if doc["error"] or doc["method"] != "text layer" else "ok",
                "summary": note})

    inv = extract.extract_rules(doc["text"], [v["name"] for v in vendors])
    engine = "rules"
    needs_ai = not doc["error"] and (doc["method"] != "text layer" or extract.missing_fields(inv)
                                     or not inv["lines"] or any(l["amount"] is None for l in inv["lines"]))
    if needs_ai and use_ai and extract.gemini_key():
        try:
            ai = extract.extract_gemini(pdf_bytes)
            engine = "gemini"
            if doc["method"] == "text layer":
                bad = extract.ungrounded_fields(ai, doc["text"])
                for field in bad:
                    ai[field] = None
                if bad:
                    findings.add("Extraction", "AI grounding", "hold",
                                 f"AI returned values not found in the document ({', '.join(bad)}); discarded.")
            inv, readable = extract.keep_signals(ai, inv), True
        except Exception as exc:  # network, quota or bad JSON: fall back and say so
            engine = f"rules (AI unavailable: {type(exc).__name__})"
    if doc["error"]:
        findings.add("Extraction", "File", "hold", doc["error"], "Resend the invoice as a readable PDF.")
    elif not readable:
        findings.add("Extraction", "Readability", "hold",
                     "Scanned image and no OCR or AI engine is available to read it.",
                     "Send a text-based PDF, or key in the invoice manually.")
    elif engine.startswith("rules") and doc["method"] == "OCR" and doc["confidence"] < policy["min_ocr_confidence"]:
        findings.add("Extraction", "Scan quality", "hold",
                     f"OCR confidence {doc['confidence']:.0f}% is below {policy['min_ocr_confidence']}%; "
                     "a person should check the figures.", "Send a clearer copy.")
    got = [f"number {inv['invoice_number'] or '?'}", f"vendor {inv['vendor_name'] or '?'}",
           f"total {money(inv['total'])}", f"{len(inv['lines'])} line(s)"]
    yield emit(_stage("Extract fields", findings, 0, f"Engine: {engine}. " + ", ".join(got) + ".",
                      "ok" if readable and not extract.missing_fields(inv) and not findings else "warn"))

    # Everything from here reads and writes the ledger, so it is done under one lock.
    events = []
    with ledger.locked() as db:
        history = ledger.runs(db)
        mark = len(findings)
        rules.check_fields(inv, findings, policy, today)
        if readable:
            rules.check_arithmetic(inv, findings, policy)
        events.append(_stage("Validate", findings, mark))

        mark = len(findings)
        vendor = rules.check_vendor(inv, vendors, findings)
        events.append(_stage("Vendor check", findings, mark))

        mark = len(findings)
        rules.check_duplicate(inv, vendor, file_hash, history, findings)
        events.append(_stage("Duplicate check", findings, mark))

        mark = len(findings)
        po = rules.find_po(inv, vendor, pos, history, findings, policy)
        matches, rows, net = [], [], None
        if po:
            matches, rows, net = rules.check_against_po(inv, po, history, findings, policy)
        if inv["total"] is not None and inv["total"] > policy["manager_approval_above"]:
            findings.add("PO match", "Approval limit", "hold",
                         f"Above the {money(policy['manager_approval_above'])} auto-approval limit.")
        events.append(_stage("PO match", findings, mark))

        status = rules.decide(findings)
        problems = [x for x in findings if x["severity"] != "pass"]
        if status == "APPROVED":
            headline = (f"Approved: {money(inv['total'])} to {vendor['name']} against {po['po_number']}. "
                        "All checks passed.")
        else:  # lead with the most serious finding, in plain words
            problems.sort(key=lambda x: x["severity"] != "reject")
            more = f" (+{len(problems) - 1} more)" if len(problems) > 1 else ""
            headline = f"{'Rejected' if status == 'REJECTED' else 'On hold'}. {problems[0]['detail']}{more}"
        decision = {"stage": "Decision", "state": {"APPROVED": "ok", "ON_HOLD": "warn", "REJECTED": "fail"}[status],
                    "summary": headline}
        events.append(decision)
        record = {"invoice": inv, "findings": list(findings), "trace": trace + events, "headline": headline,
                  "next_action": _next_action(status, findings, inv),
                  "message": _message(status, findings, inv), "file_hash": file_hash,
                  "vendor_id": vendor["vendor_id"] if vendor else None,
                  "po_number": po["po_number"] if po else None, "matches": matches, "comparison": rows,
                  "net_amount": net, "engine": engine, "read_method": doc["method"],
                  "seconds": round(time.time() - clock, 2), "reviews": []}
        run_id = ledger.add(db, filename, status, record)

    # Yield after the lock is released so a slow UI cannot block other runs.
    for event in events[:-1]:
        yield event
    yield dict(events[-1], record=dict(record, id=run_id, status=status, filename=filename))


def process(pdf_bytes, filename, **kwargs):
    """Run to completion and return the final record."""
    return list(run(pdf_bytes, filename, **kwargs))[-1]["record"]


def review(ledger, run_id, approve, reviewer, note):
    """A person resolves a held invoice. Returns an error message, or None on success."""
    if not reviewer.strip() or not note.strip():
        return "Your name and a reason are both required."
    with ledger.locked() as db:
        history = ledger.runs(db)
        target = next((r for r in history if r["id"] == run_id), None)
        if not target or target["status"] != "ON_HOLD":
            return "This invoice is no longer waiting for review."
        inv = target["invoice"]
        if approve:
            if inv.get("document_type", "invoice") != "invoice":
                return "Cannot approve: this is not a tax invoice. Reject it and request the invoice."
            if inv["total"] is None or not inv["invoice_number"] or not target["po_number"] \
                    or not target["matches"]:
                return "Cannot approve: invoice number, total or PO match is missing. Reject and request a corrected copy."
            key = rules.norm_invoice_no(inv["invoice_number"])
            if any(r["status"] == "APPROVED" and r["vendor_id"] == target["vendor_id"]
                   and (rules.norm_invoice_no(r["invoice"]["invoice_number"]) == key
                        or r["file_hash"] == target["file_hash"]) for r in history):
                return "Cannot approve: this invoice number has already been approved."
        status = "APPROVED" if approve else "REJECTED"
        target["reviews"].append({"by": reviewer.strip(), "decision": status, "note": note.strip(),
                                  "overrode": [x["check"] for x in target["findings"] if x["severity"] != "pass"]})
        target["headline"] = f"{status.title()} by {reviewer.strip()} after review."
        target["next_action"] = _next_action(status, [], inv)
        target["message"] = ""
        ledger.update(db, run_id, status, target)
    return None
