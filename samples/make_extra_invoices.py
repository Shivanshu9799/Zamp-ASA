"""Generates the 'Extra' demo invoices (07-12): independent of the core set and of each other.

Every invoice has its own vendor + PO in backend/seed (V006-V009, PO-2026-1101..1105), so they can be run in ANY
order and in any combination with 01-06 without changing each other's result.

Run:  python samples/make_extra_invoices.py        (needs reportlab; the scan also needs pillow + pypdfium2)
Writes: samples/<file>.pdf, samples/truth/<file>.pdf.json, and the matching entries in samples/manifest.json.
PDFs are written with reportlab's invariant mode, so regenerating gives byte-identical files (the extraction
cache is keyed by the file's SHA-256 - do not regenerate casually; run backend/scripts_warm_cache.py --live after).
"""
from __future__ import annotations

import io
import json
from decimal import ROUND_HALF_UP, Decimal as D
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

HERE = Path(__file__).resolve().parent
W, H = A4
BUYER = {"name": "Meridian Foods Pvt. Ltd.", "addr": ["Plot 14, MIDC Andheri East", "Mumbai - 400093, Maharashtra"],
         "gstin": "27AABCM4455R1Z9", "pos": "Maharashtra (27)"}


def q2(x: D) -> D:
    return x.quantize(D("0.01"), ROUND_HALF_UP)


def money(x: D) -> str:
    s = f"{q2(x):.2f}"
    w, f = s.split(".")
    if len(w) > 3:
        head, tail, parts = w[:-3], w[-3:], []
        while len(head) > 2:
            parts.insert(0, head[-2:]); head = head[:-2]
        if head:
            parts.insert(0, head)
        w = ",".join(parts) + "," + tail
    return f"{w}.{f}"


_ONES = "Zero One Two Three Four Five Six Seven Eight Nine Ten Eleven Twelve Thirteen Fourteen Fifteen Sixteen Seventeen Eighteen Nineteen".split()
_TENS = "_ _ Twenty Thirty Forty Fifty Sixty Seventy Eighty Ninety".split()


def _words(n: int) -> str:
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + ("-" + _ONES[n % 10] if n % 10 else "")
    if n < 1000:
        return _ONES[n // 100] + " Hundred" + (" " + _words(n % 100) if n % 100 else "")
    for div, name in ((10_000_000, "Crore"), (100_000, "Lakh"), (1000, "Thousand")):
        if n >= div:
            return _words(n // div) + f" {name}" + (" " + _words(n % div) if n % div else "")
    return ""


def in_words(x: D) -> str:
    rupees, paise = int(x), int((x - int(x)) * 100)
    return f"Rupees {_words(rupees)}" + (f" and {_words(paise)} Paise" if paise else "") + " Only"


# ----------------------------------------------------------------------------------------------- specs
def line(desc, hsn, qty, uom, rate, gst, sku=None):
    q, r = D(str(qty)), D(str(rate))
    return {"desc": desc, "hsn": hsn, "qty": q, "uom": uom, "rate": r, "amount": q2(q * r), "gst": D(str(gst)), "sku": sku}


V = {
    "V006": dict(name="Sahyadri Office Supplies LLP", gstin="27AAHFS4410B1Z3", pan="AAHFS4410B", state="27",
                 addr=["Shop 4, Laxmi Road", "Pune - 411030, Maharashtra"], email="sales@sahyadri-office.example",
                 bank=("Bank of Baroda", "29810100012345", "BARB0KOTHRU")),
    "V007": dict(name="Deccan Precision Tools", gstin="27AAACD2299E1Z7", pan="AAACD2299E", state="27",
                 addr=["B-18, Chakan Industrial Area", "Pune - 410501, Maharashtra"], email="accounts@deccan-tools.example",
                 bank=("Kotak Mahindra Bank", "4512883377", "KKBK0001234")),
    "V008": dict(name="Lotus Facility Services", gstin="27AABFL5566G1Z2", pan="AABFL5566G", state="27",
                 addr=["202, Orchid Plaza, Thane West", "Thane - 400601, Maharashtra"], email="billing@lotusfacility.example",
                 bank=("Axis Bank", "917010055667788", "UTIB0000789")),
    "V009": dict(name="Himalaya Print & Pack Pvt. Ltd.", gstin="07AACCH3344K1Z8", pan="AACCH3344K", state="07",
                 addr=["Plot 21, Okhla Industrial Area Phase II", "New Delhi - 110020"], email="accounts@himalayapack.example",
                 bank=("Punjab National Bank", "0381002100045678", "PUNB0038100")),
    "UNK": dict(name="Quick Fix Traders", gstin="27AAUFQ0001A1Z0", pan="AAUFQ0001A", state="27",
                addr=["Shop 9, Dadar Market", "Mumbai - 400014, Maharashtra"], email="quickfix.traders@mailbox.example",
                bank=("Yes Bank", "003461900012345", "YESB0000034")),
}

SPECS = [
    dict(file="07_multislab_sahyadri_0614.pdf", vendor="V006", style="navy", layout="band", order=9, group="Extra",
         label="Two GST slabs", title="Two GST slabs, 3-way match", expected="APPROVE",
         blurb="Paper at 12% and toner at 18% on one invoice: tax is checked per slab, then 3-way matched.",
         inv_no="SAH/2026/0614", inv_date="2026-11-18", due="2026-12-18", terms="Net 30 days",
         po="PO-2026-1101", po_date="2026-10-20", intra=True,
         lines=[line("A4 copier paper 75 GSM (ream)", "4802", 200, "REAM", "240.00", 12),
                line("Laser toner cartridge 12A compatible", "8443", 20, "NOS", "3150.00", 18)],
         note="Delivered against GRN dated 10-Nov-2026"),
    dict(file="08_pricehike_deccan_1187.pdf", vendor="V007", style="orange", layout="plain", order=10, group="Extra",
         label="Price above PO", title="Unit price 6% above the PO", expected="PENDING",
         blurb="Rate is 1,325 against 1,250 on the PO: price check (R11) and the PO value (R13) both fire.",
         inv_no="DPT/1187", inv_date="2026-11-20", due="2026-12-20", terms="Net 30 days",
         po="PO-2026-1102", po_date="2026-10-25", intra=True,
         lines=[line("Carbide end mill 10 mm 4-flute", "8207", 40, "NOS", "1325.00", 18)],
         note="Price revised w.e.f. 01-Nov-2026"),
    dict(file="09_mathserror_lotus_047.pdf", vendor="V008", style="green", layout="band", order=11, group="Extra",
         label="Total does not add up", title="Printed total is wrong by ₹220", expected="PENDING",
         blurb="Everything else is right, but subtotal + GST ≠ the printed total: arithmetic check (R03).",
         inv_no="LFS-2611-047", inv_date="2026-11-30", due="2026-12-30", terms="Net 30 days",
         po="PO-2026-1103", po_date="2026-10-30", intra=True,
         lines=[line("Housekeeping & facility services – Nov 2026", "9987", 1, "MONTH", "42000.00", 18)],
         total_override=D("49780.00"), note="Service period 01-Nov-2026 to 30-Nov-2026"),
    dict(file="10_unknownvendor_quickfix_118.pdf", vendor="UNK", style="mono", layout="plain", order=12, group="Extra",
         label="Unknown vendor", title="Vendor not in the master", expected="REJECT",
         blurb="Neither the GSTIN nor the name is in the vendor master and there is no PO: rejected.",
         inv_no="QFT/118", inv_date="2026-11-25", due="2026-12-10", terms="Net 15 days",
         po=None, po_date=None, intra=True,
         lines=[line("Ergonomic office chair, mesh back", "9401", 12, "NOS", "4100.00", 18)],
         note="As discussed on phone with your purchase team"),
    dict(file="11_wrongbuyer_himalaya_2290.pdf", vendor="V009", style="purple", layout="band", order=13, group="Extra",
         label="Wrong addressee", title="Addressed to another company", expected="PENDING",
         blurb="Perfect PO, goods receipt and IGST, but the bill-to is Sunrise Beverages: addressee check (R16).",
         inv_no="HPP/26/2290", inv_date="2026-11-22", due="2026-12-22", terms="Net 30 days",
         po="PO-2026-1104", po_date="2026-10-28", intra=False,
         bill_to={"name": "Sunrise Beverages Pvt. Ltd.", "addr": ["88 Link Road, Bandra West", "Mumbai - 400050, Maharashtra"],
                  "gstin": "27AABCS7766Q1Z1", "pos": "Maharashtra (27)"},
         lines=[line("Printed mono carton 120x80x60 mm", "4819", 5000, "NOS", "9.50", 18)],
         note="Delivered against GRN dated 15-Nov-2026"),
    dict(file="12_scanned_sahyadri_0631.pdf", vendor="V006", style="navy", layout="plain", order=14, group="Extra",
         label="Scanned invoice", title="Scan (no text layer)", expected="APPROVE", scanned=True,
         blurb="A photographed/scanned copy: read from the image alone, so there is no text layer to cross-check.",
         inv_no="SAH/2026/0631", inv_date="2026-11-24", due="2026-12-24", terms="Net 30 days",
         po="PO-2026-1105", po_date="2026-11-02", intra=True,
         lines=[line("Whiteboard marker, black", "9608", 300, "NOS", "28.00", 18)],
         note="Delivered against GRN dated 20-Nov-2026"),
]

STYLES = {"navy": "#14365d", "orange": "#b4531a", "green": "#1f6b4a", "mono": "#222222", "purple": "#4a2f7a"}


def compute(spec):
    v = V[spec["vendor"]]
    sub = sum((l["amount"] for l in spec["lines"]), D("0"))
    by_rate: dict[D, D] = {}
    for l in spec["lines"]:
        by_rate[l["gst"]] = by_rate.get(l["gst"], D("0")) + l["amount"]
    taxes = []
    if spec["intra"]:
        for r, base in sorted(by_rate.items()):
            half = q2(base * r / 2 / 100)
            taxes.append(("CGST", r / 2, half))
        for r, base in sorted(by_rate.items()):
            half = q2(base * r / 2 / 100)
            taxes.append(("SGST", r / 2, half))
    else:
        for r, base in sorted(by_rate.items()):
            taxes.append(("IGST", r, q2(base * r / 100)))
    tax_total = sum((t[2] for t in taxes), D("0"))
    total = spec.get("total_override") or (sub + tax_total)
    return v, sub, taxes, tax_total, total


def draw(spec, c):
    v, sub, taxes, tax_total, total = compute(spec)
    accent = colors.HexColor(STYLES[spec["style"]])
    grey, light = colors.HexColor("#555555"), colors.HexColor("#eef0f3")
    bill = spec.get("bill_to", BUYER)
    c.setTitle(f"Tax Invoice {spec['inv_no']}")
    if spec["layout"] == "band":
        c.setFillColor(accent); c.rect(0, H - 38 * mm, W, 38 * mm, stroke=0, fill=1)
        c.setFillColor(colors.white)
        c.setFont("Helvetica-Bold", 19); c.drawString(15 * mm, H - 17 * mm, v["name"].upper())
        c.setFont("Helvetica", 8.5)
        c.drawString(15 * mm, H - 24 * mm, ", ".join(v["addr"]))
        c.drawString(15 * mm, H - 29 * mm, f"GSTIN: {v['gstin']}   |   PAN: {v['pan']}   |   {v['email']}")
        c.setFont("Helvetica-Bold", 15); c.drawRightString(W - 15 * mm, H - 17 * mm, "TAX INVOICE")
        top = H - 50 * mm
    else:
        c.setFillColor(accent); c.setFont("Helvetica-Bold", 20); c.drawString(15 * mm, H - 20 * mm, "TAX INVOICE")
        c.setFont("Helvetica-Bold", 12); c.setFillColor(colors.black); c.drawString(15 * mm, H - 29 * mm, v["name"])
        c.setFont("Helvetica", 8.5); c.setFillColor(grey)
        c.drawString(15 * mm, H - 34 * mm, ", ".join(v["addr"]))
        c.drawString(15 * mm, H - 39 * mm, f"GSTIN: {v['gstin']}  |  PAN: {v['pan']}  |  {v['email']}")
        c.setStrokeColor(accent); c.setLineWidth(1.2); c.line(15 * mm, H - 43 * mm, W - 15 * mm, H - 43 * mm)
        top = H - 54 * mm
    meta = [("Invoice No.", spec["inv_no"]), ("Invoice Date", _d(spec["inv_date"])),
            ("Your PO No.", spec["po"] or "—"), ("PO Date", _d(spec["po_date"]) if spec["po_date"] else "—"),
            ("Payment Terms", spec["terms"]), ("Due Date", _d(spec["due"]))]
    for i, (k, val) in enumerate(meta):
        x = 15 * mm + (i % 2) * 58 * mm
        yy = top - (i // 2) * 11 * mm
        c.setFont("Helvetica", 7.5); c.setFillColor(grey); c.drawString(x, yy, k.upper())
        c.setFont("Helvetica-Bold", 10); c.setFillColor(colors.black); c.drawString(x, yy - 5 * mm, val)
    bx = 136 * mm
    c.setFillColor(light); c.roundRect(bx - 4 * mm, top - 28 * mm, 66 * mm, 36 * mm, 2 * mm, stroke=0, fill=1)
    c.setFillColor(grey); c.setFont("Helvetica", 7.5); c.drawString(bx, top + 3 * mm, "BILLED TO")
    c.setFillColor(colors.black); c.setFont("Helvetica-Bold", 9.5); c.drawString(bx, top - 2 * mm, bill["name"])
    c.setFont("Helvetica", 8)
    for i, t in enumerate(bill["addr"] + [f"GSTIN: {bill['gstin']}", f"Place of supply: {bill['pos']}"]):
        c.drawString(bx, top - 7.5 * mm - i * 4.6 * mm, t)
    # ---- table
    ty = top - 46 * mm
    c.setFillColor(accent); c.rect(15 * mm, ty, 180 * mm, 8 * mm, stroke=0, fill=1)
    c.setFillColor(colors.white); c.setFont("Helvetica-Bold", 8)
    c.drawString(16.5 * mm, ty + 2.6 * mm, "#"); c.drawString(22 * mm, ty + 2.6 * mm, "DESCRIPTION")
    c.drawString(90 * mm, ty + 2.6 * mm, "HSN"); c.drawRightString(116 * mm, ty + 2.6 * mm, "QTY")
    c.drawString(119 * mm, ty + 2.6 * mm, "UOM"); c.drawRightString(150 * mm, ty + 2.6 * mm, "RATE")
    c.drawRightString(162 * mm, ty + 2.6 * mm, "GST%"); c.drawRightString(194 * mm, ty + 2.6 * mm, "AMOUNT")
    y = ty - 8 * mm
    c.setFillColor(colors.black)
    for i, l in enumerate(spec["lines"], 1):
        c.setFont("Helvetica", 8.5)
        c.drawString(16.5 * mm, y + 2 * mm, str(i)); c.drawString(22 * mm, y + 2 * mm, l["desc"])
        c.drawString(90 * mm, y + 2 * mm, l["hsn"]); c.drawRightString(116 * mm, y + 2 * mm, f"{l['qty']:g}")
        c.drawString(119 * mm, y + 2 * mm, l["uom"]); c.drawRightString(150 * mm, y + 2 * mm, money(l["rate"]))
        c.drawRightString(162 * mm, y + 2 * mm, f"{l['gst']:g}%"); c.drawRightString(194 * mm, y + 2 * mm, money(l["amount"]))
        c.setStrokeColor(colors.HexColor("#cccccc")); c.setLineWidth(0.5); c.line(15 * mm, y, 195 * mm, y)
        y -= 8 * mm
    if spec.get("note"):
        c.setFont("Helvetica-Oblique", 8); c.setFillColor(grey); c.drawString(22 * mm, y + 3 * mm, spec["note"])
        y -= 4 * mm
    # ---- totals
    y -= 6 * mm
    rows = [("Taxable value", sub)] + [(f"{t} @ {r:g}%", a) for t, r, a in taxes]
    c.setFillColor(colors.black)
    for k, val in rows:
        c.setFont("Helvetica", 9.5); c.drawString(130 * mm, y, k); c.drawRightString(194 * mm, y, money(val)); y -= 6 * mm
    y -= 4 * mm
    c.setFillColor(accent); c.rect(126 * mm, y - 3 * mm, 69 * mm, 9 * mm, stroke=0, fill=1)
    c.setFillColor(colors.white); c.setFont("Helvetica-Bold", 11)
    c.drawString(130 * mm, y, "TOTAL (INR)"); c.drawRightString(194 * mm, y, money(total))
    c.setFillColor(colors.black); c.setFont("Helvetica-Oblique", 8.5)
    c.drawString(15 * mm, y, "Amount in words: " + in_words(total))
    # ---- bank + footer
    by = 88 * mm
    c.setFont("Helvetica-Bold", 9); c.drawString(15 * mm, by + 24 * mm, "BANK DETAILS FOR PAYMENT")
    c.setFont("Helvetica", 9)
    bn, ac, ifsc = v["bank"]
    for i, t in enumerate([f"Account name: {v['name']}", f"Bank: {bn}", f"Account No.: {ac}", f"IFSC: {ifsc}"]):
        c.drawString(15 * mm, by + 18 * mm - i * 5 * mm, t)
    c.setFont("Helvetica", 7.5); c.setFillColor(grey)
    c.drawString(15 * mm, 42 * mm, "Terms: Goods once sold will not be taken back. Interest @ 18% p.a. on overdue payments.")
    c.drawString(15 * mm, 37.5 * mm, "This is a computer generated invoice.")
    c.setFillColor(colors.black); c.setFont("Helvetica-Bold", 9)
    c.drawRightString(195 * mm, 54 * mm, f"For {v['name']}")
    c.setFont("Helvetica", 8.5); c.drawRightString(195 * mm, 40 * mm, "Authorised Signatory")


def _d(iso: str) -> str:
    y, m, d = iso.split("-")
    return f"{int(d):02d}-{['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'][int(m)-1]}-{y}"


def render_pdf(spec) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    draw(spec, c)
    c.showPage(); c.save()
    return buf.getvalue()


def rasterise(pdf: bytes) -> bytes:
    """Image-only PDF: render the page, add a little skew/noise like a phone scan, wrap the JPEG in a new PDF."""
    import numpy as np
    import pypdfium2 as pdfium
    from PIL import Image
    img = pdfium.PdfDocument(pdf)[0].render(scale=2.2).to_pil().convert("L")
    img = img.rotate(0.7, expand=True, fillcolor=255, resample=Image.BICUBIC)
    arr = np.asarray(img, dtype=np.int16)
    rng = np.random.default_rng(7)
    arr = np.clip(arr + rng.normal(0, 5, arr.shape), 0, 255).astype("uint8")
    jpg = io.BytesIO(); Image.fromarray(arr).save(jpg, "JPEG", quality=70)
    jpg.seek(0)
    from reportlab.lib.utils import ImageReader
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    c.drawImage(ImageReader(jpg), 0, 0, width=W, height=H)
    c.showPage(); c.save()
    return buf.getvalue()


def truth(spec) -> dict:
    v, sub, taxes, tax_total, total = compute(spec)
    bill = spec.get("bill_to", BUYER)
    bn, ac, ifsc = v["bank"]
    return {
        "vendor_name": v["name"], "vendor_gstin": v["gstin"], "vendor_address": ", ".join(v["addr"]),
        "vendor_bank": {"bank_name": bn, "account_number": ac, "ifsc": ifsc}, "bill_to_name": bill["name"],
        "invoice_number": spec["inv_no"], "invoice_date": spec["inv_date"], "due_date": spec["due"],
        "payment_terms": spec["terms"], "po_number": spec["po"], "po_reference_text": None, "currency": "INR",
        "line_items": [{"description": l["desc"], "sku": None, "hsn": l["hsn"], "quantity": f"{l['qty']:g}", "uom": l["uom"],
                        "unit_price": f"{l['rate']:.2f}", "amount": f"{l['amount']:.2f}", "tax_rate": f"{l['gst']:g}"}
                       for l in spec["lines"]],
        "subtotal": f"{sub:.2f}",
        "tax_lines": [{"type": t, "rate": f"{r:g}", "amount": f"{a:.2f}"} for t, r, a in taxes],
        "tax_total": f"{tax_total:.2f}", "other_charges": "0.00", "total": f"{total:.2f}", "prices_tax_inclusive": False,
        "field_confidence": {k: 0.99 for k in ("vendor_name", "vendor_gstin", "invoice_number", "invoice_date", "due_date",
                                                "po_number", "subtotal", "tax_total", "total", "line_items", "vendor_bank")},
        "notes": spec.get("note"),
    }


def main():
    (HERE / "truth").mkdir(exist_ok=True)
    manifest_path = HERE / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    keep = [s for s in manifest["samples"] if s.get("group") != "Extra"]
    extra = []
    for spec in SPECS:
        pdf = render_pdf(spec)
        if spec.get("scanned"):
            pdf = rasterise(pdf)
        (HERE / spec["file"]).write_bytes(pdf)
        (HERE / "truth" / (spec["file"] + ".json")).write_text(json.dumps(truth(spec), indent=2, ensure_ascii=False), encoding="utf-8")
        v, _, _, _, total = compute(spec)
        extra.append({"file": spec["file"], "label": spec["label"], "group": spec["group"], "title": spec["title"],
                      "expected": spec["expected"], "order": spec["order"], "blurb": spec["blurb"],
                      "scanned": bool(spec.get("scanned")), "total": f"{total:.2f}", "vendor": v["name"],
                      "invoice_number": spec["inv_no"]})
        print("wrote", spec["file"], f"total={total:.2f}", f"{len(pdf)//1024} KB")
    manifest["samples"] = keep + extra
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
