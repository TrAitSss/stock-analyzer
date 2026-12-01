"""认证安全服务：密码哈希、JWT、httpOnly Cookie、当前用户依赖

- 密码：bcrypt
- 会话：JWT(HS256) 置于 httpOnly Cookie，避免前端 JS 接触 token（防 XSS）
- 依赖：`Depends(get_current_user)` 注入当前登录用户；`require_admin` 限定管理员
- broker_sync token：每用户一个 sync_token，小软件上传时带 X-Sync-Token 反查用户
"""
from __future__ import annotations

import os
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

import bcrypt
import jwt
from fastapi import Cookie, Depends, HTTPException, Request, status

from app.core.config import (
    AUTH_COOKIE_MAX_AGE,
    AUTH_COOKIE_NAME,
    JWT_ALGORITHM,
    JWT_SECRET,
)
from app.db import get_conn


# ============================================================
# 密码哈希
# ============================================================

def hash_password(plain: str) -> str:
    """bcrypt 哈希密码（自动加盐）。返回 utf-8 字符串便于存 SQLite。"""
    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    """校验明文密码与 bcrypt 哈希是否匹配。"""
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except (ValueError, TypeError):
        return False


# ============================================================
# sync_token（broker_sync 小软件鉴权）
# ============================================================

def generate_sync_token() -> str:
    """生成每用户唯一的券商同步令牌。"""
    return "stk_" + secrets.token_urlsafe(24)


# ============================================================
# JWT
# ============================================================

def _ensure_secret() -> str:
    if not JWT_SECRET:
        raise RuntimeError(
            "JWT_SECRET 未配置。请在 backend/.env 设置（生成: "
            "python -c \"import secrets;print(secrets.token_urlsafe(48))\"）"
        )
    return JWT_SECRET


def create_access_token(user_id: int, username: str, is_admin: bool) -> str:
    """签发 JWT。有效期与 cookie 一致。"""
    now = datetime.now(timezone.utc)
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "username": username,
        "is_admin": bool(is_admin),
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=AUTH_COOKIE_MAX_AGE)).timestamp()),
    }
    return jwt.encode(payload, _ensure_secret(), algorithm=JWT_ALGORITHM)


def decode_token(token: str) -> dict:
    """解码并校验 JWT，失败抛 HTTPException(401)。"""
    try:
        return jwt.decode(token, _ensure_secret(), algorithms=[JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "登录已过期，请重新登录")
    except jwt.InvalidTokenError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "无效的登录凭证")


# ============================================================
# Cookie
# ============================================================

def set_auth_cookie(response, token: str) -> None:
    """把 JWT 写入 httpOnly Cookie。

    Secure 标志由环境变量 COOKIE_SECURE 控制：生产（nginx 反代 https）设 1，
    本地 http 开发留空或 0。防止 https 环境下会话被中间人窃取。
    """
    secure = os.getenv("COOKIE_SECURE", "0").lower() in ("1", "true", "yes", "on")
    response.set_cookie(
        key=AUTH_COOKIE_NAME,
        value=token,
        max_age=AUTH_COOKIE_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
    )


def mask_sync_token(token: str) -> str:
    """同步令牌脱敏：只保留前 8 + 后 4，中间打码（避免 JS 环境暴露完整上传凭证）。"""
    if not token or len(token) <= 12:
        return "***"
    return f"{token[:8]}...{token[-4:]}"


def mask_token_field(row: dict) -> dict:
    """把返回给前端的用户字典里的 sync_token 替换为脱敏值。"""
    d = dict(row)
    if "sync_token" in d:
        d["sync_token_masked"] = mask_sync_token(d["sync_token"])
        d.pop("sync_token", None)
    return d


def clear_auth_cookie(response) -> None:
    response.delete_cookie(key=AUTH_COOKIE_NAME, path="/")


# ============================================================
# 用户模型与依赖
# ============================================================

class CurrentUser:
    """当前登录用户的轻量封装。"""
    def __init__(self, row: sqlite3.Row | dict):
        d = dict(row)
        self.id: int = d["id"]
        self.username: str = d["username"]
        self.is_admin: bool = bool(d.get("is_admin", 0))
        self.sync_token: str = d["sync_token"]
        self.created_at: str = d.get("created_at", "")


def get_current_user(
    request: Request,
    stock_auth: str | None = Cookie(default=None, alias=AUTH_COOKIE_NAME),
) -> CurrentUser:
    """从 cookie 解析 JWT 并返回当前用户。未登录抛 401。"""
    if not stock_auth:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "未登录")
    payload = decode_token(stock_auth)
    try:
        user_id = int(payload["sub"])
    except (KeyError, ValueError):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "凭证格式错误")

    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT id, username, is_admin, sync_token, created_at FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "用户不存在")
    return CurrentUser(row)


def require_admin(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    """限定管理员访问。"""
    if not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "需要管理员权限")
    return user


def get_current_user_optional(
    request: Request,
    stock_auth: str | None = Cookie(default=None, alias=AUTH_COOKIE_NAME),
) -> CurrentUser | None:
    """从 cookie 解析当前用户；未登录/凭证无效返回 None（不抛 401）。

    用于诊股等匿名可用的端点：能识别用户就带 user_id 记录预测经验，
    匿名用户同样可用，只是预测记录 user_id 为 NULL。
    """
    if not stock_auth:
        return None
    try:
        payload = decode_token(stock_auth)
        user_id = int(payload["sub"])
    except Exception:
        return None
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT id, username, is_admin, sync_token, created_at FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return CurrentUser(row)


def resolve_user_by_sync_token(sync_token: str) -> CurrentUser:
    """broker_sync 小软件上传时，按 X-Sync-Token 反查用户。"""
    if not sync_token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "缺少 X-Sync-Token")
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT id, username, is_admin, sync_token, created_at FROM users WHERE sync_token = ?",
            (sync_token,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "同步令牌无效")
    return CurrentUser(row)
