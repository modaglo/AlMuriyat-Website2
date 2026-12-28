from __future__ import annotations

from typing import Optional
from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    phone: str = Field(..., min_length=4, max_length=24)
    pin: str = Field(..., min_length=6, max_length=12)


class BookingCreateRequest(BaseModel):
    session_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    session_rule_id: int = Field(..., ge=1)


class BookingCancelRequest(BaseModel):
    reason: str = Field(default="", max_length=250)


class AdminMemberCreateRequest(BaseModel):
    full_name: str = Field(..., min_length=2, max_length=120)
    phone: str = Field(..., min_length=8, max_length=24)
    pin: str = Field(..., min_length=6, max_length=12)
    initial_package: bool = True
    notes: str = Field(default="", max_length=500)


class AdminMemberUpdateRequest(BaseModel):
    full_name: Optional[str] = Field(default=None, min_length=2, max_length=120)
    phone: Optional[str] = Field(default=None, min_length=8, max_length=24)
    status: Optional[str] = Field(default=None, pattern=r"^(active|suspended)$")
    notes: Optional[str] = Field(default=None, max_length=500)


class AdminPinResetRequest(BaseModel):
    new_pin: str = Field(..., min_length=6, max_length=12)


class AdminPackageAddRequest(BaseModel):
    note: str = Field(default="إضافة باقة 8 حصص", max_length=200)


class AdminBookingCancelRequest(BaseModel):
    reason: str = Field(default="إلغاء إداري", max_length=250)
    refund_credit: bool = True


class AdminBookingStatusRequest(BaseModel):
    status: str = Field(..., pattern=r"^(completed|no_show)$")
    reason: str = Field(default="", max_length=250)


class AdminCloseDateRequest(BaseModel):
    date_str: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    reason: str = Field(default="إغلاق إداري", max_length=200)


class AdminCloseSessionRequest(BaseModel):
    date_str: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    session_rule_id: int = Field(..., ge=1)
    reason: str = Field(default="إغلاق حصة", max_length=200)


class AdminScheduleConfigRequest(BaseModel):
    working_weekdays: list[int] = Field(..., min_length=1, max_length=7)
    booking_horizon_days: int = Field(..., ge=1, le=365)


class AdminSiteSettingsUpdateRequest(BaseModel):
    settings: dict[str, str]


class AdminGalleryUpdateRequest(BaseModel):
    title_ar: Optional[str] = Field(default=None, min_length=2, max_length=120)
    description_ar: Optional[str] = Field(default=None, max_length=300)
    visible: Optional[bool] = None
    featured: Optional[bool] = None
    sort_order: Optional[int] = Field(default=None, ge=1, le=999)
