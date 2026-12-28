from __future__ import annotations

import os
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_tmp_db = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
_tmp_db.close()
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp_db.name}"
os.environ["APP_SECRET_KEY"] = "isolated-test-secret-al-muriyat-complete-project"
os.environ.setdefault("OWNER_PIN", "987654")

from backend.config import MUSCAT_TZ, OWNER_PHONE_SEED, OWNER_PIN_SEED
from backend.database import SessionLocal
from backend.main import app
from backend.models import Account
from backend.security import normalize_omani_phone, verify_pin
from backend.seed import init_db_and_seed
from backend.services import cancel_booking_by_member, create_booking_atomic


@pytest.fixture(scope="module")
def client():
    db = SessionLocal()
    try:
        init_db_and_seed(db)
    finally:
        db.close()
    with TestClient(app) as c:
        yield c


def _login(client: TestClient, phone: str, pin: str):
    return client.post("/api/v1/auth/login", json={"phone": phone, "pin": pin})


def _csrf(resp) -> dict:
    return {"X-CSRF-Token": resp.json().get("csrf_token", "")}


def _next_wd(wd: int, ahead: int = 2) -> date:
    d = datetime.now(MUSCAT_TZ).date() + timedelta(days=ahead)
    while d.weekday() != wd:
        d += timedelta(days=1)
    return d


def test_01_public_pages_rtl_and_no_secret_leak(client):
    h = client.get("/api/v1/health").json()
    assert h["status"] == "ok" and h["timezone"] == "Asia/Muscat" and h["whatsapp_enabled"] is False
    for path in ["/", "/about", "/login"]:
        r = client.get(path)
        assert r.status_code == 200 and 'dir="rtl"' in r.text and 'lang="ar"' in r.text
        assert OWNER_PIN_SEED not in r.text
    for js in ["/js/common.js", "/js/intro.js"]:
        assert OWNER_PIN_SEED not in client.get(js).text


def test_02_exact_supplied_videos_and_images_served(client):
    assert (ROOT / "public/assets/videos/horse-idle.mp4").stat().st_size == 7_334_485
    assert (ROOT / "public/assets/videos/horse-gallop.mp4").stat().st_size == 4_090_950
    for asset in [
        "/assets/videos/horse-idle.mp4",
        "/assets/videos/horse-gallop.mp4",
        "/assets/videos/horse-idle-poster.jpg",
        "/assets/brand/al-muriyat-logo.jpg",
        "/assets/brand/al-muriyat-logo-mark.png",
        "/assets/brand/favicon.png",
        "/assets/horses/show-jumping-arena.jpg",
        "/assets/stable/stable-night-lanterns.jpg",
        "/assets/horses/white-arabian-golden-hour.jpg",
    ]:
        assert client.head(asset).status_code == 200, asset


def test_03_phone_normalization_and_validation():
    assert normalize_omani_phone("97822377") == "97822377"
    assert normalize_omani_phone("+968 9782 2377") == "97822377"
    assert normalize_omani_phone("00968-9782-2377") == "97822377"
    assert normalize_omani_phone("٩٧٨٢٢٣٧٧") == "97822377"
    for bad in ["1234567", "9782237a", ""]:
        with pytest.raises(ValueError):
            normalize_omani_phone(bad)


def test_04_owner_argon2id_idempotent_and_excluded_from_members(client):
    db = SessionLocal()
    try:
        owner = db.scalar(select(Account).where(Account.role == "OWNER_ADMIN"))
        assert owner and owner.phone == OWNER_PHONE_SEED and owner.credits == 0
        assert owner.pin_hash.startswith("$argon2id$") and verify_pin(OWNER_PIN_SEED, owner.pin_hash)
        init_db_and_seed(db)
        assert len(db.scalars(select(Account).where(Account.role == "OWNER_ADMIN")).all()) == 1
    finally:
        db.close()

    r = _login(client, OWNER_PHONE_SEED, OWNER_PIN_SEED)
    assert r.status_code == 200 and r.json()["redirect_to"] == "/admin"
    assert "credits" not in r.json()["account"] and "pin_hash" not in r.json()["account"]
    assert client.get("/api/v1/admin/overview").json()["stats"]["total_members"] == 0


def test_05_member_crud_packages_and_no_expiry(client):
    hdr = _csrf(_login(client, OWNER_PHONE_SEED, OWNER_PIN_SEED))
    created = []
    for name, phone, pin in [
        ("فارس اختبار 1", "92000001", "111111"),
        ("فارس اختبار 2", "92000002", "222222"),
        ("فارس اختبار 3", "92000003", "333333"),
        ("فارس اختبار 4", "92000004", "444444"),
    ]:
        r = client.post("/api/v1/admin/members", json={"full_name": name, "phone": phone, "pin": pin, "initial_package": True}, headers=hdr)
        assert r.status_code == 201
        created.append(r.json()["member"])

    # Duplicate normalized phone rejected
    assert client.post("/api/v1/admin/members", json={"full_name": "مكرر", "phone": "+96892000001", "pin": "999999"}, headers=hdr).status_code == 409

    # Renewal ADDS +8 instead of replacing
    r_ren = client.post(f"/api/v1/admin/members/{created[0]['id']}/packages", json={"note": "تجديد"}, headers=hdr)
    assert r_ren.status_code == 200 and r_ren.json()["credits"] == 16


def test_06_rbac_privacy_and_csrf_protection(client):
    client.post("/api/v1/auth/logout")
    l1 = _login(client, "92000001", "111111")
    assert l1.status_code == 200 and l1.json()["redirect_to"] == "/member"
    assert client.get("/api/v1/admin/overview").status_code == 403
    assert client.get("/api/v1/admin/members").status_code == 403
    sat = _next_wd(5).isoformat()
    assert client.post("/api/v1/member/bookings", json={"session_date": sat, "session_rule_id": 1}).status_code == 403
    avail = client.get(f"/api/v1/member/availability?date={sat}").json()
    for s in avail["sessions"]:
        assert "participants" not in s


def test_07_friday_closed_daily_limit_and_capacity_three(client):
    fri = _next_wd(4).isoformat()
    sat = _next_wd(5).isoformat()

    h1 = _csrf(_login(client, "92000001", "111111"))
    assert client.post("/api/v1/member/bookings", json={"session_date": fri, "session_rule_id": 1}, headers=h1).status_code == 400
    b1 = client.post("/api/v1/member/bookings", json={"session_date": sat, "session_rule_id": 1}, headers=h1)
    assert b1.status_code == 201 and b1.json()["credits_remaining"] == 15
    assert client.post("/api/v1/member/bookings", json={"session_date": sat, "session_rule_id": 2}, headers=h1).status_code == 409

    for ph, pn in [("92000002", "222222"), ("92000003", "333333")]:
        hx = _csrf(_login(client, ph, pn))
        assert client.post("/api/v1/member/bookings", json={"session_date": sat, "session_rule_id": 1}, headers=hx).status_code == 201

    h4 = _csrf(_login(client, "92000004", "444444"))
    assert client.post("/api/v1/member/bookings", json={"session_date": sat, "session_rule_id": 1}, headers=h4).status_code == 409
    assert client.get("/api/v1/member/dashboard").json()["member"]["credits"] == 8


def test_08_exact_15_minute_cutoff_and_no_double_refund():
    db = SessionLocal()
    try:
        m4 = db.scalar(select(Account).where(Account.phone == "92000004"))
        sun = _next_wd(6, ahead=3)
        start_utc = datetime.combine(sun, time(17, 0), tzinfo=MUSCAT_TZ).astimezone(timezone.utc)
        before = m4.credits
        b = create_booking_atomic(db, m4.id, sun.isoformat(), 1, now_utc=start_utc - timedelta(hours=2))
        db.refresh(m4)
        assert m4.credits == before - 1

        with pytest.raises(Exception) as e15:
            cancel_booking_by_member(db, b.id, m4.id, now_utc=start_utc - timedelta(minutes=15))
        assert getattr(e15.value, "status_code", 0) == 400

        cancel_booking_by_member(db, b.id, m4.id, now_utc=start_utc - timedelta(minutes=16))
        db.refresh(m4)
        assert m4.credits == before

        with pytest.raises(Exception) as edup:
            cancel_booking_by_member(db, b.id, m4.id, now_utc=start_utc - timedelta(minutes=20))
        assert getattr(edup.value, "status_code", 0) == 409
    finally:
        db.close()


def test_09_concurrent_last_seat_race():
    mon = _next_wd(0, ahead=4)
    db = SessionLocal()
    try:
        m1, m2, m3, m4 = [db.scalar(select(Account).where(Account.phone == f"9200000{i}")) for i in range(1, 5)]
        create_booking_atomic(db, m1.id, mon.isoformat(), 2)
        create_booking_atomic(db, m2.id, mon.isoformat(), 2)
        pair = (m3.id, m4.id)
    finally:
        db.close()

    def race(mid):
        s = SessionLocal()
        try:
            create_booking_atomic(s, mid, mon.isoformat(), 2)
            return "ok"
        except Exception as e:
            return f"err:{getattr(e, 'status_code', 0)}"
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        res = sorted(pool.map(race, pair))
    assert res == ["err:409", "ok"]


def test_10_admin_cancel_closures_and_settings(client):
    hdr = _csrf(_login(client, OWNER_PHONE_SEED, OWNER_PIN_SEED))
    sat = _next_wd(5).isoformat()
    bks = client.get(f"/api/v1/admin/bookings?date_str={sat}", headers=hdr).json()["bookings"]
    assert len(bks) >= 1
    c = client.post(f"/api/v1/admin/bookings/{bks[0]['id']}/cancel", json={"reason": "إلغاء إداري تجريبي", "refund_credit": True}, headers=hdr)
    assert c.status_code == 200 and c.json()["booking"]["credit_refunded"] is True

    tue = _next_wd(1, ahead=5).isoformat()
    assert client.post("/api/v1/admin/schedule/close-date", json={"date_str": tue, "reason": "صيانة"}, headers=hdr).status_code == 200
    assert client.delete(f"/api/v1/admin/schedule/close-date/{tue}", headers=hdr).status_code == 200
    assert client.put("/api/v1/admin/settings", json={"settings": {"hero_eyebrow": "إسطبل الموريات للفروسية"}}, headers=hdr).status_code == 200


def test_11_intro_media_references_and_clean_db_state(client):
    html = client.get("/").text
    assert "/assets/videos/horse-idle.mp4" in html
    assert "/assets/videos/horse-gallop.mp4" in html
    assert 'id="horse-trigger"' in html
    assert "loop" in html
    # Confirm old assets are not referenced anywhere in public HTML
    for p in ["/", "/about"]:
        body = client.get(p).text
        assert "white-arabian-palms.jpg" not in body
        assert "horse_animated_v5.glb" not in body


def test_12_gallery_removed_and_photos_still_served(client):
    assert client.get("/gallery").status_code == 404
    for path in ["/", "/about"]:
        body = client.get(path).text
        assert 'href="/gallery"' not in body
        assert 'id="home-gallery-grid"' not in body
        assert 'id="lightbox"' not in body
    # Original photographs remain available and used in other sections
    for img in [
        "/assets/horses/white-arabian-golden-hour.jpg",
        "/assets/stable/stable-night-lanterns.jpg",
        "/assets/horses/show-jumping-arena.jpg",
    ]:
        assert client.get(img).status_code == 200
    home = client.get("/").text
    assert "white-arabian-golden-hour.jpg" in home
    assert "stable-night-lanterns.jpg" in home
    assert "show-jumping-arena.jpg" in home


def test_13_advance_booking_across_week_and_next_week(client):
    owner_hdr = _csrf(_login(client, OWNER_PHONE_SEED, OWNER_PIN_SEED))
    mem = client.post(
        "/api/v1/admin/members",
        json={"full_name": "عضو حجز مسبق", "phone": "94111111", "pin": "112233", "grant_initial_package": True},
        headers=owner_hdr,
    )
    assert mem.status_code == 201
    client.post("/api/v1/auth/logout", headers=owner_hdr)

    # Pick a future Saturday so Sat, Sun, Mon, Tue are all open working days
    sat = _next_wd(5, ahead=1)
    sun = sat + timedelta(days=1)
    next_sat = sat + timedelta(days=7)

    # Admin closes Monday of that week and session 1 of Sunday
    mon = sat + timedelta(days=2)
    owner_hdr = _csrf(_login(client, OWNER_PHONE_SEED, OWNER_PIN_SEED))
    assert client.post("/api/v1/admin/schedule/close-date", json={"date_str": mon.isoformat(), "reason": "إغلاق صيانة"}, headers=owner_hdr).status_code == 200
    assert client.post("/api/v1/admin/schedule/close-session", json={"date_str": sun.isoformat(), "session_rule_id": 1, "reason": "صيانة الحصة"}, headers=owner_hdr).status_code == 200
    client.post("/api/v1/auth/logout", headers=owner_hdr)

    m_hdr = _csrf(_login(client, "94111111", "112233"))
    wk = client.get(f"/api/v1/member/availability/week?start={sat.isoformat()}")
    assert wk.status_code == 200
    wj = wk.json()
    assert len(wj["days"]) == 7 and wj["week_start"] == sat.isoformat() and wj["weekly_limit"] == 2

    # Closed date rejected
    assert client.post("/api/v1/member/bookings", json={"session_date": mon.isoformat(), "session_rule_id": 1}, headers=m_hdr).status_code == 400
    # Closed session rejected
    assert client.post("/api/v1/member/bookings", json={"session_date": sun.isoformat(), "session_rule_id": 1}, headers=m_hdr).status_code == 400
    # Open session in next week succeeds
    r_next = client.post("/api/v1/member/bookings", json={"session_date": next_sat.isoformat(), "session_rule_id": 1}, headers=m_hdr)
    assert r_next.status_code == 201


def test_14_weekly_limit_two_distinct_days_and_cancellation_rules(client):
    from backend.services import WEEKLY_LIMIT_MESSAGE, business_week_bounds
    # Verify week boundaries (Sat -> Fri)
    sat = _next_wd(5, ahead=1)
    sun = sat + timedelta(days=1)
    mon = sat + timedelta(days=3)
    fri = sat + timedelta(days=6)
    assert business_week_bounds(sat) == (sat, fri)
    assert business_week_bounds(sun) == (sat, fri)
    assert business_week_bounds(fri) == (sat, fri)

    owner_hdr = _csrf(_login(client, OWNER_PHONE_SEED, OWNER_PIN_SEED))
    mem = client.post(
        "/api/v1/admin/members",
        json={"full_name": "عضو حد أسبوعي", "phone": "94222222", "pin": "223344", "grant_initial_package": True},
        headers=owner_hdr,
    )
    assert mem.status_code == 201
    client.post("/api/v1/auth/logout", headers=owner_hdr)

    m_hdr = _csrf(_login(client, "94222222", "223344"))
    # 1st booking on Saturday succeeds
    b1 = client.post("/api/v1/member/bookings", json={"session_date": sat.isoformat(), "session_rule_id": 1}, headers=m_hdr)
    assert b1.status_code == 201
    b1_id = b1.json()["booking"]["id"]

    # Same-day second booking rejected
    same_day = client.post("/api/v1/member/bookings", json={"session_date": sat.isoformat(), "session_rule_id": 2}, headers=m_hdr)
    assert same_day.status_code == 409

    # 2nd booking on Sunday succeeds (weekly limit reached)
    b2 = client.post("/api/v1/member/bookings", json={"session_date": sun.isoformat(), "session_rule_id": 2}, headers=m_hdr)
    assert b2.status_code == 201
    b2_id = b2.json()["booking"]["id"]

    # 3rd booking on Monday rejected with exact Arabic message
    b3 = client.post("/api/v1/member/bookings", json={"session_date": mon.isoformat(), "session_rule_id": 1}, headers=m_hdr)
    assert b3.status_code == 409
    assert b3.json()["detail"] == WEEKLY_LIMIT_MESSAGE

    # Member eligible cancel restores credit & weekly allowance
    c1 = client.post(f"/api/v1/member/bookings/{b1_id}/cancel", json={"reason": "إلغاء"}, headers=m_hdr)
    assert c1.status_code == 200 and c1.json()["credits_remaining"] == 7

    # Now Monday booking succeeds!
    b3_ok = client.post("/api/v1/member/bookings", json={"session_date": mon.isoformat(), "session_rule_id": 1}, headers=m_hdr)
    assert b3_ok.status_code == 201
    b3_id = b3_ok.json()["booking"]["id"]

    # Owner cancels b2 WITH refund -> restores weekly allowance
    client.post("/api/v1/auth/logout", headers=m_hdr)
    owner_hdr = _csrf(_login(client, OWNER_PHONE_SEED, OWNER_PIN_SEED))
    c2 = client.post(f"/api/v1/admin/bookings/{b2_id}/cancel", json={"reason": "إلغاء إداري مع استرداد", "refund_credit": True}, headers=owner_hdr)
    assert c2.status_code == 200

    # Mark b3 as no_show -> must NOT free weekly allowance
    ns = client.post(f"/api/v1/admin/bookings/{b3_id}/status", json={"status": "no_show"}, headers=owner_hdr)
    assert ns.status_code == 200
    client.post("/api/v1/auth/logout", headers=owner_hdr)

    # Member can book 1 more day (Tue) since b2 refunded (only b3 no_show counts = 1/2)
    tue = sat + timedelta(days=4)
    wed = sat + timedelta(days=5)
    m_hdr = _csrf(_login(client, "94222222", "223344"))
    assert client.post("/api/v1/member/bookings", json={"session_date": tue.isoformat(), "session_rule_id": 1}, headers=m_hdr).status_code == 201
    # Wednesday MUST be rejected (no_show on Mon + active on Tue = 2/2)
    b_wed = client.post("/api/v1/member/bookings", json={"session_date": wed.isoformat(), "session_rule_id": 1}, headers=m_hdr)
    assert b_wed.status_code == 409 and b_wed.json()["detail"] == WEEKLY_LIMIT_MESSAGE


def test_15_weekly_limit_concurrent_race(client):
    from concurrent.futures import ThreadPoolExecutor
    from backend.database import SessionLocal
    from backend.services import create_booking_atomic

    owner_hdr = _csrf(_login(client, OWNER_PHONE_SEED, OWNER_PIN_SEED))
    mem = client.post(
        "/api/v1/admin/members",
        json={"full_name": "عضو تزامن أسبوعي", "phone": "94333333", "pin": "334455", "grant_initial_package": True},
        headers=owner_hdr,
    )
    assert mem.status_code == 201
    mid = mem.json()["member"]["id"]

    sat = _next_wd(5, ahead=1)
    sun = sat + timedelta(days=1)
    mon = sat + timedelta(days=3)

    # First booking takes 1/2
    with SessionLocal() as db:
        create_booking_atomic(db, mid, sat.isoformat(), 3)
        db.commit()

    # Race Sunday and Monday concurrently -> strictly ONE may succeed!
    def _try(d_iso):
        with SessionLocal() as db:
            try:
                create_booking_atomic(db, mid, d_iso, 1)
                db.commit()
                return "ok"
            except Exception:
                db.rollback()
                return "blocked"

    with ThreadPoolExecutor(max_workers=2) as ex:
        res = list(ex.map(_try, [sun.isoformat(), mon.isoformat()]))
    assert res.count("ok") == 1 and res.count("blocked") == 1


def test_16_css_contrast_and_intro_fade_transition(client):
    css = (ROOT / "public/css/styles.css").read_text(encoding="utf-8")
    # Cream section overrides must cover .section-header p and .service-item p with dark text
    assert ".section-cream .section-header p" in css
    assert ".section-cream .service-item p" in css
    assert "#3d2f2e" in css
    assert "select.form-control option" in css
    assert "color-scheme: dark;" in css

    # Intro fade-to-black transition elements
    home = client.get("/").text
    assert 'id="intro-fade-veil"' in home
    intro_js = (ROOT / "public/js/intro.js").read_text(encoding="utf-8")
    assert "FADE_LEAD_SECONDS" in intro_js
    assert "DARK_HOLD_MS" in intro_js
    assert "prefersReducedMotion" in intro_js
    assert "is-revealing-home" in intro_js


def test_17_navigation_structure_and_owner_session_persistence(client):
    home = client.get("/").text
    assert 'href="/"' in home and 'href="/about"' in home and 'href="/services"' in home and 'href="/login"' in home
    assert 'href="/gallery"' not in home

    # Login as owner and verify /admin loads cleanly with WhatsApp tab and hash navigation
    owner_hdr = _csrf(_login(client, OWNER_PHONE_SEED, OWNER_PIN_SEED))
    admin_html = client.get("/admin").text
    assert 'data-tab="whatsapp"' in admin_html
    assert 'data-tab="overview"' in admin_html
    assert 'data-tab="members"' in admin_html
    assert 'data-tab="bookings"' in admin_html
    assert 'data-tab="schedule"' in admin_html
    assert 'data-tab="ledger"' in admin_html
    assert 'data-tab="audit"' in admin_html
    assert 'data-tab="content"' in admin_html
    assert "محتوى الموقع والمعرض" not in admin_html
    assert "popstate" in admin_html
    client.post("/api/v1/auth/logout", headers=owner_hdr)


def test_18_whatsapp_settings_and_outbox_rules(client):
    # Owner login
    owner_hdr = _csrf(_login(client, OWNER_PHONE_SEED, OWNER_PIN_SEED))

    # 1) Initial status: not_configured
    r0 = client.get("/api/v1/admin/whatsapp/settings")
    assert r0.status_code == 200
    s0 = r0.json()["settings"]
    assert s0["status"] == "not_configured"
    assert s0["status_message"] == "لم يتم إعداد ربط واتساب بعد."
    assert s0["can_test_connection"] is False
    assert "access_token" not in str(r0.json()).lower() or "access_token_set" in str(r0.json()).lower()

    # 2) Save recipient phone (distinct from owner login phone!) -> recipient_only
    r1 = client.put("/api/v1/admin/whatsapp/settings", json={
        "recipient_phone": "96891234567",
        "notifications_enabled": True,
        "notify_new_booking": True,
        "notify_member_cancel": True,
        "notify_admin_cancel": True,
    }, headers=owner_hdr)
    assert r1.status_code == 200
    s1 = r1.json()["settings"]
    assert s1["status"] == "recipient_only"
    assert s1["status_message"] == "تم حفظ رقم استقبال الإشعارات، لكن ربط واتساب الرسمي لم يكتمل بعد."
    assert s1["can_test_connection"] is False

    # 3) Test connection rejected (400) while unconfigured (no fake success!)
    rt = client.post("/api/v1/admin/whatsapp/test", headers=owner_hdr)
    assert rt.status_code == 400

    # 4) Create test member and make booking -> booking SUCCEEDS & notification event recorded (disabled/not delivered)
    mem = client.post(
        "/api/v1/admin/members",
        json={"full_name": "عضو إشعارات", "phone": "94444444", "pin": "445566", "grant_initial_package": True},
        headers=owner_hdr,
    )
    assert mem.status_code == 201
    client.post("/api/v1/auth/logout", headers=owner_hdr)

    # Member must be blocked from admin WhatsApp settings (403)
    m_hdr = _csrf(_login(client, "94444444", "445566"))
    assert client.get("/api/v1/admin/whatsapp/settings").status_code == 403

    sat = _next_wd(5, ahead=6).isoformat()
    bk = client.post("/api/v1/member/bookings", json={"session_date": sat, "session_rule_id": 2}, headers=m_hdr)
    assert bk.status_code == 201
    bk_id = bk.json()["booking"]["id"]

    # Member cancel -> cancellation notification recorded
    cn = client.post(f"/api/v1/member/bookings/{bk_id}/cancel", json={"reason": "اختبار إشعار"}, headers=m_hdr)
    assert cn.status_code == 200
    client.post("/api/v1/auth/logout", headers=m_hdr)

    # Check notification history as owner: masked recipient, no fake 'delivered', events exist
    owner_hdr = _csrf(_login(client, OWNER_PHONE_SEED, OWNER_PIN_SEED))
    hist = client.get("/api/v1/admin/whatsapp/settings").json()["events"]
    types = {e["event_type"] for e in hist}
    assert "booking_created" in types
    assert "booking_cancelled_member" in types
    for e in hist:
        assert "96891234567" not in e["recipient_masked"]
        assert e["status"] not in ("delivered", "connected")

    # 5) Remove recipient -> back to not_configured
    r_clr = client.put("/api/v1/admin/whatsapp/settings", json={
        "recipient_phone": "",
        "notifications_enabled": False,
        "notify_new_booking": True,
        "notify_member_cancel": True,
        "notify_admin_cancel": True,
    }, headers=owner_hdr)
    assert r_clr.status_code == 200
    assert r_clr.json()["settings"]["status"] == "not_configured"


def test_19_admin_backup_export_and_neon_url_normalization(client):
    from backend.database import normalize_database_url
    # Neon/Render URL normalization to psycopg v3
    assert normalize_database_url("postgres://u:p@ep.neon.tech/db?sslmode=require").startswith("postgresql+psycopg://")
    assert normalize_database_url("postgresql://u:p@ep.neon.tech/db?sslmode=require").startswith("postgresql+psycopg://")
    assert normalize_database_url("sqlite:///./data/test.sqlite3").startswith("sqlite:///")

    # Member must be blocked (403)
    owner_hdr = _csrf(_login(client, OWNER_PHONE_SEED, OWNER_PIN_SEED))
    r_bk = client.get("/api/v1/admin/backup/export")
    assert r_bk.status_code == 200
    assert "attachment;" in r_bk.headers.get("content-disposition", "")
    assert "no-store" in r_bk.headers.get("cache-control", "")
    data = r_bk.json()
    assert data["app"] == "al-muriyat-equestrian"
    for tbl in [
        "accounts", "session_rules", "schedule_config", "bookings",
        "credit_transactions", "closed_dates", "open_date_overrides",
        "closed_sessions", "site_settings", "audit_logs", "notification_events",
    ]:
        assert tbl in data["tables"]
    # Zero plaintext PIN leak inside exported backup
    raw = r_bk.text
    assert OWNER_PIN_SEED not in raw
    assert "$argon2id$" in raw
    client.post("/api/v1/auth/logout", headers=owner_hdr)

    # Confirm non-admin cannot export backup
    owner_hdr = _csrf(_login(client, OWNER_PHONE_SEED, OWNER_PIN_SEED))
    mem = client.post(
        "/api/v1/admin/members",
        json={"full_name": "عضو نسخ احتياطي", "phone": "94555555", "pin": "556677", "grant_initial_package": True},
        headers=owner_hdr,
    )
    assert mem.status_code == 201
    client.post("/api/v1/auth/logout", headers=owner_hdr)
    _login(client, "94555555", "556677")
    assert client.get("/api/v1/admin/backup/export").status_code == 403


def test_20_uq_active_member_day_compiles_for_postgresql_and_sqlite():
    from sqlalchemy.dialects import postgresql, sqlite
    from sqlalchemy.schema import CreateIndex
    from backend.models import Booking

    idx = next(i for i in Booking.__table__.indexes if i.name == "uq_active_member_day")
    assert idx.unique is True

    pg_ddl = str(CreateIndex(idx).compile(dialect=postgresql.dialect()))
    assert "CREATE UNIQUE INDEX uq_active_member_day ON bookings (member_id, session_date)" in pg_ddl
    assert "WHERE status = 'active'" in pg_ddl, pg_ddl

    sq_ddl = str(CreateIndex(idx).compile(dialect=sqlite.dialect()))
    assert "CREATE UNIQUE INDEX uq_active_member_day ON bookings (member_id, session_date)" in sq_ddl
    assert "WHERE status = 'active'" in sq_ddl, sq_ddl


def test_21_production_fail_fast_missing_db_or_sqlite():
    import subprocess
    base_env = {"PATH": os.environ.get("PATH", ""), "APP_SECRET_KEY": "x" * 32, "OWNER_PIN": "987654"}

    # Missing DATABASE_URL in APP_ENV=production
    env1 = {**base_env, "APP_ENV": "production"}
    r1 = subprocess.run([sys.executable, "-c", "import backend.config"], cwd=str(ROOT), env=env1, capture_output=True, text=True)
    assert r1.returncode != 0 and "DATABASE_URL" in (r1.stderr + r1.stdout)

    # SQLite DATABASE_URL in RENDER=true
    env2 = {**base_env, "RENDER": "true", "DATABASE_URL": "sqlite:///./should_fail.sqlite3"}
    r2 = subprocess.run([sys.executable, "-c", "import backend.config"], cwd=str(ROOT), env=env2, capture_output=True, text=True)
    assert r2.returncode != 0 and "PostgreSQL" in (r2.stderr + r2.stdout)


def test_22_owner_pin_no_hardcoded_default_and_bootstrap_refused():
    import subprocess
    from pathlib import Path as _P
    cfg_src = (_P(ROOT) / "backend" / "config.py").read_text(encoding="utf-8")
    assert 'get_env_str("OWNER_PIN", "")' in cfg_src
    assert 'os.getenv("OWNER_PIN", "126767")' not in cfg_src
    assert "126767" not in cfg_src

    tmp_fresh = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
    tmp_fresh.close()
    try:
        env = {
            "PATH": os.environ.get("PATH", ""),
            "DATABASE_URL": f"sqlite:///{tmp_fresh.name}",
            "APP_SECRET_KEY": "x" * 32,
            "OWNER_PIN": "",
        }
        code = (
            "from backend.database import SessionLocal; "
            "from backend.seed import init_db_and_seed; "
            "db = SessionLocal(); init_db_and_seed(db); db.close()"
        )
        r = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), env=env, capture_output=True, text=True)
        assert r.returncode != 0 and "OWNER_PIN" in (r.stderr + r.stdout)
    finally:
        os.unlink(tmp_fresh.name)


def test_23_alembic_migrations_fresh_and_existing_db():
    import subprocess
    from sqlalchemy import create_engine, inspect, text as _text

    # Fresh empty DB
    tmp_new = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
    tmp_new.close()
    try:
        env = os.environ.copy()
        env["DATABASE_URL"] = f"sqlite:///{tmp_new.name}"
        r = subprocess.run(["alembic", "upgrade", "head"], cwd=str(ROOT), env=env, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        eng = create_engine(f"sqlite:///{tmp_new.name}", future=True)
        try:
            tables = set(inspect(eng).get_table_names())
            assert {"accounts", "bookings", "credit_transactions", "session_rules", "alembic_version"}.issubset(tables)
            with eng.connect() as conn:
                idx_sql = conn.execute(
                    _text("SELECT sql FROM sqlite_master WHERE type='index' AND name='uq_active_member_day'")
                ).scalar()
                assert idx_sql and "where" in idx_sql.lower() and "active" in idx_sql.lower()
                ver = conn.execute(_text("SELECT version_num FROM alembic_version")).scalar()
                assert ver == "0002_fix_uq_active_member_day_pg"
        finally:
            eng.dispose()
    finally:
        os.unlink(tmp_new.name)

    # Existing populated DB: upgrade head preserves rows and repairs non-partial index
    tmp_ex = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
    tmp_ex.close()
    try:
        env = os.environ.copy()
        env["DATABASE_URL"] = f"sqlite:///{tmp_ex.name}"
        seed_code = (
            "from backend.database import SessionLocal; "
            "from backend.seed import init_db_and_seed; "
            "db = SessionLocal(); init_db_and_seed(db); db.close()"
        )
        assert subprocess.run([sys.executable, "-c", seed_code], cwd=str(ROOT), env=env, capture_output=True).returncode == 0
        # Simulate broken non-partial index before migration
        eng = create_engine(f"sqlite:///{tmp_ex.name}", future=True)
        with eng.begin() as conn:
            conn.execute(_text("DROP INDEX uq_active_member_day"))
            conn.execute(_text("CREATE UNIQUE INDEX uq_active_member_day ON bookings (member_id, session_date)"))
            before_accounts = conn.execute(_text("SELECT COUNT(*) FROM accounts")).scalar()
        eng.dispose()
        assert before_accounts == 1

        r = subprocess.run(["alembic", "upgrade", "head"], cwd=str(ROOT), env=env, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr

        eng2 = create_engine(f"sqlite:///{tmp_ex.name}", future=True)
        try:
            with eng2.connect() as conn:
                after_accounts = conn.execute(_text("SELECT COUNT(*) FROM accounts")).scalar()
                idx_sql = conn.execute(
                    _text("SELECT sql FROM sqlite_master WHERE type='index' AND name='uq_active_member_day'")
                ).scalar()
                assert after_accounts == before_accounts
                assert idx_sql and "where" in idx_sql.lower() and "active" in idx_sql.lower()
        finally:
            eng2.dispose()
    finally:
        os.unlink(tmp_ex.name)


def test_24_backup_export_and_safe_restore_roundtrip(client):
    import json as _json
    from sqlalchemy import create_engine, text as _text
    from scripts.restore_backup import restore_backup, validate_backup_payload

    hdr = _csrf(_login(client, OWNER_PHONE_SEED, OWNER_PIN_SEED))
    resp = client.get("/api/v1/admin/backup/export", headers=hdr)
    assert resp.status_code == 200
    backup = resp.json()
    assert backup["schema_version"] == 1
    assert "auth_sessions" not in backup["tables"]

    # Reject tampered backups
    with pytest.raises(ValueError):
        validate_backup_payload({**backup, "schema_version": 99})
    bad_sess = {**backup, "tables": {**backup["tables"], "auth_sessions": []}}
    with pytest.raises(ValueError):
        validate_backup_payload(bad_sess)

    tmp_json = tempfile.NamedTemporaryFile(suffix=".json", mode="w", encoding="utf-8", delete=False)
    tmp_json.write(_json.dumps(backup, ensure_ascii=False))
    tmp_json.close()
    tmp_db = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
    tmp_db.close()
    try:
        counts = restore_backup(Path(tmp_json.name), f"sqlite:///{tmp_db.name}")
        assert counts["accounts"] == len(backup["tables"]["accounts"])
        assert counts["bookings"] == len(backup["tables"]["bookings"])

        # Refuse accidental overwrite on non-empty DB
        with pytest.raises(RuntimeError):
            restore_backup(Path(tmp_json.name), f"sqlite:///{tmp_db.name}", skip_existing=False)

        # Verify no auth_sessions restored
        eng = create_engine(f"sqlite:///{tmp_db.name}", future=True)
        try:
            with eng.connect() as conn:
                sess_cnt = conn.execute(_text("SELECT COUNT(*) FROM auth_sessions")).scalar()
                assert sess_cnt == 0
        finally:
            eng.dispose()
    finally:
        os.unlink(tmp_json.name)
        os.unlink(tmp_db.name)


def test_25_env_parsing_helpers_and_empty_string_defaults(monkeypatch):
    from backend.config import get_env_bool, get_env_float, get_env_int, get_env_str

    # get_env_str
    monkeypatch.delenv("TEST_STR", raising=False)
    assert get_env_str("TEST_STR", "fallback") == "fallback"
    monkeypatch.setenv("TEST_STR", "")
    assert get_env_str("TEST_STR", "fallback") == "fallback"
    monkeypatch.setenv("TEST_STR", "   \t  ")
    assert get_env_str("TEST_STR", "fallback") == "fallback"
    monkeypatch.setenv("TEST_STR", "  ok  ")
    assert get_env_str("TEST_STR", "fallback") == "ok"

    # get_env_int
    monkeypatch.delenv("TEST_INT", raising=False)
    assert get_env_int("TEST_INT", 5, min_value=1) == 5
    for blank in ("", "   ", "\t\n"):
        monkeypatch.setenv("TEST_INT", blank)
        assert get_env_int("TEST_INT", 5, min_value=1) == 5
    monkeypatch.setenv("TEST_INT", " 12 ")
    assert get_env_int("TEST_INT", 5, min_value=1, max_value=20) == 12
    for bad in ("abc", "3.5", "0", "25"):
        monkeypatch.setenv("TEST_INT", bad)
        with pytest.raises(ValueError) as exc_info:
            get_env_int("TEST_INT", 5, min_value=1, max_value=20)
        assert "TEST_INT" in str(exc_info.value)

    # get_env_float
    monkeypatch.delenv("TEST_FLOAT", raising=False)
    assert get_env_float("TEST_FLOAT", 1.5, min_value=0.0) == 1.5
    monkeypatch.setenv("TEST_FLOAT", "   ")
    assert get_env_float("TEST_FLOAT", 1.5, min_value=0.0) == 1.5
    monkeypatch.setenv("TEST_FLOAT", "2.75")
    assert get_env_float("TEST_FLOAT", 1.5, min_value=0.0, max_value=5.0) == 2.75
    for bad in ("nope", "-1.0", "9.9"):
        monkeypatch.setenv("TEST_FLOAT", bad)
        with pytest.raises(ValueError) as exc_info:
            get_env_float("TEST_FLOAT", 1.5, min_value=0.0, max_value=5.0)
        assert "TEST_FLOAT" in str(exc_info.value)

    # get_env_bool
    monkeypatch.delenv("TEST_BOOL", raising=False)
    assert get_env_bool("TEST_BOOL", True) is True
    monkeypatch.setenv("TEST_BOOL", "")
    assert get_env_bool("TEST_BOOL", True) is True
    monkeypatch.setenv("TEST_BOOL", "   ")
    assert get_env_bool("TEST_BOOL", False) is False
    for tval in ("true", "TRUE", "1", "yes", "on"):
        monkeypatch.setenv("TEST_BOOL", tval)
        assert get_env_bool("TEST_BOOL", False) is True
    for fval in ("false", "FALSE", "0", "no", "off"):
        monkeypatch.setenv("TEST_BOOL", fval)
        assert get_env_bool("TEST_BOOL", True) is False
    monkeypatch.setenv("TEST_BOOL", "maybe")
    with pytest.raises(ValueError) as exc_info:
        get_env_bool("TEST_BOOL", False)
    assert "TEST_BOOL" in str(exc_info.value)


def test_26_config_module_handles_empty_whitespace_and_invalid_env():
    import json as _json
    import subprocess

    tmp_cfg_db = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
    tmp_cfg_db.close()
    try:
        # 1. All optional env vars set to empty/whitespace -> safe defaults, no crash
        env_blank = {
            "PATH": os.environ.get("PATH", ""),
            "DATABASE_URL": f"sqlite:///{tmp_cfg_db.name}",
            "APP_SECRET_KEY": "   ",
            "SECRET_KEY": "fallback-secret-key-at-least-16-chars",
            "OWNER_PIN": "987654",
            "OWNER_PHONE": "   ",
            "OWNER_USERNAME": "",
            "OWNER_DISPLAY_NAME": " ",
            "VIDEO_VERSION": "",
            "SESSION_TTL_HOURS": "",
            "COOKIE_SECURE": "   ",
            "WHATSAPP_ENABLED": "",
            "LOGIN_MAX_ATTEMPTS": "",
            "LOGIN_WINDOW_SECONDS": "   ",
            "LOGIN_LOCKOUT_SECONDS": "",
        }
        code = (
            "import json, backend.config as c; "
            "print(json.dumps({"
            "'LOGIN_MAX_ATTEMPTS': c.LOGIN_MAX_ATTEMPTS, "
            "'LOGIN_WINDOW_SECONDS': c.LOGIN_WINDOW_SECONDS, "
            "'LOGIN_LOCKOUT_SECONDS': c.LOGIN_LOCKOUT_SECONDS, "
            "'SESSION_TTL_HOURS': c.SESSION_TTL_HOURS, "
            "'COOKIE_SECURE': c.COOKIE_SECURE, "
            "'WHATSAPP_ENABLED': c.WHATSAPP_ENABLED, "
            "'VIDEO_VERSION': c.VIDEO_VERSION, "
            "'OWNER_PHONE_SEED': c.OWNER_PHONE_SEED, "
            "'OWNER_USERNAME_SEED': c.OWNER_USERNAME_SEED, "
            "'APP_SECRET_KEY_OK': c.APP_SECRET_KEY == 'fallback-secret-key-at-least-16-chars'"
            "}))"
        )
        r = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), env=env_blank, capture_output=True, text=True)
        assert r.returncode == 0, f"Config crashed on empty env vars: {r.stderr}"
        data = _json.loads(r.stdout.strip())
        assert data == {
            "LOGIN_MAX_ATTEMPTS": 5,
            "LOGIN_WINDOW_SECONDS": 300,
            "LOGIN_LOCKOUT_SECONDS": 600,
            "SESSION_TTL_HOURS": 72,
            "COOKIE_SECURE": False,
            "WHATSAPP_ENABLED": False,
            "VIDEO_VERSION": "1",
            "OWNER_PHONE_SEED": "97822377",
            "OWNER_USERNAME_SEED": "owner_admin",
            "APP_SECRET_KEY_OK": True,
        }

        # 2. Production COOKIE_SECURE="" still defaults securely to True
        env_prod = {
            "PATH": os.environ.get("PATH", ""),
            "APP_ENV": "production",
            "DATABASE_URL": "postgresql://user:pass@localhost:5432/testdb",
            "APP_SECRET_KEY": "prod-secret-key-at-least-16-chars",
            "OWNER_PIN": "987654",
            "COOKIE_SECURE": "",
            "LOGIN_MAX_ATTEMPTS": "",
        }
        r_prod = subprocess.run(
            [sys.executable, "-c", "import backend.config as c; print(c.COOKIE_SECURE, c.LOGIN_MAX_ATTEMPTS)"],
            cwd=str(ROOT),
            env=env_prod,
            capture_output=True,
            text=True,
        )
        assert r_prod.returncode == 0, r_prod.stderr
        assert r_prod.stdout.strip() == "True 5"

        # 3. Invalid non-empty LOGIN_MAX_ATTEMPTS fails with clear message naming variable
        env_bad_int = {**env_blank, "LOGIN_MAX_ATTEMPTS": "not-a-number"}
        r_bad = subprocess.run([sys.executable, "-c", "import backend.config"], cwd=str(ROOT), env=env_bad_int, capture_output=True, text=True)
        assert r_bad.returncode != 0 and "LOGIN_MAX_ATTEMPTS" in (r_bad.stderr + r_bad.stdout)

        # 4. Short APP_SECRET_KEY fails with clear message without echoing the secret
        short_secret = "too-short-123"
        env_bad_sec = {**env_blank, "APP_SECRET_KEY": short_secret}
        r_sec = subprocess.run([sys.executable, "-c", "import backend.config"], cwd=str(ROOT), env=env_bad_sec, capture_output=True, text=True)
        combined = r_sec.stderr + r_sec.stdout
        assert r_sec.returncode != 0 and "APP_SECRET_KEY" in combined and short_secret not in combined
    finally:
        os.unlink(tmp_cfg_db.name)


def test_27_owner_pin_bootstrap_and_restart_matrix(monkeypatch):
    from sqlalchemy import create_engine, select as _sel
    from sqlalchemy.orm import sessionmaker
    from backend.config import get_startup_env_report
    from backend.models import Account as _Acc
    from backend.security import verify_pin as _vpin
    from backend.seed import init_db_and_seed as _seed

    tmp_db = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
    tmp_db.close()
    eng = create_engine(f"sqlite:///{tmp_db.name}", future=True)
    LocalSession = sessionmaker(bind=eng, autoflush=False, autocommit=False, expire_on_commit=False, future=True)
    try:
        # 1. New DB + OWNER_PIN missing -> refused, no owner created
        monkeypatch.delenv("OWNER_PIN", raising=False)
        report = get_startup_env_report(owner_exists=False)
        assert "OWNER_PIN" in report["missing_required"]
        with LocalSession() as db:
            with pytest.raises(RuntimeError) as exc1:
                _seed(db)
            assert "OWNER_PIN" in str(exc1.value)

        # 2. New DB + OWNER_PIN empty/whitespace -> refused
        for blank in ("", "   "):
            monkeypatch.setenv("OWNER_PIN", blank)
            with LocalSession() as db:
                with pytest.raises(RuntimeError) as exc2:
                    _seed(db)
                assert "OWNER_PIN" in str(exc2.value)

        # 3. New DB + OWNER_PIN invalid -> refused without echoing value
        bad_pin = "12ab34"
        monkeypatch.setenv("OWNER_PIN", bad_pin)
        with LocalSession() as db:
            with pytest.raises(RuntimeError) as exc3:
                _seed(db)
            assert "OWNER_PIN" in str(exc3.value) and bad_pin not in str(exc3.value)

        # 4. New DB + valid OWNER_PIN -> creates single OWNER_ADMIN with Argon2id hash
        monkeypatch.setenv("OWNER_PIN", "654321")
        with LocalSession() as db:
            _seed(db)
            owners = db.scalars(_sel(_Acc).where(_Acc.role == "OWNER_ADMIN")).all()
            assert len(owners) == 1
            orig_hash = owners[0].pin_hash
            assert orig_hash.startswith("$argon2id$") and _vpin("654321", orig_hash)

        # 5. Pre-initialized DB + OWNER_PIN unset -> starts cleanly, hash untouched
        monkeypatch.delenv("OWNER_PIN", raising=False)
        assert "OWNER_PIN" not in get_startup_env_report(owner_exists=True)["missing_required"]
        with LocalSession() as db:
            _seed(db)
            owners = db.scalars(_sel(_Acc).where(_Acc.role == "OWNER_ADMIN")).all()
            assert len(owners) == 1 and owners[0].pin_hash == orig_hash

        # 6. Pre-initialized DB + different OWNER_PIN across 3 restarts -> no duplicate, no overwrite
        monkeypatch.setenv("OWNER_PIN", "112233")
        for _ in range(3):
            with LocalSession() as db:
                _seed(db)
                owners = db.scalars(_sel(_Acc).where(_Acc.role == "OWNER_ADMIN")).all()
                assert len(owners) == 1 and owners[0].pin_hash == orig_hash
                assert _vpin("654321", owners[0].pin_hash)
    finally:
        eng.dispose()
        os.unlink(tmp_db.name)


def test_28_production_requires_secret_key_env():
    import subprocess
    env = {
        "PATH": os.environ.get("PATH", ""),
        "APP_ENV": "production",
        "DATABASE_URL": "postgresql://user:pass@localhost:5432/testdb",
        "OWNER_PIN": "987654",
    }
    r = subprocess.run([sys.executable, "-c", "import backend.config"], cwd=str(ROOT), env=env, capture_output=True, text=True)
    combined = r.stderr + r.stdout
    assert r.returncode != 0 and "APP_SECRET_KEY" in combined and "987654" not in combined


def test_29_services_page_and_frontend_separation_and_video_hashes(client):
    import hashlib
    r = client.get("/services")
    assert r.status_code == 200
    assert 'dir="rtl"' in r.text and 'lang="ar"' in r.text
    assert "17:00" in r.text and "18:00" in r.text and "19:00" in r.text and "20:00" in r.text
    assert OWNER_PIN_SEED not in r.text

    fe = ROOT / "frontend"
    for required in (
        "index.html",
        "about.html",
        "services.html",
        "login.html",
        "member-dashboard.html",
        "admin-dashboard.html",
        "_redirects",
        "assets/css/styles.css",
        "assets/js/config.js",
        "assets/js/common.js",
        "assets/js/intro.js",
        "assets/videos/horse-idle.mp4",
        "assets/videos/horse-gallop.mp4",
    ):
        assert (fe / required).exists(), f"Missing frontend/{required}"

    expected = {
        "horse-idle.mp4": ("d3db27acf463e91a698ab1b6bf4b36c876e245efb24a90a6929798438e1afe75", 7_334_485),
        "horse-gallop.mp4": ("906ce6e07757cd035e16253a8fa07837b50b52a5bc82c67d24f5582b808d269e", 4_090_950),
    }
    for name, (exp_hash, exp_size) in expected.items():
        for base in (ROOT / "public/assets/videos", fe / "assets/videos"):
            data = (base / name).read_bytes()
            assert len(data) == exp_size, f"Size mismatch: {base / name}"
            assert hashlib.sha256(data).hexdigest() == exp_hash, f"Hash mismatch: {base / name}"


def test_30_cors_origins_parsing_rejects_wildcard():
    import json as _json, subprocess
    tmp_db = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
    tmp_db.close()
    try:
        env = {
            "PATH": os.environ.get("PATH", ""),
            "DATABASE_URL": f"sqlite:///{tmp_db.name}",
            "APP_SECRET_KEY": "cors-test-secret-key-at-least-16",
            "OWNER_PIN": "987654",
            "CORS_ORIGINS": "https://al-muriyat.pages.dev/, *, https://example.com",
        }
        r = subprocess.run(
            [sys.executable, "-c", "import json, backend.config as c; print(json.dumps(c.CORS_ORIGINS))"],
            cwd=str(ROOT), env=env, capture_output=True, text=True,
        )
        assert r.returncode == 0, r.stderr
        assert _json.loads(r.stdout.strip()) == ["https://al-muriyat.pages.dev", "https://example.com"]
    finally:
        os.unlink(tmp_db.name)


def test_31_whatsapp_click_to_chat_redirect_url(client):
    from urllib.parse import parse_qs, unquote, urlparse
    from backend.services import normalize_whatsapp_click_phone

    assert normalize_whatsapp_click_phone("97822377") == "96897822377"
    assert normalize_whatsapp_click_phone("+968 9782 2377") == "96897822377"
    assert normalize_whatsapp_click_phone("0096897822377") == "96897822377"
    assert normalize_whatsapp_click_phone("12345") == ""

    # Admin configures coach WhatsApp phone + creates test member with 8 credits
    ahdr = _csrf(_login(client, OWNER_PHONE_SEED, OWNER_PIN_SEED))
    r_wa = client.put(
        "/api/v1/admin/whatsapp/settings",
        json={"recipient_phone": "97822377", "notifications_enabled": False},
        headers=ahdr,
    )
    assert r_wa.status_code == 200

    rm = client.post(
        "/api/v1/admin/members",
        json={"full_name": "سالم العماني", "phone": "93334444", "pin": "456789"},
        headers=ahdr,
    )
    assert rm.status_code == 201
    mid = rm.json()["member"]["id"]
    r_pkg = client.post(f"/api/v1/admin/members/{mid}/packages", json={"note": "باقة اختبار واتساب"}, headers=ahdr)
    before_credits = r_pkg.json()["credits"] if r_pkg.status_code == 200 else rm.json()["member"]["credits"]

    # Member books a session -> 1 credit deducted + exact wa.me URL returned
    mhdr = _csrf(_login(client, "93334444", "456789"))
    target_date = _next_wd(5, ahead=7).isoformat()  # Saturday far ahead
    avail = client.get(f"/api/v1/member/availability?date={target_date}", headers=mhdr).json()
    rule_id = avail["sessions"][0]["session_rule_id"]

    r_book = client.post(
        "/api/v1/member/bookings",
        json={"session_date": target_date, "session_rule_id": rule_id},
        headers=mhdr,
    )
    assert r_book.status_code == 201, r_book.text
    body = r_book.json()
    assert body["credits_remaining"] == before_credits - 1
    wa_url = body["whatsapp_url"]
    assert wa_url and wa_url.startswith("https://wa.me/96897822377?text=")

    parsed = urlparse(wa_url)
    msg = unquote(parse_qs(parsed.query)["text"][0])
    assert "السلام عليكم كابتن، حبيت أبلغك أني سجلت في الحصة بنجاح في إسطبل الموريات للفروسية." in msg
    assert "الاسم: سالم العماني" in msg
    assert f"التاريخ: {target_date}" in msg
    assert "الوقت: 17:00 – 18:00" in msg
    assert "تم تأكيد حجزي في النظام. شكراً لك." in msg

    # Duplicate booking same day -> fails, NO credit deducted, NO whatsapp_url
    r_dup = client.post(
        "/api/v1/member/bookings",
        json={"session_date": target_date, "session_rule_id": rule_id},
        headers=mhdr,
    )
    assert r_dup.status_code in (400, 409)
    assert "whatsapp_url" not in r_dup.json()
    assert client.get("/api/v1/member/dashboard", headers=mhdr).json()["member"]["credits"] == before_credits - 1

    # Verify both member HTML pages perform immediate redirect + fallback link + pageshow refresh
    for rel in ("public/member.html", "frontend/member-dashboard.html"):
        html = (ROOT / rel).read_text(encoding="utf-8")
        assert "window.location.assign(res.whatsapp_url)" in html
        assert 'فتح واتساب يدوياً' in html
        assert 'window.addEventListener("pageshow"' in html
