"""Generates the fictional test invoices in samples/. Dates are set relative to today."""
import io
import random
from datetime import date, timedelta
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageFilter
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

OUT = Path(__file__).parent / "samples"
W, H = A4


def amt(x):
    return f"{x:,.2f}"


def draw(layout, vendor, gstin, bank, number, dated, po, lines, inclusive=False):
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    y = H - 60

    def text(x, s, size=11, bold=False, right=False):
        c.setFont("Helvetica-Bold" if bold else "Helvetica", size)
        (c.drawRightString if right else c.drawString)(x, y, s)

    text(50, vendor, 17, True); y -= 18
    text(50, f"GSTIN: {gstin}", 10); y -= 30
    text(50, "TAX INVOICE" if layout == "classic" else "INVOICE", 13, True); y -= 22
    meta = []
    if number:
        meta.append(f"{'Invoice No' if layout == 'classic' else 'Bill No.'}: {number}")
    if dated:
        meta.append(f"{'Invoice Date' if layout == 'classic' else 'Dated'}: "
                    f"{dated.strftime('%d-%m-%Y' if layout == 'classic' else '%d %b %Y')}")
    if po:
        meta.append(f"{'PO Number' if layout == 'classic' else 'Order Ref'}: {po}")
    for m in meta:
        text(50, m); y -= 16
    y -= 6
    text(50, "Bill To: Example Manufacturing Ltd, Hyderabad"); y -= 30

    columns = (370, 460, 545)
    bundled = all(q is None for _, q, _ in lines)
    text(50, "Description", bold=True)
    if not bundled:
        text(columns[0], "Qty", bold=True, right=True)
        text(columns[1], "Rate", bold=True, right=True)
    text(columns[2], "Amount", bold=True, right=True)
    y -= 6; c.line(50, y, 545, y); y -= 18
    subtotal = 0
    for desc, qty, price in lines:
        value = price if qty is None else qty * price
        subtotal += value
        text(50, desc)
        if qty is not None:
            text(columns[0], f"{qty}", right=True)
            text(columns[1], amt(price), right=True)
        text(columns[2], amt(value), right=True)
        y -= 18
    c.line(50, y + 8, 545, y + 8); y -= 12

    def total_row(label, value, bold=False):
        nonlocal y
        text(330, label, bold=bold); text(545, amt(value), bold=bold, right=True); y -= 18

    if inclusive:
        total_row("Total", subtotal, True)
        text(50, "All prices are inclusive of GST @ 18%.", 10); y -= 20
    else:
        tax = round(subtotal * 0.18, 2)
        total_row("Subtotal", subtotal)
        if layout == "classic":
            total_row("CGST @ 9%", round(tax / 2, 2)); total_row("SGST @ 9%", round(tax / 2, 2))
        else:
            total_row("IGST @ 18%", tax)
        total_row("Grand Total", subtotal + tax, True)
    y -= 30
    text(50, f"Bank A/c No: {bank}"); y -= 60
    text(50, "Fictional sample generated for software testing.", 8)
    c.save()
    return buf.getvalue()


def as_scan(pdf_bytes, seed=7):
    """Flatten to a slightly tilted, noisy image-only PDF."""
    image = pdfium.PdfDocument(pdf_bytes)[0].render(scale=200 / 72).to_pil().convert("L")
    image = image.rotate(0.5, resample=Image.BICUBIC, fillcolor=255).filter(ImageFilter.GaussianBlur(0.4))
    rng, px = random.Random(seed), image.load()
    for _ in range(6000):
        px[rng.randrange(image.width), rng.randrange(image.height)] = rng.randrange(90, 200)
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    c.drawImage(ImageReader(image), 0, 0, W, H)
    c.save()
    return buf.getvalue()


def build(today=None):
    today = today or date.today()
    d = today - timedelta(days=5)
    kaveri = ("Kaveri Office Supplies Pvt Ltd", "36AABCK1234L1Z5", "50100234567811")
    deccan = ("Deccan Steel Fabricators", "36AACFD5678M1Z2", "91802004567123")
    nimbus = ("Nimbus IT Services LLP", "27AAEFN4321K1Z9", "00260200011223")
    malabar = ("Malabar Packaging Co", "32AAGCM8765P1Z4", "10450100098765")
    sahyadri = ("Sahyadri Facility Services", "27AAHCS2468Q1Z7", "39120500001234")
    orion = ("Orion Traders", "29AAJCO1357R1Z1", "60210100054321")
    nim = [("Annual antivirus licence per seat", 150, 900)]
    files = {
        "01_happy_path.pdf": draw("classic", *kaveri, "KOS/2611", d, "PO-2026-1001",
                                  [("A4 copier paper 75 GSM ream", 100, 260), ("Whiteboard marker box of 10", 40, 180)]),
        "02a_split_po_part1.pdf": draw("modern", *deccan, "DSF-118", d, "PO-2026-1002",
                                       [("Steel mounting bracket 40mm", 120, 850)]),
        "02b_split_po_part2_overbills.pdf": draw("modern", *deccan, "DSF-124", d + timedelta(days=2), "PO-2026-1002",
                                                 [("Steel mounting bracket 40mm", 100, 850)]),
        "03a_original.pdf": draw("classic", *nimbus, "NIT/0457", d, "PO-2026-1003", nim),
        "03b_same_invoice_resent_as_scan.pdf": as_scan(draw("modern", *nimbus, "NIT-457", d, "PO-2026-1003", nim)),
        "04_total_matches_lines_do_not.pdf": draw("classic", *malabar, "MPC-903", d, "PO-2026-1004",
                                                  [("Corrugated carton 5 ply", 1000, 46), ("BOPP packing tape roll", 500, 48)]),
        "05_missing_number_and_date.pdf": draw("modern", *kaveri, None, None, "PO-2026-1006",
                                               [("Ergonomic office chair", 10, 6200)]),
        "06_bundled_tax_inclusive_no_po.pdf": draw("modern", *sahyadri, "SFS/DEC/26", d, None,
                                                   [("Housekeeping services December 2026", None, 100300)], inclusive=True),
        "07_changed_bank_account.pdf": draw("classic", *kaveri[:2], "77990011223344", "KOS/2650", d, "PO-2026-1006",
                                            [("Ergonomic office chair", 5, 6200)]),
        "08_blocked_vendor.pdf": draw("classic", *orion, "OT-55", d, "PO-2026-1007",
                                      [("LED tube light 20W", 300, 210)]),
    }
    OUT.mkdir(exist_ok=True)
    for name, data in files.items():
        (OUT / name).write_bytes(data)
    return files


if __name__ == "__main__":
    print("\n".join(build()))
