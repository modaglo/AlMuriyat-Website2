from __future__ import annotations

import json
import secrets
from datetime import date, datetime, time, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.config import (
    CANCELLATION_CUTOFF_MINUTES,
    DEFAULT_BOOKING_HORIZON_DAYS,
    MUSCAT_TZ,
    PACKAGE_CREDIT_SIZE,
    WHATSAPP_ACCESS_TOKEN,
    WHATSAPP_BUSINESS_ACCOUNT_ID,
    WHATSAPP_ENABLED,
    WHATSAPP_OWNER_RECIPIENT,
    WHATSAPP_PHONE_NUMBER_ID,
)
from backend.database import immediate_tx
from backend.models import (
    Account,
    AuditLog,
    Booking,
    ClosedDate,
    ClosedSession,
    CreditTransaction,
    NotificationEvent,
    OpenDateOverride,
    ScheduleConfig,
    SessionRule,
    SiteSetting,
    utc_now,
)

ARABIC_WEEKDAYS = {
    0: "الاثنين",
    1: "الثلاثاء",
    2: "الأربعاء",
    3: "الخميس",
    4: "الجمعة",
    5: "السبت",
    6: "الأحد",
}


def muscat_now() -> datetime:
    return datetime.now(MUSCAT_TZ)


def parse_date_str(date_str: str) -> date:
    try:
        return datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="صيغة التاريخ غير صحيحة. استخدم YYYY-MM-DD.") from exc


def session_datetimes_utc(session_date: date, rule: SessionRule) -> tuple[datetime, datetime]:
    sh, sm = map(int, rule.start_time.split(":"))
    eh, em = map(int, rule.end_time.split(":"))
    start_local = datetime.combine(session_date, time(sh, sm), tzinfo=MUSCAT_TZ)
    end_local = datetime.combine(session_date, time(eh, em), tzinfo=MUSCAT_TZ)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


def get_working_weekdays(cfg: ScheduleConfig) -> set[int]:
    return {int(x) for x in (cfg.working_weekdays or "5,6,0,1,2,3").split(",") if x.strip().isdigit()}


MAX_WEEKLY_BOOKINGS = 2
WEEKLY_LIMIT_MESSAGE = "لقد وصلت إلى الحد الأقصى للحجوزات المسموح بها لهذا الأسبوع. يمكنك حجز حصتين فقط خلال الأسبوع."


def business_week_bounds(target: date) -> tuple[date, date]:
    """Return (saturday, friday) for the stable business week in Asia/Muscat."""
    offset = (target.weekday() + 2) % 7
    saturday = target - timedelta(days=offset)
    friday = saturday + timedelta(days=6)
    return saturday, friday


def weekly_allowance_dates(db: Session, member_id: int, target: date) -> tuple[date, date, set[str]]:
    """Return (week_start, week_end, set_of_distinct_dates_consuming_weekly_allowance)."""
    week_start, week_end = business_week_bounds(target)
    rows = db.scalars(
        select(Booking).where(
            Booking.member_id == member_id,
            Booking.session_date >= week_start.isoformat(),
            Booking.session_date <= week_end.isoformat(),
        )
    ).all()
    used_dates = {
        b.session_date
        for b in rows
        if b.status in ("active", "completed", "no_show")
        or (b.status == "cancelled_admin" and not b.credit_refunded)
    }
    return week_start, week_end, used_dates


def get_week_availability(db: Session, anchor_date: date, member: Account | None = None, now_utc: datetime | None = None) -> dict:
    """Return 7-day Sat-Fri business week summary for advance booking calendar."""
    now_utc = now_utc or utc_now()
    week_start, week_end = business_week_bounds(anchor_date)
    days = []
    for i in range(7):
        d = week_start + timedelta(days=i)
        av = get_day_availability(db, d, member=member, now_utc=now_utc, include_participants=False)
        avail_count = sum(1 for s in av["sessions"] if s["state"] == "available")
        bookable_count = sum(1 for s in av["sessions"] if s["can_book"])
        days.append({
            "date": av["date"],
            "weekday_ar": av["weekday_ar"],
            "is_open": av["is_open"],
            "within_horizon": av["within_horizon"],
            "close_reason": av["close_reason"],
            "has_active_booking": av["has_active_booking"],
            "available_sessions": avail_count,
            "bookable_sessions": bookable_count,
            "total_sessions": len(av["sessions"]),
            "is_past_day": d < now_utc.astimezone(MUSCAT_TZ).date(),
        })
    weekly_info = {}
    if member and member.role == "MEMBER":
        _, _, used = weekly_allowance_dates(db, member.id, anchor_date)
        weekly_info = {
            "weekly_limit": MAX_WEEKLY_BOOKINGS,
            "weekly_booked": len(used),
            "weekly_remaining": max(0, MAX_WEEKLY_BOOKINGS - len(used)),
            "weekly_limit_reached": len(used) >= MAX_WEEKLY_BOOKINGS,
        }
    return {
        "week_start": week_start.isoformat(),
        "week_end": week_end.isoformat(),
        **weekly_info,
        "days": days,
    }


def _ref(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(6).upper()}"


def log_audit(db: Session, actor: Account | None, action: str, target_type: str = "", target_id: str = "", context: dict | None = None) -> None:
    db.add(AuditLog(
        actor_id=actor.id if actor else None,
        actor_label=actor.full_name if actor else "system",
        action=action,
        target_type=target_type,
        target_id=str(target_id),
        context_json=json.dumps(context or {}, ensure_ascii=False),
    ))


def queue_notification(db: Session, event_type: str, recipient_phone: str, template_name: str, payload: dict) -> None:
    db.add(NotificationEvent(
        event_type=event_type,
        recipient_phone=recipient_phone,
        template_name=template_name,
        payload_json=json.dumps(payload, ensure_ascii=False),
        status="queued_api_enabled" if WHATSAPP_ENABLED else "pending_disabled",
    ))


def _utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def get_day_availability(db: Session, target_date: date, member: Account | None = None, now_utc: datetime | None = None, include_participants: bool = False) -> dict:
    now_utc = now_utc or utc_now()
    cfg = db.get(ScheduleConfig, 1)
    horizon = cfg.booking_horizon_days if cfg else DEFAULT_BOOKING_HORIZON_DAYS
    working = get_working_weekdays(cfg) if cfg else {5, 6, 0, 1, 2, 3}
    today_m = now_utc.astimezone(MUSCAT_TZ).date()
    ds = target_date.isoformat()
    within = today_m <= target_date <= today_m + timedelta(days=horizon)

    closed_d = db.scalar(select(ClosedDate).where(ClosedDate.date_str == ds))
    open_ov = db.scalar(select(OpenDateOverride).where(OpenDateOverride.date_str == ds))

    if open_ov:
        day_open, close_reason = True, ""
    elif closed_d:
        day_open, close_reason = False, closed_d.reason or "إغلاق إداري"
    elif target_date.weekday() not in working:
        day_open = False
        close_reason = "يوم راحة أسبوعي" if target_date.weekday() == 4 else "خارج أيام العمل"
    else:
        day_open, close_reason = True, ""

    rules = db.scalars(select(SessionRule).where(SessionRule.is_active.is_(True)).order_by(SessionRule.sort_order)).all()
    closed_s = {c.session_rule_id: c.reason for c in db.scalars(select(ClosedSession).where(ClosedSession.date_str == ds)).all()}

    mem_booking = None
    week_start, week_end = business_week_bounds(target_date)
    weekly_booked = 0
    weekly_limit_reached = False
    if member:
        mem_booking = db.scalar(select(Booking).where(Booking.member_id == member.id, Booking.session_date == ds, Booking.status == "active"))
        if member.role == "MEMBER":
            _, _, used_dates = weekly_allowance_dates(db, member.id, target_date)
            weekly_booked = len(used_dates)
            weekly_limit_reached = weekly_booked >= MAX_WEEKLY_BOOKINGS

    sessions_out = []
    for r in rules:
        s_utc, _ = session_datetimes_utc(target_date, r)
        active = db.scalars(select(Booking).where(Booking.session_date == ds, Booking.session_rule_id == r.id, Booking.status == "active").order_by(Booking.created_at)).all()
        occ = len(active)
        rem = max(0, r.capacity - occ)
        is_closed = r.id in closed_s
        is_past = now_utc >= s_utc
        is_full = rem == 0

        if not within:
            state, label = "out_of_horizon", "خارج نطاق الحجز"
        elif not day_open:
            state, label = "day_closed", close_reason
        elif is_closed:
            state, label = "session_closed", closed_s[r.id] or "الحصة مغلقة"
        elif is_past:
            state, label = "past", "انتهى وقت الحصة"
        elif mem_booking and mem_booking.session_rule_id == r.id:
            state, label = "booked_by_me", "حجزك المؤكد"
        elif is_full:
            state, label = "full", "مكتملة"
        else:
            state, label = "available", "متاحة"

        can_book = (
            within and day_open and not is_closed and not is_past and not is_full
            and member is not None and member.role == "MEMBER" and member.status == "active"
            and mem_booking is None and not weekly_limit_reached and member.credits > 0
        )
        entry = {
            "session_rule_id": r.id,
            "code": r.code,
            "label_ar": r.label_ar,
            "start_time": r.start_time,
            "end_time": r.end_time,
            "capacity": r.capacity,
            "occupied": occ,
            "remaining": rem,
            "is_full": is_full,
            "is_closed": is_closed,
            "state": state,
            "state_label": label,
            "can_book": can_book,
        }
        if include_participants:
            entry["participants"] = [
                {"booking_id": b.id, "member_id": a.id, "full_name": a.full_name, "phone": a.phone}
                for b in active
                if (a := db.get(Account, b.member_id)) is not None
            ]
        sessions_out.append(entry)

    return {
        "date": ds,
        "weekday_ar": ARABIC_WEEKDAYS[target_date.weekday()],
        "is_open": day_open and within,
        "close_reason": close_reason if not day_open else "",
        "within_horizon": within,
        "has_active_booking": mem_booking is not None,
        "week_start": week_start.isoformat(),
        "week_end": week_end.isoformat(),
        "weekly_limit": MAX_WEEKLY_BOOKINGS,
        "weekly_booked": weekly_booked,
        "weekly_remaining": max(0, MAX_WEEKLY_BOOKINGS - weekly_booked),
        "weekly_limit_reached": weekly_limit_reached,
        "sessions": sessions_out,
    }


def add_package_credits(db: Session, member_id: int, actor: Account, note: str = "إضافة باقة 8 حصص") -> tuple[Account, CreditTransaction]:
    with immediate_tx(db):
        member = db.get(Account, member_id)
        if not member or member.role != "MEMBER":
            raise HTTPException(status_code=404, detail="حساب العضو غير موجود.")
        member.credits = (member.credits or 0) + PACKAGE_CREDIT_SIZE
        tx = CreditTransaction(
            member_id=member.id,
            tx_type="package_add",
            amount=PACKAGE_CREDIT_SIZE,
            balance_after=member.credits,
            booking_id=None,
            actor_id=actor.id,
            note=(note or "إضافة باقة 8 حصص").strip(),
            audit_ref=_ref("PKG"),
        )
        db.add(tx)
        log_audit(db, actor, "package_added", "member", str(member.id), {"added": PACKAGE_CREDIT_SIZE, "balance_after": member.credits})
        db.flush()
        return member, tx


def create_booking_atomic(db: Session, member_id: int, session_date_str: str, session_rule_id: int, now_utc: datetime | None = None) -> Booking:
    now_utc = now_utc or utc_now()
    target = parse_date_str(session_date_str)
    with immediate_tx(db):
        member = db.get(Account, member_id)
        if not member or member.role != "MEMBER":
            raise HTTPException(status_code=403, detail="الحجز متاح لحسابات الأعضاء فقط.")
        if member.status != "active":
            raise HTTPException(status_code=403, detail="حسابك موقوف حالياً.")

        cfg = db.get(ScheduleConfig, 1)
        horizon = cfg.booking_horizon_days if cfg else DEFAULT_BOOKING_HORIZON_DAYS
        working = get_working_weekdays(cfg) if cfg else {5, 6, 0, 1, 2, 3}
        today_m = now_utc.astimezone(MUSCAT_TZ).date()

        if target < today_m:
            raise HTTPException(status_code=400, detail="لا يمكن الحجز في تاريخ سابق.")
        if target > today_m + timedelta(days=horizon):
            raise HTTPException(status_code=400, detail=f"التاريخ خارج نطاق الحجز المتاح ({horizon} يوماً).")

        if not db.scalar(select(OpenDateOverride).where(OpenDateOverride.date_str == session_date_str)):
            cd = db.scalar(select(ClosedDate).where(ClosedDate.date_str == session_date_str))
            if cd:
                raise HTTPException(status_code=400, detail=f"هذا اليوم مغلق: {cd.reason}.")
            if target.weekday() not in working:
                raise HTTPException(status_code=400, detail="هذا اليوم يوم راحة ولا تتوفر فيه حصص.")

        rule = db.get(SessionRule, session_rule_id)
        if not rule or not rule.is_active:
            raise HTTPException(status_code=404, detail="الحصة غير موجودة.")

        cs = db.scalar(select(ClosedSession).where(ClosedSession.date_str == session_date_str, ClosedSession.session_rule_id == rule.id))
        if cs:
            raise HTTPException(status_code=400, detail=f"هذه الحصة مغلقة: {cs.reason}.")

        start_utc, end_utc = session_datetimes_utc(target, rule)
        if now_utc >= start_utc:
            raise HTTPException(status_code=400, detail="انتهى وقت الحجز لهذه الحصة.")

        if db.scalar(select(Booking).where(Booking.member_id == member.id, Booking.session_date == session_date_str, Booking.status == "active")):
            raise HTTPException(status_code=409, detail="لديك حجز نشط بالفعل في هذا اليوم (حصة واحدة كحد أقصى يومياً).")

        _, _, used_week_dates = weekly_allowance_dates(db, member.id, target)
        if len(used_week_dates) >= MAX_WEEKLY_BOOKINGS:
            raise HTTPException(status_code=409, detail=WEEKLY_LIMIT_MESSAGE)

        occ = db.scalar(select(func.count(Booking.id)).where(Booking.session_date == session_date_str, Booking.session_rule_id == rule.id, Booking.status == "active")) or 0
        if occ >= rule.capacity:
            raise HTTPException(status_code=409, detail="عذراً، اكتملت مقاعد هذه الحصة (3/3).")

        if (member.credits or 0) < 1:
            raise HTTPException(status_code=400, detail="رصيدك الحالي 0 حصص. يرجى التواصل مع الإدارة لإضافة باقة.")

        booking = Booking(
            member_id=member.id,
            session_rule_id=rule.id,
            session_date=session_date_str,
            start_at_utc=start_utc,
            end_at_utc=end_utc,
            status="active",
            credit_refunded=False,
        )
        db.add(booking)
        try:
            db.flush()
        except IntegrityError as exc:
            raise HTTPException(status_code=409, detail="لديك حجز نشط بالفعل في هذا اليوم.") from exc

        member.credits -= 1
        db.add(CreditTransaction(
            member_id=member.id,
            tx_type="booking_deduct",
            amount=-1,
            balance_after=member.credits,
            booking_id=booking.id,
            actor_id=member.id,
            note=f"حجز {rule.label_ar} بتاريخ {session_date_str}",
            audit_ref=_ref("BK"),
        ))
        log_audit(db, member, "booking_created", "booking", str(booking.id), {"date": session_date_str, "session": rule.code, "credits_after": member.credits})
        _booked_cnt = occ + 1
        _avail_cnt = max(0, rule.capacity - _booked_cnt)
        _bk_ref = f"BK-{booking.id}"
        _wa_msg = (
            f"تم حجز حصة ركوب جديدة!\n"
            f"اسم العضو: {member.full_name}\n"
            f"تاريخ الحصة: {session_date_str}\n"
            f"موعد الحصة: {rule.start_time} – {rule.end_time}\n"
            f"المقاعد المحجوزة: {_booked_cnt} من {rule.capacity}\n"
            f"المقاعد المتاحة: {_avail_cnt}\n"
            f"رقم الحجز: {_bk_ref}\n"
            f"إسطبل الموريات للفروسية"
        )
        _queue_owner_booking_notification(db, "booking_created", "al_muriyat_booking_confirmed_ar", _bk_ref, _wa_msg, {
            "member_name": member.full_name,
            "booking_date": session_date_str,
            "start_time": rule.start_time,
            "end_time": rule.end_time,
            "booked_count": _booked_cnt,
            "available_count": _avail_cnt,
        })
        db.flush()
        return booking


def cancel_booking_by_member(db: Session, booking_id: int, member_id: int, reason: str = "", now_utc: datetime | None = None) -> Booking:
    now_utc = now_utc or utc_now()
    with immediate_tx(db):
        booking = db.get(Booking, booking_id)
        if not booking or booking.member_id != member_id:
            raise HTTPException(status_code=404, detail="الحجز غير موجود.")
        if booking.status != "active":
            raise HTTPException(status_code=409, detail="الحجز غير نشط أو تم إلغاؤه مسبقاً.")

        cutoff = _utc(booking.start_at_utc) - timedelta(minutes=CANCELLATION_CUTOFF_MINUTES)
        if not (now_utc < cutoff):
            raise HTTPException(status_code=400, detail="لا يمكن إلغاء الحجز قبل أقل من 15 دقيقة من بدء الحصة.")

        member = db.get(Account, member_id)
        booking.status = "cancelled_member"
        booking.cancellation_reason = (reason or "إلغاء من قِبل العضو").strip()[:250]
        booking.cancelled_by_id = member_id
        booking.cancelled_at = now_utc

        if not booking.credit_refunded:
            booking.credit_refunded = True
            member.credits += 1
            db.add(CreditTransaction(
                member_id=member.id,
                tx_type="cancel_refund",
                amount=1,
                balance_after=member.credits,
                booking_id=booking.id,
                actor_id=member.id,
                note=f"استرداد حصة لإلغاء الحجز بتاريخ {booking.session_date}",
                audit_ref=_ref("RF"),
            ))
        log_audit(db, member, "booking_cancelled_member", "booking", str(booking.id), {"date": booking.session_date, "refunded": True})
        _rule_cm = db.get(SessionRule, booking.session_rule_id)
        _bk_ref_cm = f"BK-{booking.id}"
        _wa_cm = (
            f"تم إلغاء حجز من قِبل العضو\n"
            f"اسم العضو: {member.full_name}\n"
            f"التاريخ: {booking.session_date}\n"
            f"الموعد: {_rule_cm.start_time if _rule_cm else ''} – {_rule_cm.end_time if _rule_cm else ''}\n"
            f"المقعد المُحرر: 1\n"
            f"استرداد حصة للعضو: نعم\n"
            f"رقم الحجز: {_bk_ref_cm}\n"
            f"إسطبل الموريات للفروسية"
        )
        _queue_owner_booking_notification(db, "booking_cancelled_member", "al_muriyat_booking_cancelled_ar", _bk_ref_cm, _wa_cm, {
            "member_name": member.full_name,
            "booking_date": booking.session_date,
            "refunded": True,
        })
        db.flush()
        return booking


def cancel_booking_by_admin(db: Session, booking_id: int, admin: Account, reason: str = "إلغاء إداري", refund_credit: bool = True, now_utc: datetime | None = None) -> Booking:
    now_utc = now_utc or utc_now()
    with immediate_tx(db):
        booking = db.get(Booking, booking_id)
        if not booking:
            raise HTTPException(status_code=404, detail="الحجز غير موجود.")
        if booking.status != "active":
            raise HTTPException(status_code=409, detail="الحجز غير نشط بالفعل.")

        member = db.get(Account, booking.member_id)
        booking.status = "cancelled_admin"
        booking.cancellation_reason = (reason or "إلغاء إداري").strip()[:250]
        booking.cancelled_by_id = admin.id
        booking.cancelled_at = now_utc
        refunded_now = False
        if refund_credit and not booking.credit_refunded:
            booking.credit_refunded = True
            member.credits += 1
            refunded_now = True
            db.add(CreditTransaction(
                member_id=member.id,
                tx_type="admin_refund",
                amount=1,
                balance_after=member.credits,
                booking_id=booking.id,
                actor_id=admin.id,
                note=f"استرداد إداري ({booking.cancellation_reason})",
                audit_ref=_ref("ARF"),
            ))
        log_audit(db, admin, "booking_cancelled_admin", "booking", str(booking.id), {"reason": booking.cancellation_reason, "refunded": refunded_now})
        _rule_ca = db.get(SessionRule, booking.session_rule_id)
        _bk_ref_ca = f"BK-{booking.id}"
        _wa_ca = (
            f"تم إلغاء حجز من قِبل الإدارة\n"
            f"اسم العضو: {member.full_name}\n"
            f"التاريخ: {booking.session_date}\n"
            f"الموعد: {_rule_ca.start_time if _rule_ca else ''} – {_rule_ca.end_time if _rule_ca else ''}\n"
            f"استرداد حصة للعضو: {'نعم' if refunded_now else 'لا'}\n"
            f"السبب: {booking.cancellation_reason}\n"
            f"رقم الحجز: {_bk_ref_ca}\n"
            f"إسطبل الموريات للفروسية"
        )
        _queue_owner_booking_notification(db, "booking_cancelled_admin", "al_muriyat_admin_cancellation_ar", _bk_ref_ca, _wa_ca, {
            "member_name": member.full_name,
            "booking_date": booking.session_date,
            "refunded": refunded_now,
            "reason": booking.cancellation_reason,
        })
        db.flush()
        return booking


def serialize_booking(db: Session, b: Booking, include_member: bool = False, now_utc: datetime | None = None) -> dict:
    now_utc = now_utc or utc_now()
    rule = db.get(SessionRule, b.session_rule_id)
    cutoff = _utc(b.start_at_utc) - timedelta(minutes=CANCELLATION_CUTOFF_MINUTES)
    data = {
        "id": b.id,
        "session_date": b.session_date,
        "session_rule_id": b.session_rule_id,
        "session_label": rule.label_ar if rule else "",
        "start_time": rule.start_time if rule else "",
        "end_time": rule.end_time if rule else "",
        "status": b.status,
        "credit_refunded": b.credit_refunded,
        "cancellation_reason": b.cancellation_reason,
        "can_cancel": b.status == "active" and now_utc < cutoff,
        "created_at": b.created_at.isoformat() if b.created_at else "",
    }
    if include_member:
        m = db.get(Account, b.member_id)
        data["member_id"] = b.member_id
        data["member_name"] = m.full_name if m else ""
        data["member_phone"] = m.phone if m else ""
    return data


# ================= WHATSAPP BUSINESS CLOUD API SETTINGS & OUTBOX =================
WA_SETTING_KEYS = {
    "recipient_phone": "wa_recipient_phone",
    "enabled": "wa_notifications_enabled",
    "notify_new_booking": "wa_notify_new_booking",
    "notify_member_cancel": "wa_notify_member_cancel",
    "notify_admin_cancel": "wa_notify_admin_cancel",
    "last_verified_connected": "wa_last_verified_connected",
}

WA_STATUS_MESSAGES = {
    "not_configured": "لم يتم إعداد ربط واتساب بعد.",
    "recipient_only": "تم حفظ رقم استقبال الإشعارات، لكن ربط واتساب الرسمي لم يكتمل بعد.",
    "ready": "إعدادات واتساب مكتملة، ويمكن اختبار الاتصال.",
    "connected": "واتساب متصل وجاهز لإرسال إشعارات الحجوزات.",
}


def mask_phone(phone: str) -> str:
    p = (phone or "").strip()
    if not p:
        return "غير محدد"
    digits = "".join(ch for ch in p if ch.isdigit())
    if len(digits) <= 4:
        return "****"
    return f"{digits[:2]}{'*' * max(2, len(digits) - 4)}{digits[-2:]}"


def _get_setting(db: Session, key: str, default: str = "") -> str:
    row = db.get(SiteSetting, key)
    return row.value if row and row.value is not None else default


def _set_setting(db: Session, key: str, value: str, label_ar: str = "") -> None:
    row = db.get(SiteSetting, key)
    if row:
        row.value = value
    else:
        db.add(SiteSetting(key=key, value=value, label_ar=label_ar or key))


def _meta_credentials_present() -> bool:
    return bool(WHATSAPP_ENABLED and WHATSAPP_ACCESS_TOKEN.strip() and WHATSAPP_PHONE_NUMBER_ID.strip())


def get_whatsapp_settings(db: Session) -> dict:
    recipient = _get_setting(db, WA_SETTING_KEYS["recipient_phone"], "").strip() or WHATSAPP_OWNER_RECIPIENT.strip()
    enabled = _get_setting(db, WA_SETTING_KEYS["enabled"], "false").lower() == "true"
    notify_new = _get_setting(db, WA_SETTING_KEYS["notify_new_booking"], "true").lower() == "true"
    notify_mem_cancel = _get_setting(db, WA_SETTING_KEYS["notify_member_cancel"], "true").lower() == "true"
    notify_adm_cancel = _get_setting(db, WA_SETTING_KEYS["notify_admin_cancel"], "true").lower() == "true"
    verified = _get_setting(db, WA_SETTING_KEYS["last_verified_connected"], "false").lower() == "true"
    meta_ready = _meta_credentials_present()

    if meta_ready and recipient and verified:
        status_key = "connected"
    elif meta_ready and recipient:
        status_key = "ready"
    elif recipient:
        status_key = "recipient_only"
    else:
        status_key = "not_configured"

    return {
        "status": status_key,
        "status_message": WA_STATUS_MESSAGES[status_key],
        "recipient_phone": recipient,
        "recipient_phone_masked": mask_phone(recipient),
        "notifications_enabled": enabled,
        "notify_new_booking": notify_new,
        "notify_member_cancel": notify_mem_cancel,
        "notify_admin_cancel": notify_adm_cancel,
        "meta_api_configured": meta_ready,
        "env_flags": {
            "whatsapp_enabled": bool(WHATSAPP_ENABLED),
            "access_token_set": bool(WHATSAPP_ACCESS_TOKEN.strip()),
            "phone_number_id_set": bool(WHATSAPP_PHONE_NUMBER_ID.strip()),
            "business_account_id_set": bool(WHATSAPP_BUSINESS_ACCOUNT_ID.strip()),
        },
        "can_test_connection": bool(meta_ready and recipient),
    }


def _queue_owner_booking_notification(
    db: Session,
    event_type: str,
    template_name: str,
    booking_ref: str,
    message_text: str,
    extra_payload: dict,
) -> None:
    """Create a deduplicated WhatsApp outbox event without ever blocking a booking."""
    cfg = get_whatsapp_settings(db)
    toggle_map = {
        "booking_created": cfg["notify_new_booking"],
        "booking_cancelled_member": cfg["notify_member_cancel"],
        "booking_cancelled_admin": cfg["notify_admin_cancel"],
    }
    recipient = cfg["recipient_phone"]
    is_enabled = cfg["notifications_enabled"] and toggle_map.get(event_type, True)
    dedupe_key = f"{event_type}:{booking_ref}"

    existing = db.scalars(
        select(NotificationEvent).where(NotificationEvent.event_type == event_type)
    ).all()
    for ev in existing:
        try:
            pj = json.loads(ev.payload_json or "{}")
            if pj.get("dedupe_key") == dedupe_key:
                return
        except Exception:
            pass

    if not is_enabled or not recipient or not cfg["meta_api_configured"]:
        ev_status = "disabled" if not is_enabled else "pending"
        if not cfg["meta_api_configured"] and is_enabled:
            ev_status = "disabled"
        payload = {**extra_payload, "booking_ref": booking_ref, "dedupe_key": dedupe_key, "message_ar": message_text}
        if not cfg["meta_api_configured"]:
            payload["note"] = "ربط Meta WhatsApp Business Cloud API غير مفعّل بعد."
        db.add(NotificationEvent(
            event_type=event_type,
            recipient_phone=recipient,
            template_name=template_name,
            payload_json=json.dumps(payload, ensure_ascii=False),
            status=ev_status,
        ))
        return

    payload = {**extra_payload, "booking_ref": booking_ref, "dedupe_key": dedupe_key, "message_ar": message_text}
    db.add(NotificationEvent(
        event_type=event_type,
        recipient_phone=recipient,
        template_name=template_name,
        payload_json=json.dumps(payload, ensure_ascii=False),
        status="pending",
    ))


def normalize_whatsapp_click_phone(raw_phone: str) -> str:
    """Normalize a WhatsApp Click-to-Chat phone number to international digits (Oman +968 default for 8 digits)."""
    digits = "".join(ch for ch in (raw_phone or "") if ch.isdigit())
    if digits.startswith("00"):
        digits = digits[2:]
    if len(digits) == 8:
        digits = "968" + digits
    return digits if 8 <= len(digits) <= 15 else ""


def build_whatsapp_booking_url(db: Session, member_name: str, booking_data: dict) -> str | None:
    """Build an official WhatsApp Click-to-Chat URL (https://wa.me/...) for a confirmed booking."""
    from urllib.parse import quote

    raw = (
        _get_setting(db, WA_SETTING_KEYS["recipient_phone"], "").strip()
        or _get_setting(db, "contact_whatsapp", "").strip()
        or WHATSAPP_OWNER_RECIPIENT.strip()
    )
    phone = normalize_whatsapp_click_phone(raw)
    if not phone:
        return None

    session_date = str(booking_data.get("session_date") or "").strip()
    start_time = str(booking_data.get("start_time") or "").strip()
    end_time = str(booking_data.get("end_time") or "").strip()
    session_time = f"{start_time} – {end_time}" if (start_time and end_time) else (start_time or end_time)

    message = (
        "السلام عليكم كابتن، حبيت أبلغك أني سجلت في الحصة بنجاح في إسطبل الموريات للفروسية.\n\n"
        f"الاسم: {member_name}\n"
        f"التاريخ: {session_date}\n"
        f"الوقت: {session_time}\n\n"
        "تم تأكيد حجزي في النظام. شكراً لك."
    )
    encoded = quote(message, safe="")
    return f"https://wa.me/{phone}?text={encoded}"
