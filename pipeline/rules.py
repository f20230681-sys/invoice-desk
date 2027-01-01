"""The decision. Every check is deterministic and leaves a plain-language finding.

Severity: 'reject' beats 'hold' beats 'pass'. One reject rejects; one hold holds.
"""
import re
from datetime import date
from difflib import SequenceMatcher

from .store import Ledger


def money(value):
    if value is None:
        return "not stated"
    sign, value = ("-" if value < 0 else ""), abs(value)
    whole, paise = f"{value:.2f}".split(".")
    head, tail = whole[:-3], whole[-3:]
    head = re.sub(r"(\d)(?=(\d\d)+$)", r"\1,", head)
    return f"{sign}₹{head + ',' if head else ''}{tail}" + ("" if paise == "00" else f".{paise}")


class Findings(list):
    def add(self, group, check, severity, detail, ask=None):
        self.append({"group": group, "check": check, "severity": severity,
                     "detail": detail, "ask": ask})


def norm_name(name):
    name = re.sub(r"[^a-z0-9 ]", " ", (name or "").lower())
    return " ".join(w for w in name.split() if w not in {"pvt", "private", "ltd", "limited", "llp", "co", "company"})


def norm_invoice_no(number):
    """'NIT/0457' and 'nit-457' compare equal, but 'KOS/1/12' and 'KOS/11/2' do not."""
    if not number:
        return ""
    text = re.sub(r"(?<=\d)O|O(?=\d)", "0", number.upper())  # OCR letter-O for zero
    groups = re.findall(r"[A-Z]+|\d+", text)
    return "|".join(g.lstrip("0") if g.isdigit() else g for g in groups)


def similarity(a, b):
    """1.0 if both describe the same item word for word (allowing typos and plurals), else 0.

    Deliberately strict: 'office chair armrest' is not 'office chair', and 40mm is not 60mm.
    """
    def words(x):
        x = re.sub(r"\b(hsn|sac)\b[ :\-]*\d{4,8}", " ", x.lower())
        return sorted(w for w in re.findall(r"[a-z]+|\d+", x) if w not in {"supply", "of", "the", "for"})

    ta, tb = words(a), words(b)
    if not ta or len(ta) != len(tb):
        return 0.0
    for x, y in zip(ta, tb):
        if x != y and (x.isdigit() or y.isdigit() or min(len(x), len(y)) < 4
                       or SequenceMatcher(None, x, y).ratio() < 0.8):
            return 0.0
    return 1.0


def check_fields(inv, f, policy, today):
    names = {"vendor_name": "vendor name", "invoice_number": "invoice number",
             "invoice_date": "invoice date", "total": "total amount"}
    missing = [label for key, label in names.items() if inv.get(key) in (None, "")]
    if missing:
        f.add("Validation", "Required fields", "hold", f"Missing or unreadable: {', '.join(missing)}.",
              f"Send a corrected invoice showing the {', '.join(missing)}.")
    else:
        f.add("Validation", "Required fields", "pass", "Vendor, number, date and total are present.")
    if inv["invoice_date"]:
        age = (today - date.fromisoformat(inv["invoice_date"])).days
        if age < 0:
            f.add("Validation", "Invoice date", "hold", f"Dated {inv['invoice_date']}, which is in the future.",
                  "Confirm the invoice date.")
        elif age > policy["max_invoice_age_days"]:
            f.add("Validation", "Invoice date", "hold", f"Invoice is {age} days old.",
                  "Confirm this invoice is still unpaid.")
    if inv["currency"] != "INR":
        f.add("Validation", "Currency", "hold", f"Invoice is in {inv['currency']}; POs are in INR.")
    if inv["document_type"] != "invoice":
        f.add("Validation", "Document type", "hold",
              f"This is a {inv['document_type']}, not a tax invoice. It must not be paid as one.",
              "Send the tax invoice for this supply.")
    if inv["adjustments"]:
        f.add("Validation", "Advance or part payment", "hold",
              f"The invoice mentions: '{'; '.join(inv['adjustments'])}'. The amount to pay may differ from the total.",
              "Confirm the net amount payable and any amount already received.")
    if inv["total"] is not None and inv["total"] <= 0:
        f.add("Validation", "Amount sign", "hold", "Total is zero or negative (possible credit note).")


def check_arithmetic(inv, f, policy):
    tol = policy["rounding_tolerance"]
    problems = []
    for line in inv["lines"]:
        if line["amount"] is None:
            problems.append(f"could not read the row '{line['description']}'")
        elif line["qty"] is not None and line["unit_price"] is not None:
            if abs(line["qty"] * line["unit_price"] - line["amount"]) > tol:
                problems.append(f"{line['description']}: {line['qty']:g} x {money(line['unit_price'])} "
                                f"is not {money(line['amount'])}")
    if not inv["lines"]:
        problems.append("no line items could be read")
    line_sum = round(sum(l["amount"] or 0 for l in inv["lines"]), 2)
    total, tax, subtotal = inv["total"], inv["tax"], inv["subtotal"]
    if inv["tax_inclusive"]:
        if total is not None and abs(line_sum - total) > tol:
            problems.append(f"lines add to {money(line_sum)} but total is {money(total)}")
    else:
        taxable = round(line_sum + inv["charges"] - inv["discount"], 2)
        base = subtotal if subtotal is not None else taxable
        # a printed subtotal may be before or after discount and freight
        if min(abs(base - line_sum), abs(base - taxable)) > tol:
            problems.append(f"lines add to {money(line_sum)} but subtotal is {money(base)}")
        elif inv["charges"] or inv["discount"]:
            base = taxable
        if total is not None and abs(base + (tax or 0) - total) > tol:
            problems.append(f"subtotal {money(base)} + tax {money(tax or 0)} is not total {money(total)}")
    if problems:
        f.add("Validation", "Arithmetic", "hold", "; ".join(problems) + ".",
              "Check the line amounts, tax and total, and reissue if wrong.")
    else:
        f.add("Validation", "Arithmetic", "pass", "Lines, tax and total add up.")


def check_vendor(inv, vendors, f):
    by_gstin = next((v for v in vendors if v["gstin"] == inv["vendor_gstin"]), None)
    by_name = next((v for v in vendors if norm_name(v["name"]) == norm_name(inv["vendor_name"])), None)
    vendor = by_name or by_gstin
    if not vendor:
        f.add("Vendor", "Approved vendor", "hold",
              f"'{inv['vendor_name'] or 'unknown'}' is not in the vendor master.",
              "New vendor: complete onboarding before payment.")
        return None
    if vendor["status"] == "blocked":
        f.add("Vendor", "Approved vendor", "reject", f"{vendor['name']} is blocked.")
    else:
        f.add("Vendor", "Approved vendor", "pass", f"{vendor['name']} ({vendor['vendor_id']}) is approved.")
    if by_name is None:
        f.add("Vendor", "Vendor identity", "hold",
              f"GSTIN belongs to {vendor['name']} but the invoice says '{inv['vendor_name']}'.",
              "Confirm the legal name of the billing entity.")
    if not inv["vendor_gstin"]:
        f.add("Vendor", "GSTIN", "hold", "No valid GSTIN on the invoice.", "State your GSTIN on the invoice.")
    elif inv["vendor_gstin"] != vendor["gstin"]:
        f.add("Vendor", "GSTIN", "hold", f"GSTIN {inv['vendor_gstin']} differs from our record {vendor['gstin']}.",
              "Confirm your GSTIN with supporting registration.")
    other = [a for a in inv["bank_accounts"] if a != vendor["bank_account"]]
    if other:
        f.add("Vendor", "Bank account", "hold",
              f"Account ending {other[0][-4:]} differs from the one on file "
              f"(ending {vendor['bank_account'][-4:]}). Possible payment fraud: verify by phone "
              "using a number already on file, not one printed on this invoice.")
    elif inv.get("upi"):
        f.add("Vendor", "Bank account", "hold",
              "The invoice asks for payment by UPI, which is not on the vendor record. Pay only the account on file.")
    elif inv["bank_unreadable"]:
        f.add("Vendor", "Bank account", "hold",
              "Bank details are printed but could not be read. Compare them with the record by hand.")
    return vendor


def check_duplicate(inv, vendor, file_hash, history, f):
    """Compare against everything already approved or waiting in the queue."""
    key = norm_invoice_no(inv["invoice_number"])
    live = [r for r in history if r["status"] in ("APPROVED", "ON_HOLD")]
    for run in live:
        old = run["invoice"]
        same_vendor = (vendor and run.get("vendor_id") == vendor["vendor_id"]) or \
            norm_name(old.get("vendor_name")) == norm_name(inv["vendor_name"])
        same_file = run.get("file_hash") == file_hash
        same_number = bool(key) and same_vendor and norm_invoice_no(old.get("invoice_number")) == key
        if same_file or same_number:
            how = "the identical file" if same_file else \
                f"number '{inv['invoice_number']}' matches '{old.get('invoice_number')}'"
            paid = run["status"] == "APPROVED"
            f.add("Duplicate", "Duplicate invoice", "reject" if paid else "hold",
                  f"Already {'approved' if paid else 'in the review queue'} as run #{run['id']} ({how}).")
            return run
    def fold(number):  # ignore separators and the usual OCR look-alikes
        return norm_invoice_no(number).replace("|", "").replace("I", "1").replace("O", "0")

    loose = fold(inv["invoice_number"])
    for run in live:
        old = run["invoice"]
        if (loose and vendor and run.get("vendor_id") == vendor["vendor_id"]
                and fold(old.get("invoice_number")) == loose
                and old.get("total") == inv["total"]):
            f.add("Duplicate", "Possible duplicate", "hold",
                  f"Number and total closely resemble run #{run['id']}.", "Confirm this is a separate supply.")
            return run
        if (vendor and run.get("vendor_id") == vendor["vendor_id"] and inv["total"] is not None
                and old.get("total") == inv["total"] and old.get("invoice_date") == inv["invoice_date"]):
            f.add("Duplicate", "Possible duplicate", "hold",
                  f"Same vendor, date and total as run #{run['id']} under a different number.",
                  "Confirm this is a separate supply, with delivery proof.")
            return run
    f.add("Duplicate", "Duplicate invoice", "pass", "Nothing similar approved or pending.")
    return None


def _match_lines(items, po):
    """Pair invoice lines with PO lines by description. Returns (pairs, unmatched)."""
    pairs, unmatched = [], []
    for item in items:
        scored = sorted(((similarity(item["description"], p["description"]), p) for p in po["lines"]),
                        key=lambda s: -s[0])
        if scored and scored[0][0] >= 0.5:
            pairs.append((item, scored[0][1]))
        else:
            unmatched.append(item)
    return pairs, unmatched


def find_po(inv, vendor, pos, history, f, policy):
    if inv["po_number"]:
        po = pos.get(inv["po_number"])
        if not po:
            f.add("PO match", "Purchase order", "hold", f"{inv['po_number']} does not exist.",
                  "Quote a valid purchase order number.")
        elif not vendor or po["vendor_id"] != vendor["vendor_id"]:
            f.add("PO match", "Purchase order", "hold", f"{inv['po_number']} was not issued to this vendor.",
                  "Quote the purchase order issued to your company.")
            po = None
        else:
            f.add("PO match", "Purchase order", "pass", f"{po['po_number']} quoted on the invoice.")
        return po
    candidates = []
    for po in pos.values():
        if not vendor or po["vendor_id"] != vendor["vendor_id"] or not inv["lines"]:
            continue
        pairs, unmatched = _match_lines(inv["lines"], po)
        billed, _ = Ledger.billed(history, po["po_number"])
        open_qty = all(billed.get(p["line_no"], 0) < p["qty"] for _, p in pairs)
        if pairs and not unmatched and open_qty:
            candidates.append(po)
    if len(candidates) == 1:
        severity = "pass" if policy["auto_approve_inferred_po"] else "hold"
        f.add("PO match", "Purchase order", severity,
              f"No PO quoted. Inferred {candidates[0]['po_number']}: the only open PO for this vendor with these items.")
        return candidates[0]
    detail = "several open POs could fit" if candidates else "no open PO matches these items"
    f.add("PO match", "Purchase order", "hold", f"No PO quoted and {detail}.",
          "Quote the purchase order number.")
    return None


def check_against_po(inv, po, history, f, policy):
    """Line-by-line price, quantity, goods receipt and tax; then cumulative value."""
    tol, pct = policy["rounding_tolerance"], policy["price_tolerance_pct"]
    billed_qty, billed_value = Ledger.billed(history, po["po_number"])
    po_value = round(sum(l["qty"] * l["unit_price"] for l in po["lines"]), 2)
    items = [dict(l) for l in inv["lines"] if l["amount"] is not None]
    rates = {l["gst_rate"] for l in po["lines"]}
    rate = rates.pop() if len(rates) == 1 else None
    if inv["tax_inclusive"] and rate is not None:  # strip GST so we compare like with like
        for item in items:
            item["amount"] = round(item["amount"] / (1 + rate / 100), 2)
            if item["unit_price"] is not None:
                item["unit_price"] = round(item["unit_price"] / (1 + rate / 100), 2)
    net = round(sum(i["amount"] for i in items) - inv["discount"] + inv["charges"], 2)
    if inv["charges"]:
        f.add("PO match", "Extra charges", "hold",
              f"{money(inv['charges'])} of freight or other charges is not on the PO.",
              "Share the agreement that allows these charges.")

    # A bundled invoice (one lump sum, no quantities) can only be accepted if it bills the whole PO.
    bundled = bool(items) and all(i["qty"] is None for i in items)
    pairs, unmatched = _match_lines(items, po)
    if bundled and unmatched and len(items) == 1 and abs(net - po_value) <= tol and not billed_value:
        pairs = [({"description": items[0]["description"], "qty": p["qty"], "unit_price": p["unit_price"],
                   "amount": p["qty"] * p["unit_price"]}, p) for p in po["lines"]]
        unmatched = []
        f.add("PO match", "Bundled billing", "pass", "One lump sum equal to the full, unbilled PO value.")

    whole = [(i, p) for i, p in pairs if i["qty"] is not None or abs(i["amount"] - p["qty"] * p["unit_price"]) <= tol]
    unmatched += [i for i, p in pairs if (i, p) not in whole]
    pairs = whole

    matches, rows, price_issues, qty_issues, grn_issues = [], [], [], [], []
    overcharge, used = 0.0, {}
    for item, line in pairs:
        qty = item["qty"] if item["qty"] is not None else line["qty"]  # lump sum = whole PO line
        price = item["unit_price"] if item["unit_price"] is not None else round(item["amount"] / qty, 2)
        variance = (price - line["unit_price"]) / line["unit_price"] * 100
        overcharge += max(0.0, (price - line["unit_price"]) * qty)
        if variance > pct:
            price_issues.append(f"{line['description']}: {money(price)} vs PO {money(line['unit_price'])} "
                                f"(+{variance:.1f}%)")
        used[line["line_no"]] = used.get(line["line_no"], 0) + qty
        total_qty = billed_qty.get(line["line_no"], 0) + used[line["line_no"]]
        if total_qty > line["qty"]:
            qty_issues.append(f"{line['description']}: {billed_qty.get(line['line_no'], 0):g} already billed + "
                              f"{used[line['line_no']]:g} now = {total_qty:g}, but PO allows {line['qty']:g}")
        elif total_qty > line["received_qty"]:
            grn_issues.append(f"{line['description']}: billing {total_qty:g}, only {line['received_qty']:g} received")
        matches.append({"po_line": line["line_no"], "qty": qty})
        rows.append({"Invoice line": item["description"], "PO line": line["description"], "Qty": qty,
                     "PO qty": line["qty"], "Already billed": billed_qty.get(line["line_no"], 0),
                     "Received": line["received_qty"], "Unit price": price,
                     "PO price": line["unit_price"], "Price diff %": round(variance, 1)})

    def result(check, issues, ok, ask):
        if issues:
            f.add("PO match", check, "hold", "; ".join(issues) + ".", ask)
        else:
            f.add("PO match", check, "pass", ok)

    result("Items on PO", [f"'{i['description']}' is not on {po['po_number']}" for i in unmatched],
           "Every line is on the PO.", "Explain the items not on the purchase order.")
    result("Unit price", price_issues, f"No line is more than {pct:g}% above PO price.",
           "Issue a credit note or revised invoice at PO rates.")
    if overcharge > policy["overcharge_cap"] and not price_issues:
        result("Overcharge cap", [f"small price increases add up to {money(overcharge)}"], "",
               "Revise to PO rates.")
    result("Quantity", qty_issues, "Within PO quantity, counting earlier invoices.",
           "Reduce the quantity to the open PO balance or request a PO amendment.")
    if grn_issues:
        result("Goods received", grn_issues, "", "Share proof of delivery for the balance.")
    else:
        result("Goods received", [], "Quantity billed has been received.", "")
    total_value = round(billed_value + net, 2)
    over = total_value > po_value * (1 + pct / 100) + tol or total_value - po_value > policy["overcharge_cap"]
    result("PO balance",
           [f"{money(billed_value)} billed + {money(net)} now = {money(total_value)} against PO value {money(po_value)}"]
           if over else [], f"{money(total_value)} of {money(po_value)} used after this invoice.",
           "Confirm the remaining PO balance before re-billing.")

    if rate is not None:
        expected = round(net * rate / 100, 2)
        if inv["tax_inclusive"]:
            f.add("Validation", "GST", "pass", f"Tax-inclusive prices; backed out {rate:g}% GST.")
        elif abs((inv["tax"] or 0) - expected) > max(tol, 1.0):
            f.add("Validation", "GST", "hold",
                  f"Tax charged {money(inv['tax'] or 0)}; {rate:g}% of {money(net)} is {money(expected)}.",
                  "Correct the GST amount.")
        else:
            f.add("Validation", "GST", "pass", f"GST matches {rate:g}%.")
    return matches, rows, net


def decide(findings):
    severities = {x["severity"] for x in findings}
    return "REJECTED" if "reject" in severities else "ON_HOLD" if "hold" in severities else "APPROVED"
