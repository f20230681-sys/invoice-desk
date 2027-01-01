import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import make_samples
from pipeline import extract, reader, rules, runner, store

TODAY = date(2027, 1, 4)
FILES = make_samples.build(TODAY)


@pytest.fixture
def ledger(tmp_path):
    return store.Ledger(tmp_path / "t.db")


def go(name, ledger):
    return runner.process(FILES[name], name, ledger=ledger, today=TODAY, use_ai=False)


def flags(record):
    return {f["check"] for f in record["findings"] if f["severity"] != "pass"}


def test_happy_path(ledger):
    r = go("01_happy_path.pdf", ledger)
    assert r["status"] == "APPROVED" and not flags(r) and r["invoice"]["total"] == 39176


def test_split_po_is_caught_on_the_second_part(ledger):
    assert go("02a_split_po_part1.pdf", ledger)["status"] == "APPROVED"
    r = go("02b_split_po_part2_overbills.pdf", ledger)
    assert r["status"] == "ON_HOLD" and {"Quantity", "PO balance"} <= flags(r)


@pytest.mark.skipif(not reader.ocr_available(), reason="needs tesseract")
def test_rescanned_duplicate_is_rejected(ledger):
    go("03a_original.pdf", ledger)
    r = go("03b_same_invoice_resent_as_scan.pdf", ledger)
    assert r["status"] == "REJECTED" and "Duplicate invoice" in flags(r) and "Bank account" not in flags(r)


def test_offsetting_line_errors(ledger):
    r = go("04_total_matches_lines_do_not.pdf", ledger)
    assert r["status"] == "ON_HOLD" and flags(r) == {"Unit price"}
    assert r["invoice"]["subtotal"] == 1000 * 40 + 500 * 60  # total really does match the PO


def test_missing_fields_are_asked_for_not_guessed(ledger):
    r = go("05_missing_number_and_date.pdf", ledger)
    assert r["status"] == "ON_HOLD" and r["invoice"]["invoice_number"] is None
    assert "invoice number, invoice date" in r["message"]


def test_inferred_po_tax_inclusive_bundle(ledger):
    r = go("06_bundled_tax_inclusive_no_po.pdf", ledger)
    assert r["status"] == "APPROVED" and r["po_number"] == "PO-2026-1005" and r["net_amount"] == 85000


def test_bank_change_holds_without_tipping_off_sender(ledger):
    r = go("07_changed_bank_account.pdf", ledger)
    assert r["status"] == "ON_HOLD" and flags(r) == {"Bank account"}
    assert r["message"].startswith("No vendor message")


def test_blocked_vendor(ledger):
    assert go("08_blocked_vendor.pdf", ledger)["status"] == "REJECTED"


def test_same_file_twice(ledger):
    go("01_happy_path.pdf", ledger)
    assert go("01_happy_path.pdf", ledger)["status"] == "REJECTED"


@pytest.mark.parametrize("data", [b"hello", b"%PDF-1.4 broken", b""])
def test_bad_files_are_held_not_crashed(ledger, data):
    r = runner.process(data, "bad.pdf", ledger=ledger, today=TODAY, use_ai=False)
    assert r["status"] == "ON_HOLD"


def test_review_needs_reason_and_cannot_double_approve(ledger):
    held = go("07_changed_bank_account.pdf", ledger)
    assert runner.review(ledger, held["id"], True, "A", "") is not None
    assert runner.review(ledger, held["id"], True, "AP lead", "Verified by phone") is None
    assert ledger.runs()[0]["status"] == "APPROVED"
    assert runner.review(ledger, held["id"], True, "AP lead", "again") is not None


def test_review_cannot_approve_without_number(ledger):
    held = go("05_missing_number_and_date.pdf", ledger)
    assert "Cannot approve" in runner.review(ledger, held["id"], True, "A", "ok")


def test_normalisers():
    assert rules.norm_invoice_no("NIT/0457") == rules.norm_invoice_no("nit-457")
    assert rules.norm_invoice_no("KOS/1/12") != rules.norm_invoice_no("KOS/11/2")
    assert rules.money(1234567.5) == "₹12,34,567.50"
    assert rules.similarity("Steel mounting bracket 40mm", "Steel mounting bracket 60mm") == 0


def test_ai_cannot_invent_values():
    ai = extract.normalise({"invoice_number": "X-99", "total": "500"})
    assert extract.ungrounded_fields(ai, "Total 500.00") == ["invoice_number"]


# ---- regressions found by independent stress-testing ----
def chair_invoice(extra=(), rows=("Ergonomic office chair 10 6,200.00 62,000.00",), title="TAX INVOICE",
                  number="KOS/9001", total="73,160.00", between=()):
    import io
    from reportlab.pdfgen import canvas
    text = ["Kaveri Office Supplies Pvt Ltd", "GSTIN: 36AABCK1234L1Z5", title, f"Invoice No: {number}",
            "Invoice Date: 30-12-2026", "PO Number: PO-2026-1006", "Description Qty Rate Amount", *rows,
            "Subtotal 62,000.00", *between, "IGST @ 18% 11,160.00", f"Grand Total {total}", *extra]
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    for i, line in enumerate(text):
        c.drawString(40, 800 - 18 * i, line)
    c.save()
    return buf.getvalue()


def check(ledger, **kwargs):
    return runner.process(chair_invoice(**kwargs), "x.pdf", ledger=ledger, today=TODAY, use_ai=False)


def test_baseline_chair_invoice_approves(ledger):
    assert check(ledger)["status"] == "APPROVED"


@pytest.mark.parametrize("unit", ["Set", "Kg", "Nos.", "Each", "Pack"])
def test_unit_word_cannot_hide_overcharge(ledger, unit):
    r = check(ledger, rows=(f"Ergonomic office chair 5 {unit} 12,400.00 62,000.00",))
    assert r["status"] == "ON_HOLD" and "Unit price" in flags(r)


@pytest.mark.parametrize("footer", [
    ("Bank A/c No: 7799-0011-2233-44",), ("Account Number (new): 77990011223344",),
    ("Bank: HDFC A/c: HDFC0001234 77990011223344",),
    ("Bank A/c No: 50100234567811", "Please note our new A/c No: 77990011223344")])
def test_changed_account_in_any_wording(ledger, footer):
    assert "Bank account" in flags(check(ledger, extra=footer))


def test_advance_paid_is_held(ledger):
    r = check(ledger, extra=("Less: Advance paid 50,000.00", "Balance Due 23,160.00"))
    assert r["status"] == "ON_HOLD"


@pytest.mark.parametrize("title", ["PROFORMA INVOICE", "CREDIT NOTE"])
def test_non_invoices_are_held(ledger, title):
    assert "Document type" in flags(check(ledger, title=title))


@pytest.mark.parametrize("item", ["Ergonomic office chair armrest", "Ergonomic office chair repair"])
def test_different_item_is_not_matched(ledger, item):
    assert "Items on PO" in flags(check(ledger, rows=(f"{item} 10 6,200.00 62,000.00",)))


def test_similar_numbers_are_not_duplicates(ledger):
    five = ("Ergonomic office chair 10 6,200.00 62,000.00",)
    assert check(ledger, number="KOS/1/12", rows=five)["status"] == "APPROVED"
    r = check(ledger, number="KOS/11/2", rows=five)
    assert r["status"] != "REJECTED"


@pytest.mark.parametrize("extra", [("Total GST 11,160.00",), ("Total Qty 10",),
                                   ("Freight on returns is not inclusive of GST",)])
def test_common_footers_do_not_break_a_good_invoice(ledger, extra):
    assert check(ledger, extra=extra)["status"] == "APPROVED"


def test_eway_bill_number_is_not_the_invoice_number(ledger):
    r = check(ledger, title="E-Way Bill No: 181000111222")
    assert r["invoice"]["invoice_number"] == "KOS/9001"


def test_freight_gives_a_clear_reason(ledger):
    data_flags = flags(check(ledger, between=("Freight 500.00",), total="73,660.00"))
    assert "Extra charges" in data_flags and "Arithmetic" not in data_flags


def test_part_lump_sum_is_not_treated_as_whole_line(ledger):
    import io
    from reportlab.pdfgen import canvas
    buf = io.BytesIO(); c = canvas.Canvas(buf)
    for i, t in enumerate(["Kaveri Office Supplies Pvt Ltd", "GSTIN: 36AABCK1234L1Z5", "Invoice No: K-1",
                           "Invoice Date: 30-12-2026", "PO Number: PO-2026-1006", "Description Amount",
                           "Ergonomic office chair 62,000.00", "Subtotal 62,000.00", "IGST 11,160.00",
                           "Grand Total 73,160.00"]):
        c.drawString(40, 800 - 18 * i, t)
    c.save()
    r = runner.process(buf.getvalue(), "l.pdf", ledger=ledger, today=TODAY, use_ai=False)
    assert r["status"] == "ON_HOLD"


@pytest.mark.parametrize("footer", [("Less: Deposit received 50,000.00",), ("Paid 50,000.00",),
                                    ("Net balance 23,160.00",), ("Remit to: HDFC Bank 77990011223344",),
                                    ("Bank Account Details", "Number: 77990011223344"),
                                    ("This is not a tax invoice.",),
                                    ("UPI ID: 9876543210@okaxis",)])
def test_more_payment_wording_is_held(ledger, footer):
    assert check(ledger, extra=footer)["status"] == "ON_HOLD"


@pytest.mark.parametrize("title", ["PERFORMA INVOICE", "CREDIT MEMO", "Kaveri - PROFORMA INVOICE",
                                   "SALES ORDER", "ORDER CONFIRMATION"])
def test_more_non_invoice_titles(ledger, title):
    assert "Document type" in flags(check(ledger, title=title))


def test_harmless_description_variants_still_match():
    assert rules.similarity("Supply of Ergonomic office chair HSN 9401", "Ergonomic office chair") == 1


def test_ocr_lookalike_number_is_held(ledger):
    assert check(ledger, number="NIT/0457")["status"] == "APPROVED"
    assert "Possible duplicate" in flags(check(ledger, number="N1T/457"))
