from __future__ import annotations
from datetime import datetime
from typing import Optional, Any
import json
import re
from pydantic import BaseModel, Field, field_validator
from backend.models.user import ACCOUNT_CATEGORIES

# The languages a person can read the system in (frontend/src/i18n/locale.js SUPPORTED_LANGUAGES). The account's language
# is the one the page shows and the one system messages are written in (owner, 2026-11-21: 手机语言、账号语言、系统消息语言一致).
LANGUAGES = ("zh", "de", "en", "ar", "tr", "pl", "hu", "vi")


def clean_language(value: Optional[str], default: Optional[str] = None) -> Optional[str]:
    code = (value or "").strip().lower().replace("_", "-").split("-")[0]
    return code if code in LANGUAGES else default


class UserBase(BaseModel):
    username: str
    display_name: str
    email: Optional[str] = None
    role: str = "worker"
    account_category: str = "non_employee"
    manager_user_id: Optional[int] = None
    can_delegate_permissions: bool = False
    lang: str = "zh"
    avatar_color: str = "#4f6ef7"
    bound_supplier_id: Optional[int] = None
    bound_warehouse: Optional[str] = None
    bound_biz_line: Optional[str] = None
    bound_zone: Optional[str] = None
    client_warehouses: Optional[str] = None
    permissions: Optional[list[str]] = None
    is_active: bool = True

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        clean = value.strip().lower()
        if not clean:
            return None
        if len(clean) > 254 or not re.fullmatch("[^@\\s]+@[^@\\s]+\\.[^@\\s]+", clean):
            raise ValueError("请输入有效的邮箱地址")
        return clean

    @field_validator("account_category")
    @classmethod
    def validate_account_category(cls, value: str) -> str:
        if value not in ACCOUNT_CATEGORIES:
            raise ValueError("无效的账号分类")
        return value


class UserCreate(UserBase):
    password: str
    employee_id: Optional[int] = None


class UserUpdate(BaseModel):
    display_name: Optional[str] = None
    email: Optional[str] = None

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        clean = value.strip().lower()
        if not clean:
            return None
        if len(clean) > 254 or not re.fullmatch("[^@\\s]+@[^@\\s]+\\.[^@\\s]+", clean):
            raise ValueError("请输入有效的邮箱地址")
        return clean

    role: Optional[str] = None
    account_category: Optional[str] = None
    manager_user_id: Optional[int] = None
    can_delegate_permissions: Optional[bool] = None
    lang: Optional[str] = None
    avatar_color: Optional[str] = None
    bound_supplier_id: Optional[int] = None
    bound_warehouse: Optional[str] = None
    bound_biz_line: Optional[str] = None
    bound_zone: Optional[str] = None
    client_warehouses: Optional[str] = None
    permissions: Optional[list[str]] = None
    is_active: Optional[bool] = None
    password: Optional[str] = None
    employee_id: Optional[int] = None

    @field_validator("account_category")
    @classmethod
    def validate_account_category(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and value not in ACCOUNT_CATEGORIES:
            raise ValueError("无效的账号分类")
        return value


class UserOut(UserBase):
    id: int
    created_at: datetime
    last_login: Optional[datetime] = None
    # 身份切换 (services/acting.py): the account's own role, the appointment it works in now, the ones it can switch to
    primary_role: Optional[str] = None
    acting: Optional[dict] = None
    acting_options: list[dict] = []

    model_config = {"from_attributes": True}

    @field_validator("permissions", mode="before")
    @classmethod
    def parse_permissions(cls, value: Any):
        if isinstance(value, str):
            try:
                return json.loads(value)
            except json.JSONDecodeError:
                return None
        return value


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


class LoginIn(BaseModel):
    username: str
    password: str


class ChangePasswordIn(BaseModel):
    old_password: str
    new_password: str


class PasswordResetRequest(BaseModel):
    email: str

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        clean = value.strip().lower()
        if len(clean) > 254 or not re.fullmatch("[^@\\s]+@[^@\\s]+\\.[^@\\s]+", clean):
            raise ValueError("请输入有效的邮箱地址")
        return clean


class PasswordResetConfirm(BaseModel):
    token: str
    new_password: str = Field(min_length=12, max_length=128)

    @field_validator("new_password")
    @classmethod
    def validate_bcrypt_password_length(cls, value: str) -> str:
        if len(value.encode("utf-8")) > 72:
            raise ValueError("密码不能超过 72 字节")
        return value
