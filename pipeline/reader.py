"""Stage: turn a PDF into text. Uses the text layer if there is one, OCR if it is a scan."""
import io
import shutil

import pdfplumber
import pypdfium2 as pdfium

MAX_PAGES = 5
MAX_BYTES = 5 * 1024 * 1024


def ocr_available():
    return shutil.which("tesseract") is not None


def read_pdf(data: bytes) -> dict:
    """Returns {text, method, confidence, pages, error}."""
    out = {"text": "", "method": "none", "confidence": None, "pages": 0, "error": None}
    if len(data) > MAX_BYTES:
        out["error"] = "File is larger than 5 MB."
        return out
    if not data.startswith(b"%PDF"):
        out["error"] = "File is not a PDF."
        return out
    try:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            out["pages"] = len(pdf.pages)
            if out["pages"] > MAX_PAGES:
                out["error"] = f"File has {out['pages']} pages; the limit is {MAX_PAGES}."
                return out
            texts = [(p.extract_text() or "") for p in pdf.pages]
    except Exception as exc:  # damaged or password-protected file
        out["error"] = f"PDF could not be opened ({type(exc).__name__})."
        return out

    # Every page needs real text; one scanned page among typed pages still needs OCR.
    if texts and all(len(t.strip()) >= 40 for t in texts):
        out.update(text="\n".join(texts), method="text layer", confidence=100.0)
        return out

    if not ocr_available():
        out.update(text="\n".join(texts).strip(), method="scan (no local OCR)")
        return out

    import pytesseract

    doc = pdfium.PdfDocument(data)
    pages, confs = [], []
    for page in doc:
        width, height = page.get_size()
        scale = min(300 / 72, 3500 / max(width, height))  # guard against huge pages
        image = page.render(scale=scale).to_pil().convert("L")
        pages.append(pytesseract.image_to_string(image, config="--psm 6"))
        words = pytesseract.image_to_data(image, config="--psm 6",
                                          output_type=pytesseract.Output.DICT)
        confs += [float(c) for c, w in zip(words["conf"], words["text"])
                  if w.strip() and float(c) >= 0]
    out.update(text="\n".join(pages), method="OCR",
               confidence=round(sum(confs) / len(confs), 1) if confs else 0.0)
    return out
