"""Invoice Desk: PDF invoice in, reasoned AP decision out."""
import os
import time
from pathlib import Path

import pandas as pd
import streamlit as st

import make_samples
from pipeline import extract, reader, runner, store
from pipeline.rules import money

st.set_page_config(page_title="Invoice Desk", page_icon="🧾", layout="wide")

SAMPLES = Path(__file__).parent / "samples"
SCENARIOS = {
    "Happy path: clean invoice": "01_happy_path.pdf",
    "Edge 1a: split PO, first invoice": "02a_split_po_part1.pdf",
    "Edge 1b: split PO, second invoice over-bills (run 1a first)": "02b_split_po_part2_overbills.pdf",
    "Edge 2a: original invoice": "03a_original.pdf",
    "Edge 2b: same invoice resent as a scan (run 2a first)": "03b_same_invoice_resent_as_scan.pdf",
    "Edge 3: total matches PO, line prices do not": "04_total_matches_lines_do_not.pdf",
    "Edge 4: invoice number and date missing": "05_missing_number_and_date.pdf",
    "Extra: lump sum, tax inclusive, no PO quoted": "06_bundled_tax_inclusive_no_po.pdf",
    "Extra: vendor bank account changed": "07_changed_bank_account.pdf",
    "Extra: blocked vendor": "08_blocked_vendor.pdf",
}
LABEL = {"APPROVED": "✅ Approved", "ON_HOLD": "⏸️ On hold", "REJECTED": "⛔ Rejected"}
ICON = {"ok": "✅", "warn": "⚠️", "fail": "⛔", "pass": "✅", "hold": "⚠️", "reject": "⛔"}
BOX = {"APPROVED": st.success, "ON_HOLD": st.warning, "REJECTED": st.error}


# Keys set in the host's secrets panel become environment variables for the pipeline.
try:
    for _key in ("GEMINI_API_KEY", "GEMINI_MODEL"):
        if _key in st.secrets:
            os.environ[_key] = str(st.secrets[_key])
except Exception:  # no secrets file: fine, the app runs without AI
    pass


@st.cache_resource
def setup():
    make_samples.build()
    return store.Ledger()


def safe(text):
    """Document text is untrusted: stop it being read as Markdown, HTML or maths."""
    for ch in "\\`*_[]<>$#|~!":
        text = str(text).replace(ch, "\\" + ch)
    return text


def table(rows):
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")


def show_record(record, key):
    status = record["status"]
    BOX[status](f"**{LABEL[status]}** · {safe(record['headline'])}")
    st.markdown(f"**Next step:** {safe(record['next_action'])}")
    problems = [f for f in record["findings"] if f["severity"] != "pass"]
    if problems:
        st.markdown("**Why**")
        for f in problems:
            st.markdown(f"- {ICON[f['severity']]} **{f['check']}:** {safe(f['detail'])}")
    inv = record["invoice"]
    checks, fields, lines, message = st.tabs(["All checks", "What was read", "PO comparison", "Message to vendor"])
    with checks:
        table([{"Result": ICON[f["severity"]], "Area": f["group"], "Check": f["check"], "Detail": f["detail"]}
               for f in record["findings"]])
    with fields:
        st.caption(f"Read by {record['read_method']}; fields extracted by {record['engine']}; {record['seconds']}s.")
        table([{"Field": k.replace("_", " "), "Value": str(v) if v not in (None, "") else "— not found —"}
               for k, v in inv.items() if k not in ("lines", "tax_inclusive")])
        if inv["lines"]:
            table(inv["lines"])
    with lines:
        if record["comparison"]:
            st.caption(f"PO {record['po_number']}. Prices and amounts exclude GST.")
            table(record["comparison"])
        else:
            st.info("No lines could be matched to a purchase order.")
    with message:
        if record["message"]:
            st.caption("Draft only. Nothing is sent automatically.")
            st.text_area("Draft", record["message"], height=220, key=f"msg-{key}", label_visibility="collapsed")
        else:
            st.info("No message needed.")
    for r in record["reviews"]:
        st.markdown(f"**Review:** {LABEL[r['decision']]} by {safe(r['by'])}: {safe(r['note'])}")


ledger = setup()
policy = store.load_policy()

with st.sidebar:
    st.header("🧾 Invoice Desk")
    st.caption("AI and OCR read the invoice. Fixed rules make the decision.")
    st.markdown(f"**Local OCR:** {'available' if reader.ocr_available() else 'not installed'}  \n"
                f"**Gemini:** {'connected' if extract.gemini_key() else 'not configured'}")
    use_ai = st.toggle("Use Gemini when rules cannot read a file", value=bool(extract.gemini_key()),
                       disabled=not extract.gemini_key())
    pace = st.slider("Pause between stages (seconds, for demos)", 0.0, 1.5, 0.5, 0.1)
    st.divider()
    sure = st.checkbox("Confirm reset")
    if st.button("Clear run history", disabled=not sure):
        ledger.reset()
        st.session_state.clear()
        st.rerun()
    st.caption("Test data only: anyone with the link can see uploads.")

run_tab, dash_tab, review_tab, rules_tab = st.tabs(["▶️ Process invoice", "📊 Dashboard", "🧑‍⚖️ Review queue", "📏 Rules and data"])

with run_tab:
    source = st.radio("Input", ["Demo scenario", "Upload a PDF"], horizontal=True)
    data = name = None
    if source == "Demo scenario":
        choice = st.selectbox("Scenario", list(SCENARIOS))
        name = SCENARIOS[choice]
        data = (SAMPLES / name).read_bytes()
        st.download_button("Open this invoice PDF", data, file_name=name, mime="application/pdf")
    else:
        upload = st.file_uploader("Invoice PDF", type="pdf")
        if upload:
            data, name = upload.getvalue(), upload.name

    if st.button("Process invoice", type="primary", disabled=data is None):
        st.session_state.pop("last", None)
        slots = [st.empty() for _ in runner.STAGES]
        for slot, stage in zip(slots, runner.STAGES):
            slot.markdown(f"⬜ {stage}")
        events = runner.run(data, name, ledger=ledger, use_ai=use_ai)
        for i, stage in enumerate(runner.STAGES):
            slots[i].markdown(f"⏳ **{stage}** …")
            event = next(events)
            time.sleep(pace)
            slots[i].markdown(f"{ICON[event['state']]} **{stage}** · {safe(event['summary'])}")
        st.session_state["last"] = event["record"]["id"]
        st.session_state["fresh"] = True

    last = next((r for r in ledger.runs() if r["id"] == st.session_state.get("last")), None)
    if last:
        if not st.session_state.pop("fresh", False):
            for e in last["trace"]:
                st.markdown(f"{ICON[e['state']]} **{e['stage']}** · {safe(e['summary'])}")
        st.divider()
        st.subheader(f"Run #{last['id']}: {safe(last['filename'])}")
        show_record(last, "run")

runs = ledger.runs()

with dash_tab:
    if not runs:
        st.info("No invoices processed yet.")
    else:
        count = {s: sum(r["status"] == s for r in runs) for s in LABEL}
        untouched = sum(r["status"] == "APPROVED" and not r["reviews"] for r in runs)
        approved_value = sum(r["invoice"]["total"] or 0 for r in runs if r["status"] == "APPROVED")
        held_value = sum(r["invoice"]["total"] or 0 for r in runs if r["status"] == "ON_HOLD")
        for col, (label, value) in zip(st.columns(5), [
                ("Invoices", len(runs)), ("Auto-approved", f"{untouched / len(runs):.0%}"),
                ("Waiting for review", count["ON_HOLD"]), ("Approved value", money(approved_value)),
                ("Value on hold", money(held_value))]):
            col.metric(label, value)
        wanted = st.multiselect("Status", list(LABEL), default=list(LABEL), format_func=LABEL.get)
        history = [{"Run": r["id"], "When": r["created"].replace("T", " "), "File": r["filename"],
                    "Vendor": r["invoice"]["vendor_name"], "Invoice": r["invoice"]["invoice_number"],
                    "PO": r["po_number"], "Total": r["invoice"]["total"], "Status": LABEL[r["status"]],
                    "Outcome": r["headline"]} for r in reversed(runs) if r["status"] in wanted]
        table(history)
        if history:
            frame = pd.DataFrame(history)
            # stop spreadsheet programs treating uploaded text as a formula
            frame = frame.map(lambda v: "'" + v if isinstance(v, str) and v[:1] in "=+-@" else v)
            st.download_button("Download CSV", frame.to_csv(index=False), "invoice_runs.csv")
        pick = st.selectbox("Open a run", [r["id"] for r in reversed(runs)],
                            format_func=lambda i: next(f"#{r['id']} · {r['filename']} · {LABEL[r['status']]}"
                                                       for r in runs if r["id"] == i))
        chosen = next(r for r in runs if r["id"] == pick)
        with st.expander("Audit trail and details", expanded=False):
            for e in chosen["trace"]:
                st.markdown(f"{ICON[e['state']]} **{e['stage']}** · {safe(e['summary'])}")
            show_record(chosen, "dash")
    st.subheader("Purchase order balances")
    balances = []
    for number, po in store.load_pos().items():
        value = sum(l["qty"] * l["unit_price"] for l in po["lines"])
        _, billed = ledger.billed(runs, number)
        balances.append({"PO": number, "PO value (ex GST)": value, "Approved so far": billed,
                         "Used %": round(billed / value * 100, 1)})
    st.dataframe(pd.DataFrame(balances), hide_index=True, width="stretch",
                 column_config={"Used %": st.column_config.ProgressColumn(min_value=0, max_value=100, format="%.0f%%")})

with review_tab:
    if "review_note" in st.session_state:
        st.success(st.session_state.pop("review_note"))
    queue = [r for r in runs if r["status"] == "ON_HOLD"]
    if not queue:
        st.info("Nothing is waiting for review.")
    else:
        pick = st.selectbox("Held invoices", [r["id"] for r in queue],
                            format_func=lambda i: next(f"#{r['id']} · {r['invoice']['vendor_name']} · "
                                                       f"{money(r['invoice']['total'])}" for r in queue if r["id"] == i))
        item = next(r for r in queue if r["id"] == pick)
        show_record(item, "review")
        st.divider()
        with st.form("review", clear_on_submit=True):
            who = st.text_input("Your name")
            note = st.text_input("Reason for your decision")
            yes, no = st.columns(2)
            approve = yes.form_submit_button("Approve despite the flags")
            reject = no.form_submit_button("Reject")
        if approve or reject:
            error = runner.review(ledger, pick, approve, who, note)
            if error:
                st.error(error)
            else:
                st.session_state["review_note"] = f"Run #{pick} {'approved' if approve else 'rejected'}."
                st.rerun()

with rules_tab:
    st.markdown(f"""
**Reject** (never pay): blocked vendor, or an invoice already approved.

**Hold** (a person decides): anything missing or unreadable; totals that do not add up; unknown vendor;
GSTIN or bank account mismatch; no reliable PO; items not on the PO; unit price more than
{policy['price_tolerance_pct']:g}% above PO; total overcharge above {money(policy['overcharge_cap'])};
billing beyond ordered or received quantity; PO value exceeded; wrong GST; invoice above
{money(policy['manager_approval_above'])}.

**Approve:** every check passes. Only approved invoices use up PO balance.
""")
    st.subheader("Approved vendor master")
    table(store.load_vendors())
    st.subheader("Purchase orders")
    table([line for po in store.load_pos().values() for line in po["lines"]])
    st.subheader("Policy settings")
    st.json(policy)
