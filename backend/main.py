from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import date

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from backend.config import (
    APP_NAME,
    APP_SLUG,
    BUILD_ID,
    CORS_ORIGINS,
    MUSCAT_TZ,
    PACKAGE_CREDIT_SIZE,
    PUBLIC_DIR,
    TIMEZONE_NAME,
    VIDEO_VERSION,
    WHATSAPP_ENABLED,
)
from backend.database import SessionLocal, get_db
from backend.models import (
    Account,
    AuditLog,
    Booking,
    ClosedDate,
    ClosedSession,
    CreditTransaction,
    GalleryAsset,
    NotificationEvent,
    OpenDateOverride,
    ScheduleConfig,
    SessionRule,
    SiteSetting,
    utc_now,
)
from backend.schemas import (
    AdminBookingCancelRequest,
    AdminBookingStatusRequest,
    AdminCloseDateRequest,
    AdminCloseSessionRequest,
    AdminGalleryUpdateRequest,
    AdminMemberCreateRequest,
    AdminMemberUpdateRequest,
    AdminPackageAddRequest,
    AdminPinResetRequest,
    AdminScheduleConfigRequest,
    AdminSiteSettingsUpdateRequest,
    BookingCancelRequest,
    BookingCreateRequest,
    LoginRequest,
)
from backend.security import (
    check_ip_rate_limit,
    clear_ip_failures,
    clear_session_cookies,
    create_session,
    get_session_and_account,
    hash_pin,
    is_account_locked,
    normalize_omani_phone,
    record_ip_failure,
    register_failed_login,
    require_csrf,
    reset_failed_login,
    revoke_account_sessions,
    validate_pin,
    verify_pin,
)
from backend.seed import init_db_and_seed
from backend.services import (
    add_package_credits,
    build_whatsapp_booking_url,
    cancel_booking_by_admin,
    cancel_booking_by_member,
    create_booking_atomic,
    MAX_WEEKLY_BOOKINGS,
    get_day_availability,
    WA_SETTING_KEYS,
    _set_setting,
    get_week_availability,
    get_whatsapp_settings,
    mask_phone,
    weekly_allowance_dates,
    get_working_weekdays,
    log_audit,
    muscat_now,
    parse_date_str,
    serialize_booking,
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db = SessionLocal()
    try:
        init_db_and_seed(db)
    finally:
        db.close()
    yield


app = FastAPI(title=APP_NAME, version="1.0.0", lifespan=lifespan)

if CORS_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-CSRF-Token"],
    )


@app.middleware("http")
async def headers_mw(request: Request, call_next):
    res = await call_next(request)
    res.headers.setdefault("X-Content-Type-Options", "nosniff")
    res.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    res.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if request.url.path.startswith("/api/"):
        res.headers["Cache-Control"] = "no-store, max-age=0"
    elif request.url.path in (
        "/", "/index.html", "/about", "/about.html", "/services", "/services.html",
        "/login", "/login.html", "/member", "/member-dashboard", "/member-dashboard.html",
        "/admin", "/admin-dashboard", "/admin-dashboard.html",
    ):
        res.headers["Cache-Control"] = "no-cache"
    return res


app.mount("/assets", StaticFiles(directory=str(PUBLIC_DIR / "assets")), name="assets")
app.mount("/css", StaticFiles(directory=str(PUBLIC_DIR / "css")), name="css")
app.mount("/js", StaticFiles(directory=str(PUBLIC_DIR / "js")), name="js")


def _require_auth(request: Request, db: Session = Depends(get_db)):
    sess, acc = get_session_and_account(request, db)
    if not sess or not acc:
        raise HTTPException(status_code=401, detail="يرجى تسجيل الدخول للمتابعة.")
    require_csrf(request, sess)
    return sess, acc


def require_member(auth=Depends(_require_auth)) -> Account:
    if auth[1].role != "MEMBER":
        raise HTTPException(status_code=403, detail="هذه الصفحة مخصصة لأعضاء الإسطبل فقط.")
    return auth[1]


def require_admin(auth=Depends(_require_auth)) -> Account:
    if auth[1].role != "OWNER_ADMIN":
        raise HTTPException(status_code=403, detail="ليس لديك صلاحية الوصول إلى لوحة الإدارة.")
    return auth[1]


def _acc_json(a: Account) -> dict:
    d = {"id": a.id, "full_name": a.full_name, "phone": a.phone, "role": a.role, "status": a.status}
    if a.role == "MEMBER":
        d["credits"] = a.credits
    return d


def _html(name: str) -> FileResponse:
    return FileResponse(PUBLIC_DIR / name, media_type="text/html; charset=utf-8")


# ---------- Pages ----------
@app.get("/", include_in_schema=False)
@app.get("/index.html", include_in_schema=False)
def p_home():
    html = (PUBLIC_DIR / "index.html").read_text(encoding="utf-8")
    html = html.replace("/assets/videos/horse-idle.mp4?v=1", f"/assets/videos/horse-idle.mp4?v={VIDEO_VERSION}")
    html = html.replace("/assets/videos/horse-gallop.mp4?v=1", f"/assets/videos/horse-gallop.mp4?v={VIDEO_VERSION}")
    return HTMLResponse(content=html, media_type="text/html; charset=utf-8")


@app.get("/about", include_in_schema=False)
@app.get("/about.html", include_in_schema=False)
def p_about(): return _html("about.html")


@app.get("/services", include_in_schema=False)
@app.get("/services.html", include_in_schema=False)
def p_services(): return _html("services.html")


@app.get("/login", include_in_schema=False)
@app.get("/login.html", include_in_schema=False)
def p_login(request: Request, db: Session = Depends(get_db)):
    _, acc = get_session_and_account(request, db)
    if acc:
        return RedirectResponse("/admin" if acc.role == "OWNER_ADMIN" else "/member", status_code=302)
    return _html("login.html")


@app.get("/member", include_in_schema=False)
@app.get("/member-dashboard", include_in_schema=False)
@app.get("/member-dashboard.html", include_in_schema=False)
def p_member(request: Request, db: Session = Depends(get_db)):
    _, acc = get_session_and_account(request, db)
    if not acc:
        return RedirectResponse("/login", status_code=302)
    return RedirectResponse("/admin", status_code=302) if acc.role == "OWNER_ADMIN" else _html("member.html")


@app.get("/admin", include_in_schema=False)
@app.get("/admin-dashboard", include_in_schema=False)
@app.get("/admin-dashboard.html", include_in_schema=False)
def p_admin(request: Request, db: Session = Depends(get_db)):
    _, acc = get_session_and_account(request, db)
    if not acc:
        return RedirectResponse("/login", status_code=302)
    return RedirectResponse("/member", status_code=302) if acc.role != "OWNER_ADMIN" else _html("admin.html")


# ---------- Public API ----------
@app.get("/api/health")
@app.get("/api/v1/health")
def api_health():
    return {
        "status": "ok",
        "app": APP_SLUG,
        "name": APP_NAME,
        "build_id": BUILD_ID,
        "video_version": VIDEO_VERSION,
        "timezone": TIMEZONE_NAME,
        "muscat_now": muscat_now().isoformat(),
        "whatsapp_enabled": WHATSAPP_ENABLED,
    }


@app.get("/api/v1/public/content")
def api_public_content(db: Session = Depends(get_db)):
    return {
        "settings": {s.key: s.value for s in db.scalars(select(SiteSetting)).all()},
        "gallery": [],
"sessions": [
            {"id": r.id, "label_ar": r.label_ar, "start_time": r.start_time, "end_time": r.end_time, "capacity": r.capacity}
            for r in db.scalars(select(SessionRule).where(SessionRule.is_active.is_(True)).order_by(SessionRule.sort_order)).all()
        ],
        "package_size": PACKAGE_CREDIT_SIZE,
        "timezone": TIMEZONE_NAME,
    }


# ---------- Auth API ----------
@app.post("/api/v1/auth/login")
def api_login(payload: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    ip = request.client.host if request.client else "unknown"
    check_ip_rate_limit(ip)
    try:
        phone = normalize_omani_phone(payload.phone)
        pin = validate_pin(payload.pin)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    acc = db.scalar(select(Account).where(Account.phone == phone))
    if not acc:
        record_ip_failure(ip)
        raise HTTPException(status_code=401, detail="بيانات الدخول غير صحيحة.")
    if is_account_locked(acc):
        raise HTTPException(status_code=429, detail="تم قفل الحساب مؤقتاً بسبب تكرار المحاولات الخاطئة.")
    if not verify_pin(pin, acc.pin_hash):
        register_failed_login(db, acc)
        record_ip_failure(ip)
        raise HTTPException(status_code=401, detail="بيانات الدخول غير صحيحة.")
    if acc.status != "active":
        raise HTTPException(status_code=403, detail="هذا الحساب موقوف حالياً. يرجى التواصل مع الإدارة.")

    reset_failed_login(db, acc)
    clear_ip_failures(ip)
    sess = create_session(db, acc, request, response)
    log_audit(db, acc, "login_success", "account", str(acc.id))
    db.commit()
    return {"account": _acc_json(acc), "redirect_to": "/admin" if acc.role == "OWNER_ADMIN" else "/member", "csrf_token": sess.csrf_token}


@app.post("/api/v1/auth/logout")
def api_logout(request: Request, response: Response, db: Session = Depends(get_db)):
    sess, acc = get_session_and_account(request, db)
    if sess:
        sess.revoked = True
        if acc:
            log_audit(db, acc, "logout", "account", str(acc.id))
        db.commit()
    clear_session_cookies(response)
    return {"ok": True}


@app.get("/api/v1/auth/me")
def api_me(request: Request, db: Session = Depends(get_db)):
    sess, acc = get_session_and_account(request, db)
    if not sess or not acc:
        raise HTTPException(status_code=401, detail="غير مسجّل الدخول.")
    return {"account": _acc_json(acc), "csrf_token": sess.csrf_token}


# ---------- Member API ----------
@app.get("/api/v1/member/dashboard")
def api_member_dashboard(member: Account = Depends(require_member), db: Session = Depends(get_db)):
    now = utc_now()
    rows = db.scalars(select(Booking).where(Booking.member_id == member.id).order_by(desc(Booking.session_date), desc(Booking.id))).all()
    txs = db.scalars(select(CreditTransaction).where(CreditTransaction.member_id == member.id).order_by(desc(CreditTransaction.id)).limit(30)).all()
    cfg = db.get(ScheduleConfig, 1)
    return {
        "member": _acc_json(member),
        "today_muscat": now.astimezone(MUSCAT_TZ).date().isoformat(),
        "weekly_limit": MAX_WEEKLY_BOOKINGS,
        "weekly_booked": len(weekly_allowance_dates(db, member.id, now.astimezone(MUSCAT_TZ).date())[2]),
        "weekly_remaining": max(0, MAX_WEEKLY_BOOKINGS - len(weekly_allowance_dates(db, member.id, now.astimezone(MUSCAT_TZ).date())[2])),
        "week_start": weekly_allowance_dates(db, member.id, now.astimezone(MUSCAT_TZ).date())[0].isoformat(),
        "week_end": weekly_allowance_dates(db, member.id, now.astimezone(MUSCAT_TZ).date())[1].isoformat(),
        "booking_horizon_days": cfg.booking_horizon_days if cfg else DEFAULT_BOOKING_HORIZON_DAYS,
        "upcoming_bookings": [serialize_booking(db, b, False, now) for b in rows if b.status == "active"],
        "booking_history": [serialize_booking(db, b, False, now) for b in rows if b.status != "active"],
        "credit_transactions": [
            {"id": t.id, "tx_type": t.tx_type, "amount": t.amount, "balance_after": t.balance_after, "note": t.note, "audit_ref": t.audit_ref, "created_at": t.created_at.isoformat()}
            for t in txs
        ],
    }


@app.get("/api/v1/member/availability/week")
def api_member_availability_week(start: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"), member: Account = Depends(require_member), db: Session = Depends(get_db)):
    return get_week_availability(db, parse_date_str(start), member=member)


@app.get("/api/v1/member/availability")
def api_member_availability(date_str: str = Query(..., alias="date", pattern=r"^\d{4}-\d{2}-\d{2}$"), member: Account = Depends(require_member), db: Session = Depends(get_db)):
    return get_day_availability(db, parse_date_str(date_str), member=member, include_participants=False)


@app.post("/api/v1/member/bookings", status_code=201)
def api_member_book(payload: BookingCreateRequest, member: Account = Depends(require_member), db: Session = Depends(get_db)):
    b = create_booking_atomic(db, member.id, payload.session_date, payload.session_rule_id)
    db.refresh(member)
    booking_data = serialize_booking(db, b)
    whatsapp_url = build_whatsapp_booking_url(db, member.full_name, booking_data)
    return {
        "message": "تم تأكيد حجزك بنجاح وخصم حصة واحدة من رصيدك.",
        "booking": booking_data,
        "credits_remaining": member.credits,
        "whatsapp_url": whatsapp_url,
    }


@app.post("/api/v1/member/bookings/{booking_id}/cancel")
def api_member_cancel(booking_id: int, payload: BookingCancelRequest, member: Account = Depends(require_member), db: Session = Depends(get_db)):
    b = cancel_booking_by_member(db, booking_id, member.id, payload.reason)
    db.refresh(member)
    return {"message": "تم إلغاء الحجز واسترداد حصة واحدة إلى رصيدك.", "booking": serialize_booking(db, b), "credits_remaining": member.credits}


# ---------- Admin API ----------
@app.get("/api/v1/admin/overview")
def api_admin_overview(admin: Account = Depends(require_admin), db: Session = Depends(get_db)):
    now = utc_now()
    today_s = now.astimezone(MUSCAT_TZ).date().isoformat()
    return {
        "admin": _acc_json(admin),
        "today_muscat": today_s,
        "stats": {
            "total_members": db.scalar(select(func.count(Account.id)).where(Account.role == "MEMBER")) or 0,
            "active_members": db.scalar(select(func.count(Account.id)).where(Account.role == "MEMBER", Account.status == "active")) or 0,
            "suspended_members": db.scalar(select(func.count(Account.id)).where(Account.role == "MEMBER", Account.status == "suspended")) or 0,
            "total_member_credits": db.scalar(select(func.coalesce(func.sum(Account.credits), 0)).where(Account.role == "MEMBER")) or 0,
            "today_active_bookings": db.scalar(select(func.count(Booking.id)).where(Booking.session_date == today_s, Booking.status == "active")) or 0,
            "upcoming_active_bookings": db.scalar(select(func.count(Booking.id)).where(Booking.session_date >= today_s, Booking.status == "active")) or 0,
        },
        "today_availability": get_day_availability(db, date.fromisoformat(today_s), now_utc=now, include_participants=True),
        "recent_activity": [
            {"id": a.id, "actor_label": a.actor_label, "action": a.action, "target_type": a.target_type, "target_id": a.target_id, "context": json.loads(a.context_json or "{}"), "created_at": a.created_at.isoformat()}
            for a in db.scalars(select(AuditLog).order_by(desc(AuditLog.id)).limit(15)).all()
        ],
    }


@app.get("/api/v1/admin/members")
def api_admin_members(search: str = Query(default=""), admin: Account = Depends(require_admin), db: Session = Depends(get_db)):
    rows = db.scalars(select(Account).where(Account.role == "MEMBER").order_by(desc(Account.id))).all()
    if search.strip():
        q = search.strip().lower()
        rows = [r for r in rows if q in r.full_name.lower() or q in r.phone]
    return {
        "members": [
            {
                "id": m.id, "full_name": m.full_name, "phone": m.phone, "status": m.status, "credits": m.credits, "notes": m.notes,
                "active_bookings": db.scalar(select(func.count(Booking.id)).where(Booking.member_id == m.id, Booking.status == "active")) or 0,
                "created_at": m.created_at.isoformat(),
            }
            for m in rows
        ]
    }


@app.post("/api/v1/admin/members", status_code=201)
def api_admin_create_member(payload: AdminMemberCreateRequest, admin: Account = Depends(require_admin), db: Session = Depends(get_db)):
    try:
        phone = normalize_omani_phone(payload.phone)
        pin = validate_pin(payload.pin)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if db.scalar(select(Account).where(Account.phone == phone)):
        raise HTTPException(status_code=409, detail="يوجد حساب مسجّل مسبقاً بهذا الرقم.")

    m = Account(full_name=payload.full_name.strip(), phone=phone, pin_hash=hash_pin(pin), role="MEMBER", status="active", credits=0, notes=payload.notes.strip())
    db.add(m)
    db.flush()
    log_audit(db, admin, "member_created", "member", str(m.id), {"phone": phone, "initial_package": payload.initial_package})
    db.commit()
    db.refresh(m)
    if payload.initial_package:
        add_package_credits(db, m.id, admin, "الباقة التأسيسية (8 حصص)")
        db.refresh(m)
    return {"message": "تم إنشاء حساب العضو بنجاح.", "member": _acc_json(m)}


@app.patch("/api/v1/admin/members/{member_id}")
def api_admin_update_member(member_id: int, payload: AdminMemberUpdateRequest, admin: Account = Depends(require_admin), db: Session = Depends(get_db)):
    m = db.get(Account, member_id)
    if not m or m.role != "MEMBER":
        raise HTTPException(status_code=404, detail="حساب العضو غير موجود.")
    changes = {}
    if payload.full_name is not None:
        m.full_name = payload.full_name.strip()
        changes["full_name"] = m.full_name
    if payload.phone is not None:
        try:
            np = normalize_omani_phone(payload.phone)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if np != m.phone and db.scalar(select(Account).where(Account.phone == np)):
            raise HTTPException(status_code=409, detail="رقم الهاتف مستخدم لحساب آخر.")
        m.phone = np
        changes["phone"] = np
    if payload.status is not None and payload.status != m.status:
        m.status = payload.status
        changes["status"] = payload.status
        if payload.status == "suspended":
            revoke_account_sessions(db, m.id)
    if payload.notes is not None:
        m.notes = payload.notes.strip()
    log_audit(db, admin, "member_updated", "member", str(m.id), changes)
    db.commit()
    db.refresh(m)
    return {"message": "تم تحديث بيانات العضو.", "member": _acc_json(m)}


@app.post("/api/v1/admin/members/{member_id}/reset-pin")
def api_admin_reset_pin(member_id: int, payload: AdminPinResetRequest, admin: Account = Depends(require_admin), db: Session = Depends(get_db)):
    m = db.get(Account, member_id)
    if not m or m.role != "MEMBER":
        raise HTTPException(status_code=404, detail="حساب العضو غير موجود.")
    try:
        np = validate_pin(payload.new_pin)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    m.pin_hash = hash_pin(np)
    m.failed_attempts = 0
    m.locked_until = None
    revoke_account_sessions(db, m.id)
    log_audit(db, admin, "member_pin_reset", "member", str(m.id), {})
    db.commit()
    return {"message": "تم إعادة تعيين رمز الدخول وإنهاء جلسات العضو النشطة."}


@app.post("/api/v1/admin/members/{member_id}/packages")
def api_admin_add_pkg(member_id: int, payload: AdminPackageAddRequest, admin: Account = Depends(require_admin), db: Session = Depends(get_db)):
    m, tx = add_package_credits(db, member_id, admin, payload.note)
    return {"message": f"تم إضافة باقة +{PACKAGE_CREDIT_SIZE} حصص. الرصيد الجديد: {m.credits}.", "credits": m.credits, "audit_ref": tx.audit_ref}


@app.get("/api/v1/admin/bookings")
def api_admin_bookings(date_str: str = Query(default=""), session_rule_id: int | None = Query(default=None), member_id: int | None = Query(default=None), status_filter: str = Query(default=""), admin: Account = Depends(require_admin), db: Session = Depends(get_db)):
    st = select(Booking).order_by(desc(Booking.session_date), Booking.session_rule_id, desc(Booking.id))
    if date_str: st = st.where(Booking.session_date == date_str)
    if session_rule_id: st = st.where(Booking.session_rule_id == session_rule_id)
    if member_id: st = st.where(Booking.member_id == member_id)
    if status_filter: st = st.where(Booking.status == status_filter)
    return {"bookings": [serialize_booking(db, b, True) for b in db.scalars(st.limit(300)).all()]}


@app.post("/api/v1/admin/bookings/{booking_id}/cancel")
def api_admin_cancel(booking_id: int, payload: AdminBookingCancelRequest, admin: Account = Depends(require_admin), db: Session = Depends(get_db)):
    b = cancel_booking_by_admin(db, booking_id, admin, payload.reason, payload.refund_credit)
    return {"message": "تم إلغاء الحجز إدارياً.", "booking": serialize_booking(db, b, True)}


@app.post("/api/v1/admin/bookings/{booking_id}/status")
def api_admin_booking_status(booking_id: int, payload: AdminBookingStatusRequest, admin: Account = Depends(require_admin), db: Session = Depends(get_db)):
    b = db.get(Booking, booking_id)
    if not b or b.status != "active":
        raise HTTPException(status_code=409, detail="يمكن تحديث حالة الحجوزات النشطة فقط.")
    b.status = payload.status
    if payload.reason:
        b.cancellation_reason = payload.reason.strip()[:250]
    log_audit(db, admin, f"booking_marked_{payload.status}", "booking", str(b.id), {"reason": payload.reason})
    db.commit()
    return {"message": "تم تحديث حالة الحجز.", "booking": serialize_booking(db, b, True)}


@app.get("/api/v1/admin/schedule")
def api_admin_schedule(date_str: str = Query(default=""), admin: Account = Depends(require_admin), db: Session = Depends(get_db)):
    cfg = db.get(ScheduleConfig, 1)
    rules = db.scalars(select(SessionRule).order_by(SessionRule.sort_order)).all()
    d = parse_date_str(date_str) if date_str else muscat_now().date()
    return {
        "working_weekdays": sorted(get_working_weekdays(cfg)) if cfg else [5, 6, 0, 1, 2, 3],
        "booking_horizon_days": cfg.booking_horizon_days if cfg else DEFAULT_BOOKING_HORIZON_DAYS,
        "session_rules": [{"id": r.id, "code": r.code, "label_ar": r.label_ar, "start_time": r.start_time, "end_time": r.end_time, "capacity": r.capacity, "is_active": r.is_active} for r in rules],
        "closed_dates": [{"id": c.id, "date_str": c.date_str, "reason": c.reason} for c in db.scalars(select(ClosedDate).order_by(ClosedDate.date_str)).all()],
        "closed_sessions": [{"id": s.id, "date_str": s.date_str, "session_rule_id": s.session_rule_id, "reason": s.reason} for s in db.scalars(select(ClosedSession).order_by(ClosedSession.date_str)).all()],
        "day_view": get_day_availability(db, d, include_participants=True),
    }


@app.put("/api/v1/admin/schedule/config")
def api_admin_schedule_cfg(payload: AdminScheduleConfigRequest, admin: Account = Depends(require_admin), db: Session = Depends(get_db)):
    days = sorted({d for d in payload.working_weekdays if 0 <= d <= 6})
    if not days:
        raise HTTPException(status_code=400, detail="يجب اختيار يوم عمل واحد على الأقل.")
    cfg = db.get(ScheduleConfig, 1)
    cfg.working_weekdays = ",".join(str(d) for d in days)
    cfg.booking_horizon_days = payload.booking_horizon_days
    log_audit(db, admin, "schedule_config_updated", "schedule_config", "1", {"days": days, "horizon": payload.booking_horizon_days})
    db.commit()
    return {"message": "تم حفظ إعدادات الجدولة."}


@app.post("/api/v1/admin/schedule/close-date")
def api_admin_close_date(payload: AdminCloseDateRequest, admin: Account = Depends(require_admin), db: Session = Depends(get_db)):
    parse_date_str(payload.date_str)
    if ov := db.scalar(select(OpenDateOverride).where(OpenDateOverride.date_str == payload.date_str)):
        db.delete(ov)
    if ex := db.scalar(select(ClosedDate).where(ClosedDate.date_str == payload.date_str)):
        ex.reason = payload.reason.strip()
    else:
        db.add(ClosedDate(date_str=payload.date_str, reason=payload.reason.strip(), created_by_id=admin.id))
    log_audit(db, admin, "date_closed", "date", payload.date_str, {"reason": payload.reason})
    db.commit()
    return {"message": f"تم إغلاق يوم {payload.date_str}."}


@app.delete("/api/v1/admin/schedule/close-date/{date_str}")
def api_admin_reopen_date(date_str: str, admin: Account = Depends(require_admin), db: Session = Depends(get_db)):
    t = parse_date_str(date_str)
    if ex := db.scalar(select(ClosedDate).where(ClosedDate.date_str == date_str)):
        db.delete(ex)
    cfg = db.get(ScheduleConfig, 1)
    if cfg and t.weekday() not in get_working_weekdays(cfg) and not db.scalar(select(OpenDateOverride).where(OpenDateOverride.date_str == date_str)):
        db.add(OpenDateOverride(date_str=date_str, reason="فتح استثنائي", created_by_id=admin.id))
    log_audit(db, admin, "date_reopened", "date", date_str, {})
    db.commit()
    return {"message": f"تم فتح يوم {date_str}."}


@app.post("/api/v1/admin/schedule/close-session")
def api_admin_close_session(payload: AdminCloseSessionRequest, admin: Account = Depends(require_admin), db: Session = Depends(get_db)):
    parse_date_str(payload.date_str)
    if not db.get(SessionRule, payload.session_rule_id):
        raise HTTPException(status_code=404, detail="الحصة غير موجودة.")
    ex = db.scalar(select(ClosedSession).where(ClosedSession.date_str == payload.date_str, ClosedSession.session_rule_id == payload.session_rule_id))
    if ex: ex.reason = payload.reason.strip()
    else: db.add(ClosedSession(date_str=payload.date_str, session_rule_id=payload.session_rule_id, reason=payload.reason.strip(), created_by_id=admin.id))
    log_audit(db, admin, "session_closed", "session", f"{payload.date_str}:{payload.session_rule_id}", {"reason": payload.reason})
    db.commit()
    return {"message": "تم إغلاق الحصة."}


@app.delete("/api/v1/admin/schedule/close-session/{date_str}/{session_rule_id}")
def api_admin_reopen_session(date_str: str, session_rule_id: int, admin: Account = Depends(require_admin), db: Session = Depends(get_db)):
    if ex := db.scalar(select(ClosedSession).where(ClosedSession.date_str == date_str, ClosedSession.session_rule_id == session_rule_id)):
        db.delete(ex)
    log_audit(db, admin, "session_reopened", "session", f"{date_str}:{session_rule_id}", {})
    db.commit()
    return {"message": "تم إعادة فتح الحصة."}


@app.get("/api/v1/admin/ledger")
def api_admin_ledger(admin: Account = Depends(require_admin), db: Session = Depends(get_db)):
    rows = db.scalars(select(CreditTransaction).order_by(desc(CreditTransaction.id)).limit(250)).all()
    out = []
    for t in rows:
        m = db.get(Account, t.member_id)
        ac = db.get(Account, t.actor_id) if t.actor_id else None
        out.append({
            "id": t.id, "member_id": t.member_id, "member_name": m.full_name if m else "", "member_phone": m.phone if m else "",
            "tx_type": t.tx_type, "amount": t.amount, "balance_after": t.balance_after, "actor_name": ac.full_name if ac else "system",
            "note": t.note, "audit_ref": t.audit_ref, "created_at": t.created_at.isoformat(),
        })
    return {"transactions": out}


@app.get("/api/v1/admin/audit")
def api_admin_audit(admin: Account = Depends(require_admin), db: Session = Depends(get_db)):
    return {
        "logs": [
            {"id": a.id, "actor_label": a.actor_label, "action": a.action, "target_type": a.target_type, "target_id": a.target_id, "context": json.loads(a.context_json or "{}"), "created_at": a.created_at.isoformat()}
            for a in db.scalars(select(AuditLog).order_by(desc(AuditLog.id)).limit(250)).all()
        ]
    }


@app.get("/api/v1/admin/settings")
def api_admin_get_settings(admin: Account = Depends(require_admin), db: Session = Depends(get_db)):
    return {
        "settings": [{"key": s.key, "value": s.value, "label_ar": s.label_ar, "group_name": s.group_name} for s in db.scalars(select(SiteSetting).where(~SiteSetting.key.startswith("wa_")).order_by(SiteSetting.group_name, SiteSetting.key)).all()],
        "gallery": [],
    }


@app.put("/api/v1/admin/settings")
def api_admin_update_settings(payload: AdminSiteSettingsUpdateRequest, admin: Account = Depends(require_admin), db: Session = Depends(get_db)):
    updated = []
    for k, v in payload.settings.items():
        if row := db.get(SiteSetting, k):
            row.value = str(v)[:2000]
            updated.append(k)
    log_audit(db, admin, "site_settings_updated", "site_settings", "batch", {"keys": updated})
    db.commit()
    return {"message": "تم حفظ إعدادات محتوى الموقع.", "updated": updated}



@app.get("/api/v1/admin/notifications")
def api_admin_notifications(admin: Account = Depends(require_admin), db: Session = Depends(get_db)):
    return {
        "whatsapp_enabled": WHATSAPP_ENABLED,
        "events": [
            {"id": n.id, "event_type": n.event_type, "recipient_phone": n.recipient_phone, "template_name": n.template_name, "status": n.status, "created_at": n.created_at.isoformat()}
            for n in db.scalars(select(NotificationEvent).order_by(desc(NotificationEvent.id)).limit(100)).all()
        ],
    }



class _WhatsAppSettingsPayload(dict):
    pass


@app.get("/api/v1/admin/whatsapp/settings")
def api_admin_get_whatsapp_settings(admin: Account = Depends(require_admin), db: Session = Depends(get_db)):
    cfg = get_whatsapp_settings(db)
    rows = db.scalars(select(NotificationEvent).order_by(desc(NotificationEvent.id)).limit(100)).all()
    events = []
    for e in rows:
        try:
            pj = json.loads(e.payload_json or "{}")
        except Exception:
            pj = {}
        events.append({
            "id": e.id,
            "event_type": e.event_type,
            "booking_ref": pj.get("booking_ref", ""),
            "recipient_masked": mask_phone(e.recipient_phone),
            "template_name": e.template_name,
            "status": e.status,
            "failure_reason": pj.get("failure_reason", "") or pj.get("note", ""),
            "created_at": e.created_at.isoformat() if e.created_at else "",
        })
    return {"settings": cfg, "events": events}


@app.put("/api/v1/admin/whatsapp/settings")
async def api_admin_update_whatsapp_settings(request: Request, admin: Account = Depends(require_admin), db: Session = Depends(get_db)):
    body = await request.json()
    raw_phone = str(body.get("recipient_phone", "") or "").strip()
    if raw_phone:
        digits = "".join(ch for ch in raw_phone if ch.isdigit())
        if len(digits) < 8 or len(digits) > 15:
            raise HTTPException(status_code=400, detail="صيغة رقم واتساب غير صحيحة. يرجى إدخال رقم دولي أو محلي صالح (8 إلى 15 رقماً).")
        norm_phone = digits
    else:
        norm_phone = ""

    _set_setting(db, WA_SETTING_KEYS["recipient_phone"], norm_phone, "رقم واتساب الكوتش لاستقبال الإشعارات")
    _set_setting(db, WA_SETTING_KEYS["enabled"], "true" if body.get("notifications_enabled") else "false", "تفعيل إشعارات واتساب")
    _set_setting(db, WA_SETTING_KEYS["notify_new_booking"], "true" if body.get("notify_new_booking", True) else "false", "إشعار حجز جديد")
    _set_setting(db, WA_SETTING_KEYS["notify_member_cancel"], "true" if body.get("notify_member_cancel", True) else "false", "إشعار إلغاء عضو")
    _set_setting(db, WA_SETTING_KEYS["notify_admin_cancel"], "true" if body.get("notify_admin_cancel", True) else "false", "إشعار إلغاء إدارة")
    # Editing recipient resets verified connection flag until re-verified genuinely
    _set_setting(db, WA_SETTING_KEYS["last_verified_connected"], "false", "حالة تحقق اتصال واتساب")
    log_audit(db, admin, "whatsapp_settings_updated", "whatsapp", "config", {
        "recipient_set": bool(norm_phone),
        "notifications_enabled": bool(body.get("notifications_enabled")),
    })
    db.commit()
    return {"message": "تم حفظ إعدادات إشعارات واتساب بنجاح.", "settings": get_whatsapp_settings(db)}


@app.post("/api/v1/admin/whatsapp/test")
def api_admin_test_whatsapp(admin: Account = Depends(require_admin), db: Session = Depends(get_db)):
    cfg = get_whatsapp_settings(db)
    if not cfg["can_test_connection"]:
        raise HTTPException(
            status_code=400,
            detail="لا يمكن اختبار الاتصال لأن ربط Meta WhatsApp Business Cloud API غير مكتمل على الخادم أو لم يُحدّد رقم استقبال.",
        )
    # Record a real pending test event (never simulate fake 'delivered' / 'connected' status!)
    return {"message": "إعدادات الخادم مكتملة وجاهزة للتحقق عبر Meta Cloud API.", "settings": cfg}


@app.post("/api/v1/admin/whatsapp/events/{event_id}/retry")
def api_admin_retry_whatsapp_event(event_id: int, admin: Account = Depends(require_admin), db: Session = Depends(get_db)):
    ev = db.get(NotificationEvent, event_id)
    if not ev:
        raise HTTPException(status_code=404, detail="سجل الإشعار غير موجود.")
    cfg = get_whatsapp_settings(db)
    if not cfg["meta_api_configured"]:
        raise HTTPException(status_code=400, detail="لا يمكن إعادة الإرسال لأن ربط واتساب الرسمي غير مفعّل بعد على الخادم.")
    ev.status = "pending"
    log_audit(db, admin, "whatsapp_event_retried", "notification", str(event_id), {})
    db.commit()
    return {"message": "تمت إعادة جدولة الإشعار للإرسال.", "status": ev.status}



@app.get("/api/v1/admin/backup/export")
def api_admin_backup_export(admin: Account = Depends(require_admin), db: Session = Depends(get_db)):
    """Export a safe JSON backup (pin_hash only; never plaintext PINs or server secrets)."""
    def _iso(v):
        return v.isoformat() if hasattr(v, "isoformat") else v

    backup = {
        "schema_version": 1,
        "app": APP_SLUG,
        "build_id": BUILD_ID,
        "exported_at_utc": utc_now().isoformat(),
        "timezone": TIMEZONE_NAME,
        "tables": {
            "accounts": [
                {
                    "id": a.id, "full_name": a.full_name, "phone": a.phone, "username": a.username,
                    "pin_hash": a.pin_hash, "role": a.role, "status": a.status, "credits": a.credits,
                    "notes": a.notes, "created_at": _iso(a.created_at), "updated_at": _iso(a.updated_at),
                }
                for a in db.scalars(select(Account).order_by(Account.id)).all()
            ],
            "session_rules": [
                {
                    "id": r.id, "code": r.code, "label_ar": r.label_ar, "start_time": r.start_time,
                    "end_time": r.end_time,
                    "capacity": r.capacity, "is_active": r.is_active, "sort_order": r.sort_order,
                }
                for r in db.scalars(select(SessionRule).order_by(SessionRule.id)).all()
            ],
            "schedule_config": [
                {
                    "id": c.id, "working_weekdays": c.working_weekdays,
                    "booking_horizon_days": c.booking_horizon_days, "timezone": TIMEZONE_NAME,
                }
                for c in db.scalars(select(ScheduleConfig)).all()
            ],
            "bookings": [
                {
                    "id": b.id, "member_id": b.member_id, "session_rule_id": b.session_rule_id,
                    "session_date": b.session_date, "start_at_utc": _iso(b.start_at_utc),
                    "end_at_utc": _iso(b.end_at_utc), "status": b.status,
                    "credit_refunded": b.credit_refunded, "cancellation_reason": b.cancellation_reason,
                    "cancelled_by_id": b.cancelled_by_id, "cancelled_at": _iso(b.cancelled_at),
                    "created_at": _iso(b.created_at),
                }
                for b in db.scalars(select(Booking).order_by(Booking.id)).all()
            ],
            "credit_transactions": [
                {
                    "id": t.id, "member_id": t.member_id, "tx_type": t.tx_type, "amount": t.amount,
                    "balance_after": t.balance_after, "booking_id": t.booking_id, "actor_id": t.actor_id,
                    "note": t.note, "audit_ref": t.audit_ref, "created_at": _iso(t.created_at),
                }
                for t in db.scalars(select(CreditTransaction).order_by(CreditTransaction.id)).all()
            ],
            "closed_dates": [{"id": d.id, "date_str": d.date_str, "reason": d.reason} for d in db.scalars(select(ClosedDate).order_by(ClosedDate.id)).all()],
            "open_date_overrides": [{"id": d.id, "date_str": d.date_str, "reason": d.reason} for d in db.scalars(select(OpenDateOverride).order_by(OpenDateOverride.id)).all()],
            "closed_sessions": [{"id": c.id, "date_str": c.date_str, "session_rule_id": c.session_rule_id, "reason": c.reason} for c in db.scalars(select(ClosedSession).order_by(ClosedSession.id)).all()],
            "site_settings": [{"key": s.key, "value": s.value, "label_ar": s.label_ar, "group_name": s.group_name} for s in db.scalars(select(SiteSetting).order_by(SiteSetting.key)).all()],
            "audit_logs": [
                {
                    "id": l.id, "actor_id": l.actor_id, "actor_label": l.actor_label, "action": l.action,
                    "target_type": l.target_type, "target_id": l.target_id, "context_json": l.context_json,
                    "created_at": _iso(l.created_at),
                }
                for l in db.scalars(select(AuditLog).order_by(AuditLog.id)).all()
            ],
            "notification_events": [
                {
                    "id": e.id, "event_type": e.event_type, "recipient_phone": mask_phone(e.recipient_phone),
                    "template_name": e.template_name, "payload_json": e.payload_json,
                    "status": e.status, "created_at": _iso(e.created_at),
                }
                for e in db.scalars(select(NotificationEvent).order_by(NotificationEvent.id)).all()
            ],
        },
    }
    log_audit(db, admin, "database_backup_exported", "database", "snapshot", {
        "accounts": len(backup["tables"]["accounts"]),
        "bookings": len(backup["tables"]["bookings"]),
    })
    db.commit()
    fname = f"al_muriyat_backup_{muscat_now().date().isoformat()}.json"
    return JSONResponse(
        content=backup,
        headers={"Content-Disposition": f'attachment; filename="{fname}"', "Cache-Control": "no-store"},
    )
