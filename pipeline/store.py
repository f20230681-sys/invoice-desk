"""SQLite ledger: every run, its decision and audit trail. Also loads the master data."""
import csv
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"


def load_vendors():
    with open(DATA / "vendors.csv", newline="") as f:
        return list(csv.DictReader(f))


def load_pos():
    pos = {}
    with open(DATA / "purchase_orders.csv", newline="") as f:
        for row in csv.DictReader(f):
            for key in ("qty", "unit_price", "gst_rate", "received_qty"):
                row[key] = float(row[key])
            row["line_no"] = int(row["line_no"])
            po = pos.setdefault(row["po_number"], {"po_number": row["po_number"],
                                                   "vendor_id": row["vendor_id"], "lines": []})
            po["lines"].append(row)
    return pos


def load_policy():
    return json.loads((DATA / "policy.json").read_text())


class Ledger:
    def __init__(self, path=None):
        self.path = str(path or os.environ.get("INVOICE_DB", DATA / "ledger.db"))
        with self.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS runs(
                id INTEGER PRIMARY KEY AUTOINCREMENT, created TEXT, filename TEXT,
                status TEXT, record TEXT)""")

    @contextmanager
    def db(self):
        conn = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def locked(self):
        """One writer at a time, so two uploads cannot both spend the same PO balance."""
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise

    def runs(self, db=None):
        query = "SELECT id, created, filename, status, record FROM runs ORDER BY id"
        if db is None:
            with self.db() as own:
                rows = own.execute(query).fetchall()
        else:
            rows = db.execute(query).fetchall()
        return [dict(json.loads(r[4]), id=r[0], created=r[1], filename=r[2], status=r[3]) for r in rows]

    def add(self, db, filename, status, record):
        cur = db.execute("INSERT INTO runs(created, filename, status, record) VALUES(?,?,?,?)",
                         (datetime.now().isoformat(timespec="seconds"), filename, status,
                          json.dumps(record)))
        return cur.lastrowid

    def update(self, db, run_id, status, record):
        record = {k: v for k, v in record.items() if k not in ("id", "created", "filename", "status")}
        db.execute("UPDATE runs SET status=?, record=? WHERE id=?", (status, json.dumps(record), run_id))

    def reset(self):
        with self.db() as db:
            db.execute("DELETE FROM runs")

    @staticmethod
    def billed(runs, po_number):
        """Quantity and value already approved against a PO, per PO line."""
        qty, value = {}, 0.0
        for run in runs:
            if run["status"] != "APPROVED" or run.get("po_number") != po_number:
                continue
            value += run.get("net_amount") or 0
            for match in run.get("matches", []):
                qty[match["po_line"]] = qty.get(match["po_line"], 0) + match["qty"]
        return qty, round(value, 2)
