"""Edge cases and robustness: parsing, fail-closed decisions, bad uploads, overrides, boundaries, duplicates,
and a simulated 'real PDF' (one that is NOT in the extraction cache) going through the whole pipeline."""
import time
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

import conftest
from app import bootstrap, config
from app.db import SessionLocal
from app.main import app
from app.models import AuditLog, Run
from app.models import Vendor
from app.pipeline import decide as decide_mod
from app.pipeline import duplicate, explain, extract, match, validate
from app.schemas import ActionRequest, BankDetails, CheckResult, ExtractedInvoice, LineItem
from app.services import ActionError, apply_action
from app.util import parse_amount, parse_date, q2

D = Decimal


# ======================================================================== fixtures
@pytest.fixture()
def fresh():
    """A clean demo database (master data + 3 historical invoices) for tests that change state."""
    bootstrap.reset_demo()
    db = SessionLocal()
    yield db
    db.close()


@pytest.fixture()
def api(fresh):
    return TestClient(app)


def wait_done(client, run_id, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        d = client.get(f"/api/runs/{run_id}").json()
        if d["status"] != "PROCESSING":
            return d
        time.sleep(0.1)
    raise AssertionError("run never left PROCESSING")


def upload(client, name, data):
    r = client.post("/api/runs", files={"file": (name, data, "application/pdf")})
    assert r.status_code == 200, r.text
    return wait_done(client, r.json()["run_id"])


def chk(rule, status="fail", severity="pending"):
    return CheckResult(rule_id=rule, name=rule, stage="validate", status=status, severity=severity, message=rule)


def raw_invoice(**over):
    base = dict(vendor_name="Shree Ganesh Industrial Supplies Pvt. Ltd.", vendor_gstin="27AABCS1234F1Z5",
                bill_to_name="Meridian Foods Pvt. Ltd.", invoice_number="INV-X-1", invoice_date="2026-11-01",
                line_items=[{"description": "Widget", "quantity": "1", "unit_price": "500", "amount": "500"}],
                subtotal="500", total="500", field_confidence={f: 0.99 for f in config.CRITICAL_FIELDS})
    base.update(over)
    return base


# ======================================================================== money parsing
@pytest.mark.parametrize("text,expected", [
    ("Rs. -500", D("-500")),                 # the sign used to be lost -> a credit note read as a positive invoice
    ("₹-5,000.00", D("-5000.00")),
    ("INR -1,200", D("-1200")),
    ("−1,200", D("-1200")),             # unicode minus
    ("5000-", D("-5000")),
    ("(5,000.00)", D("-5000.00")),
    ("5,000 CR", D("-5000")),                # credit
    ("5,000 Cr.", D("-5000")),
    ("5,000 DR", D("5000")),                 # debit = ordinary charge
    ("INR 1,00,300.00", D("100300.00")),     # Indian grouping
    ("1,234,567.89", D("1234567.89")),       # western grouping
    ("Rs. 61,000/-", D("61000")),
    ("0", D("0")), ("0.00", D("0.00")), ("-0", D("0")), ("12", D("12")), (".5", D("0.5")),
    ("1.00.300.00", D("100300.00")),         # legacy: stray dots as thousands separators
])
def test_parse_amount_handles_signs_and_indian_formats(text, expected):
    got = parse_amount(text)
    assert got == expected and isinstance(got, Decimal)


@pytest.mark.parametrize("text", [
    "1.234,56",      # European format used to become 1.23456 (1000x too small)
    "12,50",         # used to become 1250 (100x too large)
    "1,2345", "1e5", "12x3", "10-20", "3/4", "abc", "n/a", "", "   ", "₹", "-", ".", ",", None,
])
def test_parse_amount_fails_closed_on_ambiguous_or_garbage(text):
    assert parse_amount(text) is None


def test_q2_rounds_half_up_and_handles_negatives():
    assert q2(D("0.005")) == D("0.01")
    assert q2(D("2.675")) == D("2.68")        # float() would give 2.67
    assert q2(D("-0.005")) == D("-0.01")
    assert q2(D("1.004")) == D("1.00")


@pytest.mark.parametrize("text,expected", [
    ("2026-12-05T10:00:00", date(2026, 12, 5)),      # ISO timestamps used to be unreadable
    ("2026-12-05T10:00:00Z", date(2026, 12, 5)),
    ("14 October 2026", date(2026, 10, 14)),
    ("Oct 14, 2026", date(2026, 10, 14)),
    ("29-02-2028", date(2028, 2, 29)),               # leap day
    ("29-02-2026", None), ("31/02/2026", None), ("2026-13-01", None), ("00-00-0000", None),
    ("01-01-1900", None), ("9999-12-31", None),      # implausible years are misreads, not dates
    ("", None), (None, None),
])
def test_parse_date_edge_cases(text, expected):
    assert parse_date(text) == expected


# ======================================================================== negative / zero / unreadable totals
def test_negative_total_written_with_a_currency_prefix_is_rejected():
    ex = extract.normalise(raw_invoice(total="Rs. -500"))
    assert ex.total == D("-500")
    assert decide_mod.decide(validate.run_validate(ex)).decision == "REJECT"


def test_credit_note_marked_cr_is_rejected_not_paid():
    ex = extract.normalise(raw_invoice(total="500.00 CR"))
    d = decide_mod.decide(validate.run_validate(ex))
    assert d.decision == "REJECT" and "R15" in d.fired_rules


def test_zero_total_is_rejected():
    ex = extract.normalise(raw_invoice(total="0.00", subtotal="0.00",
                                       line_items=[{"description": "x", "quantity": "1", "unit_price": "0", "amount": "0"}]))
    assert "R15" in decide_mod.decide(validate.run_validate(ex)).fired_rules


def test_a_total_that_cannot_be_parsed_goes_to_a_person_not_to_approval():
    ex = extract.normalise(raw_invoice(total="1.234,56"))
    assert ex.total is None and "total" in ex.unparsed
    d = decide_mod.decide(validate.run_validate(ex))
    assert d.decision == "PENDING" and "R01" in d.fired_rules


def test_unreadable_invoice_date_is_a_required_field_failure():
    ex = extract.normalise(raw_invoice(invoice_date="9999-12-31"))
    assert ex.invoice_date is None
    assert validate.check_required(ex).status == "fail"


def test_negative_quantity_line_is_flagged_but_a_discount_line_is_fine():
    bad = ExtractedInvoice(line_items=[LineItem(description="Widget", quantity=D("-5"), unit_price=D("100"), amount=D("-500"))],
                           subtotal=D("-500"), total=D("-500"))
    r = validate.check_math(bad)
    assert r.status == "fail" and "negative quantity" in r.message
    ok = ExtractedInvoice(
        line_items=[LineItem(description="Widget", quantity=D("10"), unit_price=D("100"), amount=D("1000")),
                    LineItem(description="Discount", amount=D("-100"))],
        subtotal=D("900"), tax_total=D("162"), total=D("1062"))
    assert validate.check_math(ok).status == "pass"


def test_rounding_tolerance_boundary_is_one_rupee():
    base = dict(line_items=[LineItem(description="x", quantity=D("1"), unit_price=D("1000"), amount=D("1000"))],
                subtotal=D("1000"), tax_total=D("180"))
    assert validate.check_math(ExtractedInvoice(**base, total=D("1181.00"))).status == "pass"    # exactly ₹1 off
    assert validate.check_math(ExtractedInvoice(**base, total=D("1181.01"))).status == "fail"


# ======================================================================== decision engine
def test_decide_with_nothing_evaluated_is_pending_never_approve():
    assert decide_mod.decide([]).decision == "PENDING"
    assert decide_mod.decide([chk("R07", "skipped")]).decision == "PENDING"


def test_decide_precedence_and_that_every_fired_rule_is_reported():
    d = decide_mod.decide([chk("R11"), chk("R06", severity="security"), chk("R07", severity="reject"), chk("R01", "pass")])
    assert d.decision == "REJECT" and d.fired_rules == ["R07", "R06", "R11"] and not d.security_hold
    d = decide_mod.decide([chk("R11"), chk("R06", severity="security")])
    assert d.decision == "PENDING" and d.security_hold and d.fired_rules[0] == "R06"
    assert decide_mod.decide([chk("R11")]).decision == "PENDING"


def test_decide_warnings_alone_do_not_block_but_an_info_failure_still_does():
    assert decide_mod.decide([chk("R01", "pass"), chk("R02", "warn", "info")]).decision == "APPROVE"
    assert decide_mod.decide([chk("R01", "pass"), chk("X1", "fail", "info")]).decision == "PENDING"


# ======================================================================== extraction confidence
def test_confidence_boundary_is_80_percent():
    def r02(conf):
        ex = ExtractedInvoice(field_confidence={f: conf for f in config.CRITICAL_FIELDS})
        return extract.check_extraction(ex, {"crosscheck": {"available": True, "agreed": True, "fields": {}}})[0]
    assert r02(0.80).status == "pass"
    assert r02(0.79).status == "fail"


# ======================================================================== vendor / bank (read-only -> shared demo db)
def _inv(**kw):
    return ExtractedInvoice(vendor_name="Shree Ganesh Industrial Supplies Pvt. Ltd.", vendor_gstin="27AABCS1234F1Z5",
                            invoice_number="X", **kw)


def _by(checks, rule):
    return next(c for c in checks if c.rule_id == rule)


def test_real_gstin_with_a_different_company_name_needs_confirmation(demo):
    db, _ = demo
    v, checks, _ = match.check_vendor(db, _inv().model_copy(update={"vendor_name": "Totally Different Traders"}))
    r05 = _by(checks, "R05")
    assert v.id == "V001" and r05.status == "fail" and r05.severity == "pending"


def test_unknown_vendor_is_rejected_and_nothing_is_matched(demo):
    db, _ = demo
    v, checks, _ = match.check_vendor(db, ExtractedInvoice(vendor_name="Fly By Night Traders", vendor_gstin="27ZZZZZ9999Z1Z9"))
    r05 = _by(checks, "R05")
    assert v is None and r05.status == "fail" and r05.severity == "reject"


def test_nothing_readable_about_the_vendor_is_pending_not_reject(demo):
    db, _ = demo
    v, checks, _ = match.check_vendor(db, ExtractedInvoice())
    r05 = _by(checks, "R05")
    assert v is None and r05.severity == "pending"


def test_name_matches_but_gstin_differs_by_a_typo_is_flagged(demo):
    db, _ = demo
    v, checks, _ = match.check_vendor(db, _inv().model_copy(update={"vendor_gstin": "27AABCS1234F1Z6"}))
    assert _by(checks, "R05").status == "fail" and _by(checks, "R05").severity == "pending"


def test_name_only_match_with_different_case_and_suffix_is_accepted(demo):
    db, _ = demo
    ex = ExtractedInvoice(vendor_name="SHREE GANESH INDUSTRIAL SUPPLIES PRIVATE LIMITED")
    v, checks, _ = match.check_vendor(db, ex)
    assert v and v.id == "V001" and _by(checks, "R05").status == "pass"


@pytest.mark.parametrize("acct,ifsc,expect", [
    ("50100234564521", "HDFC0000123", "pass"),
    ("5010 0234 5645 21", "hdfc0000123", "pass"),           # spacing and case are not a change
    ("A/c 5010-0234-5645-21", "HDFC0000123", "pass"),
    ("50100234564522", "HDFC0000123", "fail"),              # one digit different
    ("50100234564521", "ICIC0000999", "fail"),              # only the IFSC changed
    ("99999999999999", "ICIC0000999", "fail"),
])
def test_bank_details_comparison(demo, acct, ifsc, expect):
    db, _ = demo
    ex = _inv(vendor_bank=BankDetails(bank_name="Some Bank", account_number=acct, ifsc=ifsc))
    r06 = _by(match.check_vendor(db, ex)[1], "R06")
    assert r06.status == expect
    if expect == "fail":
        assert r06.severity == "security"
        assert decide_mod.decide([r06]).security_hold is True


def test_no_bank_details_printed_is_a_warning_not_a_failure(demo):
    db, _ = demo
    assert _by(match.check_vendor(db, _inv())[1], "R06").status == "warn"


# ======================================================================== PO boundaries (03a + 03b approved -> 30 left)
def _apex(qty, price="500"):
    q = D(str(qty))
    return ExtractedInvoice(vendor_name="Apex Electricals & Controls Pvt. Ltd.", currency="INR",
                            subtotal=q * D(price),
                            line_items=[LineItem(description="LED floodlight 200W", quantity=q, unit_price=D(price),
                                                 amount=q * D(price))])


def _po(db, ex, po="PO-2026-1002", run_id=9999):
    res = match.run_po_match(db, ex, db.get(Vendor, "V004"), run_id, po_override=po)
    return {c.rule_id: c for c in res.checks}


def test_quantity_boundary_exactly_the_open_quantity_passes_one_more_fails(demo):
    db, _ = demo
    ok = _po(db, _apex(30))
    assert ok["R12"].status == "pass" and ok["R13"].status == "pass"          # 45,000 + 15,000 == PO value
    over = _po(db, _apex(31))
    assert over["R12"].status == "fail" and over["R13"].status == "fail"


def test_price_tolerance_boundary_is_one_percent(demo):
    db, _ = demo
    assert _po(db, _apex(1, "505.00"))["R11"].status == "pass"        # +1.00 %
    assert _po(db, _apex(1, "495.00"))["R11"].status == "pass"        # -1.00 %
    assert _po(db, _apex(1, "505.01"))["R11"].status == "fail"
    assert _po(db, _apex(1, "5000.00"))["R11"].status == "fail"        # 10x: a misread decimal point


def test_wrong_currency_is_flagged(demo):
    db, _ = demo
    ex = _apex(1)
    ex.currency = "USD"
    assert _po(db, ex)["R14"].status == "fail"


def test_a_po_that_belongs_to_another_vendor_is_not_used(demo):
    db, _ = demo
    res = match.run_po_match(db, _apex(1), db.get(Vendor, "V004"), 9999, po_override="PO-2026-1001")   # SGI's PO
    assert res.po is None or res.po.vendor_id == "V004"


# ======================================================================== duplicates
def test_resubmitting_the_same_file_is_rejected_and_the_original_is_untouched(fresh):
    a = conftest.run_sample(fresh, "01_happy_sgi_0418.pdf")
    b = conftest.run_sample(fresh, "01_happy_sgi_0418.pdf")
    assert a.status == "APPROVED" and b.status == "REJECTED" and "R07" in conftest.fired(b)
    fresh.refresh(a)
    assert a.status == "APPROVED"


def test_a_resubmission_after_the_first_was_rejected_is_not_a_duplicate(fresh):
    a = conftest.run_sample(fresh, "01_happy_sgi_0418.pdf")
    apply_action(fresh, a.id, ActionRequest(type="reject", reason="wrong PO quoted"), background=False)
    b = conftest.run_sample(fresh, "01_happy_sgi_0418.pdf")
    assert b.status == "APPROVED", b.decision_detail


def test_exact_duplicate_ignores_case_and_surrounding_spaces(fresh):
    conftest.run_sample(fresh, "01_happy_sgi_0418.pdf")
    ex = ExtractedInvoice(invoice_number="  inv-sgi-0418 ", total=D("71980"))
    checks, det = duplicate.check_duplicates(fresh, ex, fresh.get(Vendor, "V001"), 99999, "x" * 64)
    assert _by(checks, "R07").status == "fail" and det["duplicate_of"]


@pytest.mark.parametrize("prior_no,prior_total,prior_date,expected", [
    ("APX-1101", D("24000"), date(2026, 11, 2), "none"),     # sequential number, different total: NOT a duplicate
    ("APX-1102", D("24000"), date(2026, 11, 2), "none"),     # same number but a different amount: not auto-flagged
    ("INV-9", D("21000"), date(2026, 11, 2), "medium"),      # same total, same day, different number
    ("APX-1102", D("21000"), date(2026, 1, 2), "medium"),    # same total + identical number, months apart
    ("APX-1102", D("21000"), date(2026, 11, 2), "high"),     # number, total and date all agree
    ("APX-1102", D("21000"), date(2026, 11, 12), "high"),    # 10 days apart is still inside the window
    ("APX-1102", D("21000.50"), date(2026, 11, 3), "high"),  # totals within the ₹1 rounding tolerance
])
def test_fuzzy_duplicate_levels(prior_no, prior_total, prior_date, expected):
    ex = ExtractedInvoice(invoice_number="APX-1102", invoice_number_normalised="APX1102", total=D("21000"),
                          invoice_date=date(2026, 11, 2))
    got = duplicate.fuzzy_signals(ex, prior_no, prior_total, prior_date, hash_equal=False)
    assert got["level"] == expected, got


def test_identical_file_is_always_high_even_if_everything_else_differs():
    ex = ExtractedInvoice(invoice_number="A-1", total=D("1"), invoice_date=date(2026, 1, 1))
    assert duplicate.fuzzy_signals(ex, "ZZZ-999", D("999"), date(2020, 1, 1), hash_equal=True)["level"] == "high"


# ======================================================================== human overrides / actions
def test_override_needs_a_real_reason_and_keeps_the_system_decision_in_the_audit_log(fresh):
    r = conftest.run_sample(fresh, "06_bankchange_orbit_7782.pdf")
    assert r.decision == "PENDING" and r.decision_detail["security_hold"]
    for bad in (None, "", "  ", "ok"):
        with pytest.raises(ActionError) as e:
            apply_action(fresh, r.id, ActionRequest(type="approve", reason=bad), background=False)
        assert e.value.status == 400
    assert fresh.get(Run, r.id).status == "PENDING"
    apply_action(fresh, r.id, ActionRequest(type="approve", reason="Verified by phone on the number on file", actor="a.kumar"),
                 background=False)
    fresh.expire_all()
    run = fresh.get(Run, r.id)
    assert run.status == "APPROVED" and run.decision == "PENDING"        # the system's own decision is preserved
    log = fresh.query(AuditLog).filter_by(run_id=r.id, action="approve_override").one()
    assert log.actor == "a.kumar" and log.details["system_decision"] == "PENDING" and log.details["to"] == "APPROVED"


def test_actions_on_a_running_or_missing_run_are_refused(fresh):
    r = conftest.run_sample(fresh, "02_happy_nimbus_0091.pdf")
    r.status = "PROCESSING"
    fresh.commit()
    with pytest.raises(ActionError) as e:
        apply_action(fresh, r.id, ActionRequest(type="reject", reason="because"), background=False)
    assert e.value.status == 409
    with pytest.raises(ActionError) as e:
        apply_action(fresh, 424242, ActionRequest(type="rerun"), background=False)
    assert e.value.status == 404


def test_confirm_po_rejects_unknown_and_foreign_pos(fresh):
    r = conftest.run_sample(fresh, "04_implied_po_kaveri_2231.pdf")
    with pytest.raises(ActionError, match="Unknown PO"):
        apply_action(fresh, r.id, ActionRequest(type="confirm_po", po_id="PO-DOES-NOT-EXIST"), background=False)
    with pytest.raises(ActionError, match="different vendor"):
        apply_action(fresh, r.id, ActionRequest(type="confirm_po", po_id="PO-2026-1001"), background=False)


def test_rerunning_a_finished_invoice_does_not_count_it_against_itself(fresh):
    a = conftest.run_sample(fresh, "01_happy_sgi_0418.pdf")
    before = (a.decision, a.po_id, a.po_balance["invoiced_to_date"])
    apply_action(fresh, a.id, ActionRequest(type="rerun"), background=False)
    fresh.expire_all()
    a = fresh.get(Run, a.id)
    assert a.status == "APPROVED" and (a.decision, a.po_id, a.po_balance["invoiced_to_date"]) == before
    assert fresh.query(AuditLog).filter_by(run_id=a.id, action="rerun").count() == 1


def test_a_manual_approval_counts_towards_the_po_balance(fresh):
    """Override-approving 03c (33 units) must reduce what is left for later invoices on that PO."""
    for n in ("03a_split_apex_1101.pdf", "03b_split_apex_1102.pdf"):
        conftest.run_sample(fresh, n)
    c = conftest.run_sample(fresh, "03c_split_apex_1103.pdf")
    assert c.decision == "PENDING"
    apply_action(fresh, c.id, ActionRequest(type="approve", reason="Extra 3 units confirmed received"), background=False)
    later = _po(fresh, _apex(1), run_id=99999)
    assert later["R12"].status == "fail" and later["R13"].status == "fail"


# ======================================================================== bad uploads & API robustness
def test_non_pdf_and_corrupt_uploads_end_in_pending_with_a_clear_reason_never_stuck(api):
    for name, data, why in [("g.pdf", b"this is not a pdf", "not a PDF"),
                            ("x.pdf", b"MZ\x90\x00" + b"\x00" * 500, "not a PDF"),
                            ("p.png", b"\x89PNG\r\n\x1a\n" + b"0" * 100, "not a PDF"),
                            ("t.pdf", (config.SAMPLES_DIR / "01_happy_sgi_0418.pdf").read_bytes()[:600], "could not be opened"),
                            ("h.pdf", b"%PDF-1.4\nhello", "could not be opened")]:
        d = upload(api, name, data)
        assert d["status"] == "PENDING" and d["decision"] == "PENDING", (name, d["status"])
        assert "SYS" in d["decision_detail"]["fired_rules"] and why in d["error"], (name, d["error"])
        assert [s["status"] for s in d["stages"]].count("running") == 0


def test_empty_and_oversized_uploads_are_refused_up_front(api):
    assert api.post("/api/runs", files={"file": ("e.pdf", b"", "application/pdf")}).status_code == 400
    assert api.post("/api/runs", files={"file": ("big.pdf", b"%PDF-" + b"0" * (15 * 1024 * 1024), "application/pdf")}).status_code == 413


def test_malformed_requests_get_clean_4xx_errors(api):
    assert api.post("/api/runs", data={"x": "1"}).status_code == 400
    assert api.post("/api/runs", json={}).status_code == 400
    assert api.post("/api/runs", json={"sample": "../../etc/passwd"}).status_code == 400
    assert api.post("/api/runs", json={"sample": "..\\secret.pdf"}).status_code == 400
    assert api.post("/api/runs", json={"sample": "readme.txt"}).status_code == 400
    assert api.post("/api/runs", json={"sample": "nope.pdf"}).status_code == 404
    assert api.post("/api/runs/1/actions", json={"type": "bogus"}).status_code == 422
    assert api.post("/api/runs/424242/actions", json={"type": "rerun"}).status_code == 404
    assert api.get("/api/runs/424242").status_code == 404
    assert api.get("/api/runs/424242/file").status_code == 404
    assert api.get("/api/runs/abc").status_code == 422


def test_listing_survives_nonsense_paging_and_filters(api):
    assert api.get("/api/runs?page=-5&page_size=0").json()["page_size"] == 1
    assert api.get("/api/runs?page_size=99999").json()["page_size"] == 200
    assert api.get("/api/runs?status=nonsense").json()["total"] == 0
    assert api.get("/api/runs?q=%25%27%22%3B--").status_code == 200           # SQL-ish characters are just text
    assert api.get("/api/runs?date_from=garbage&date_to=garbage").status_code == 200


def test_shared_password_protects_everything_except_health(api, monkeypatch):
    monkeypatch.setattr(config, "APP_PASSWORD", "s3cret")
    assert api.get("/api/health").status_code == 200
    assert api.get("/api/runs").status_code == 401
    assert api.post("/api/demo/reset").status_code == 401
    assert api.get("/api/runs", auth=("anyone", "wrong")).status_code == 401
    assert api.get("/api/runs", auth=("anyone", "s3cret")).status_code == 200


def test_reset_endpoint_restores_the_three_historical_invoices(api):
    conftest.run_sample(SessionLocal(), "01_happy_sgi_0418.pdf")
    assert api.post("/api/demo/reset").status_code == 200
    assert api.get("/api/runs").json()["total"] == 3


# ======================================================================== a "real" PDF that is not in the cache
def _new_pdf():
    """A valid PDF with a never-seen SHA-256 (the sample plus a trailing comment), i.e. a cache miss."""
    return (config.SAMPLES_DIR / "01_happy_sgi_0418.pdf").read_bytes() + b"\n%unique-real-upload\n"


def test_unseen_pdf_without_an_api_key_goes_to_pending_with_a_clear_message(api, monkeypatch):
    monkeypatch.setattr(config, "LLM_API_KEY", "")
    d = upload(api, "real.pdf", _new_pdf())
    assert d["status"] == "PENDING" and "No cached extraction exists" in d["error"]
    stages = {s["stage"]: s["status"] for s in d["stages"]}
    assert stages["extract"] == "failed" and stages["validate"] == "skipped" and stages["po_match"] == "skipped"


def _patch_live_llm(monkeypatch, raw):
    """Pretend an API key exists and that the model returned `raw`; make sure nothing touches the network or the cache dir."""
    monkeypatch.setattr(config, "LLM_API_KEY", "test-key")
    monkeypatch.setattr(extract, "call_llm", lambda pdf, patient=False: raw)
    monkeypatch.setattr(extract, "write_cache", lambda *a, **k: None)
    monkeypatch.setattr(explain, "_llm_text", lambda facts: (_ for _ in ()).throw(RuntimeError("no network in tests")))


def test_real_pdf_read_live_flows_through_all_stages_and_a_negative_total_is_rejected(api, monkeypatch):
    raw = raw_invoice(total="Rs. -71,980.00")
    _patch_live_llm(monkeypatch, raw)
    d = upload(api, "real.pdf", _new_pdf())
    assert d["extraction_info"]["source"] == "llm_live"
    assert d["decision"] == "REJECT" and "R15" in d["decision_detail"]["fired_rules"], d["decision_detail"]


def test_real_pdf_from_an_unknown_vendor_is_rejected_and_the_pipeline_finishes(api, monkeypatch):
    raw = raw_invoice(vendor_name="Brand New Supplier Co", vendor_gstin="27AAAAA0000A1Z5")
    _patch_live_llm(monkeypatch, raw)
    d = upload(api, "real.pdf", _new_pdf())
    assert d["decision"] == "REJECT" and "R05" in d["decision_detail"]["fired_rules"]
    assert all(s["status"] != "running" for s in d["stages"]) and d["next_action"]["type"] == "vendor_not_found"


def test_model_returning_nonsense_values_never_crashes_the_run(api, monkeypatch):
    raw = raw_invoice(total="lots", subtotal="n/a", invoice_date="yesterday",
                      line_items=[{"description": "x", "quantity": "ten", "unit_price": "??", "amount": "1e5"}])
    _patch_live_llm(monkeypatch, raw)
    d = upload(api, "real.pdf", _new_pdf())
    assert d["status"] in ("PENDING", "REJECTED") and d["status"] != "APPROVED"
    assert "R01" in d["decision_detail"]["fired_rules"]


def test_model_that_returns_nothing_useful_lands_in_pending_with_the_error_shown(api, monkeypatch):
    def boom(pdf, patient=False):
        raise extract.ExtractionError("LLM extraction failed after 3 attempt(s): RuntimeError: Gemini HTTP 429")
    monkeypatch.setattr(config, "LLM_API_KEY", "test-key")
    monkeypatch.setattr(extract, "call_llm", boom)
    d = upload(api, "real.pdf", _new_pdf())
    assert d["status"] == "PENDING" and "429" in d["error"]


def test_when_the_live_call_fails_a_cached_extraction_is_still_used(api, monkeypatch):
    """LLM_MODE=live + API outage: the committed cache keeps the demo working (labelled as a fallback)."""
    def boom(pdf, patient=False):
        raise extract.ExtractionError("503 UNAVAILABLE")
    monkeypatch.setattr(config, "LLM_MODE", "live")
    monkeypatch.setattr(config, "LLM_API_KEY", "test-key")
    monkeypatch.setattr(extract, "call_llm", boom)
    monkeypatch.setattr(explain, "_llm_text", lambda facts: (_ for _ in ()).throw(RuntimeError("no network")))
    data = (config.SAMPLES_DIR / "01_happy_sgi_0418.pdf").read_bytes()
    d = upload(api, "01_happy_sgi_0418.pdf", data)
    assert d["extraction_info"]["source"] == "llm_cached" and "503" in d["extraction_info"]["fallback_reason"]
    assert d["decision"] == "APPROVE"
