"""The 'Extra' demo invoices (07-12): each has its own vendor + PO, so the result must not depend on run order."""
import json
from decimal import Decimal

import pytest

import conftest
from app import bootstrap, config
from app.db import SessionLocal
from app.pipeline import extract
from app.pipeline.intake import sha256
from conftest import fired, run_sample

D = Decimal

# file -> (decision, exact set of rules that fire, vendor, PO)
EXTRA = {
    "07_multislab_sahyadri_0614.pdf": ("APPROVE", set(), "V006", "PO-2026-1101"),
    "08_pricehike_deccan_1187.pdf": ("PENDING", {"R11", "R13"}, "V007", "PO-2026-1102"),
    "09_mathserror_lotus_047.pdf": ("PENDING", {"R03"}, "V008", "PO-2026-1103"),
    "10_unknownvendor_quickfix_118.pdf": ("REJECT", {"R05"}, None, None),
    "11_wrongbuyer_himalaya_2290.pdf": ("PENDING", {"R16"}, "V009", "PO-2026-1104"),
    "12_scanned_sahyadri_0631.pdf": ("APPROVE", set(), "V006", "PO-2026-1105"),
}


@pytest.fixture(scope="module")
def runs():
    """Extras first and in REVERSE numeric order, then the core demo set: any dependence on order would show up."""
    bootstrap.reset_demo()
    db = SessionLocal()
    core = ["01_happy_sgi_0418.pdf", "02_happy_nimbus_0091.pdf", "03a_split_apex_1101.pdf", "03b_split_apex_1102.pdf",
            "03c_split_apex_1103.pdf", "04_implied_po_kaveri_2231.pdf", "05_dup_sgi_0418_scan.pdf",
            "06_bankchange_orbit_7782.pdf"]
    out = {n: run_sample(db, n) for n in list(EXTRA)[::-1] + core}
    yield out
    db.close()


@pytest.mark.parametrize("name", list(EXTRA))
def test_extra_sample_decision_and_rules(runs, name):
    decision, rules, vendor, po = EXTRA[name]
    r = runs[name]
    assert r.decision == decision, r.decision_detail
    assert fired(r) == rules
    assert r.vendor_id == vendor and r.po_id == po
    assert r.error is None


def test_every_manifest_sample_gets_its_expected_decision(runs):
    manifest = json.loads((config.SAMPLES_DIR / "manifest.json").read_text(encoding="utf-8"))["samples"]
    assert {s["file"] for s in manifest} == set(runs)
    wrong = {s["file"]: runs[s["file"]].decision for s in manifest if runs[s["file"]].decision != s["expected"]}
    assert not wrong, wrong


def test_manifest_is_consistent_with_the_files_and_the_cache():
    manifest = json.loads((config.SAMPLES_DIR / "manifest.json").read_text(encoding="utf-8"))["samples"]
    assert len({s["order"] for s in manifest}) == len(manifest), "duplicate order numbers"
    for s in manifest:
        pdf = config.SAMPLES_DIR / s["file"]
        assert pdf.is_file(), s["file"]
        cached = extract.read_cache(sha256(pdf.read_bytes()))
        assert cached, f"no cached extraction for {s['file']}: run scripts_warm_cache.py --live"
        ex = extract.normalise(cached["extraction"])
        assert ex.total == D(s["total"]) and ex.invoice_number == s["invoice_number"], (s["file"], ex.total)
        assert s["expected"] in ("APPROVE", "PENDING", "REJECT")


def test_extras_have_cached_llm_explanations_so_the_demo_works_offline(runs):
    for name in EXTRA:
        assert runs[name].explanation_source == "llm_cached", (name, runs[name].explanation_source)


def test_two_gst_slabs_on_one_invoice_pass_the_gst_check(runs):
    r = runs["07_multislab_sahyadri_0614.pdf"]
    ex = r.extracted
    assert len({l["tax_rate"] for l in ex["line_items"]}) == 2
    assert "R04" in r.decision_detail["passed_rules"] and "R03" in r.decision_detail["passed_rules"]


def test_price_hike_shows_the_percentage_and_the_po_overrun(runs):
    r = runs["08_pricehike_deccan_1187.pdf"]
    assert D(r.line_matches[0]["price_delta_pct"]) == D("6.00")
    assert D(r.po_balance["over_by"]) == D("3000.00")


def test_math_error_shows_the_expected_total_and_the_printed_one(runs):
    from app.models import RunStage
    r = runs["09_mathserror_lotus_047.pdf"]
    with SessionLocal() as db:
        stage = db.query(RunStage).filter_by(run_id=r.id, stage="validate").one()
    r03 = next(c for c in stage.details["checks"] if c["rule_id"] == "R03")
    assert r03["status"] == "fail" and "49,560.00" in r03["message"] and "49,780.00" in r03["message"]
    assert D(r03["evidence"]["expected_total"]) == D("49560.00")


def test_wrong_addressee_is_called_out_by_name(runs):
    assert "Sunrise" in runs["11_wrongbuyer_himalaya_2290.pdf"].explanation


def test_scan_has_no_text_layer_and_only_a_warning(runs):
    r = runs["12_scanned_sahyadri_0631.pdf"]
    assert r.file_meta["has_text_layer"] is False
    assert "R02" in r.decision_detail["warning_rules"] and r.status == "APPROVED"


def test_unknown_vendor_is_not_matched_to_anything(runs):
    r = runs["10_unknownvendor_quickfix_118.pdf"]
    assert r.vendor_id is None and r.po_id is None and r.next_action["type"] == "vendor_not_found"
