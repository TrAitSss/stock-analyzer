"""认证与用户管理 API

- 登录/登出/当前用户：所有登录用户可用
- 用户管理（建号/改密/重置同步令牌/删除）：仅管理员

账号策略：不开放注册，由管理员手动建号。首个管理员通过 scripts/create_user.py 引导。
"""
import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from app.auth import (
    CurrentUser,
    clear_auth_cookie,
    create_access_token,
    generate_sync_token,
    get_current_user,
    hash_password,
    mask_sync_token,
    require_admin,
    set_auth_cookie,
    verify_password,
)
from app.core.limiter import limiter
from app.db import get_conn

router = APIRouter(prefix="/api/auth", tags=["auth"])


# ============================================================
# 请求模型
# ============================================================

class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=32)
    password: str = Field(..., min_length=1, max_length=128)


class CreateUserRequest(BaseModel):
    username: str = Field(..., min_length=2, max_length=32)
    password: str = Field(..., min_length=6, max_length=128)
    is_admin: bool = Field(False, description="是否管理员")


class ResetPasswordRequest(BaseModel):
    password: str = Field(..., min_length=6, max_length=128)


# ============================================================
# 登录 / 登出 / 当前用户
# ============================================================

@router.post("/login")
@limiter.limit("8/minute")
def login(request: Request, req: LoginRequest, response: Response):
    """登录：校验密码后把 JWT 写入 httpOnly Cookie（限流防暴力破解）。"""
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT id, username, password_hash, is_admin, sync_token, created_at "
            "FROM users WHERE username = ?",
            (req.username.strip(),),
        ).fetchone()
    finally:
        conn.close()

    if row is None or not verify_password(req.password, row["password_hash"]):
        # 统一错误信息避免用户名枚举
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "用户名或密码错误")

    token = create_access_token(row["id"], row["username"], bool(row["is_admin"]))
    set_auth_cookie(response, token)
    return {
        "ok": True,
        "user": {
            "id": row["id"],
            "username": row["username"],
            "is_admin": bool(row["is_admin"]),
        },
    }


@router.post("/logout")
def logout(response: Response):
    """登出：清除 Cookie。"""
    clear_auth_cookie(response)
    return {"ok": True}


@router.get("/me")
def me(user: CurrentUser = Depends(get_current_user)):
    """返回当前登录用户信息（sync_token 脱敏，完整令牌走 POST /sync-token）。"""
    return {
        "id": user.id,
        "username": user.username,
        "is_admin": user.is_admin,
        "sync_token_masked": mask_sync_token(user.sync_token),
        "created_at": user.created_at,
    }


@router.post("/sync-token")
def my_sync_token(user: CurrentUser = Depends(get_current_user)):
    """返回当前用户完整同步令牌（小软件上传用，登录后才可获取）。"""
    return {"sync_token": user.sync_token}


# ============================================================
# 用户管理（仅管理员）
# ============================================================

@router.get("/users")
def list_users(admin: CurrentUser = Depends(require_admin)):
    """列出所有用户（sync_token 脱敏）。"""
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT id, username, is_admin, sync_token, created_at "
            "FROM users ORDER BY id"
        ).fetchall()
    finally:
        conn.close()
    return {
        "items": [
            {
                "id": r["id"],
                "username": r["username"],
                "is_admin": bool(r["is_admin"]),
                "sync_token_masked": mask_sync_token(r["sync_token"]),
                "created_at": r["created_at"],
            }
            for r in rows
        ]
    }


@router.post("/users", status_code=status.HTTP_201_CREATED)
def create_user(req: CreateUserRequest, admin: CurrentUser = Depends(require_admin)):
    """管理员手动建号。"""
    conn = get_conn()
    try:
        # 用户名唯一性
        exists = conn.execute(
            "SELECT 1 FROM users WHERE username = ?", (req.username.strip(),)
        ).fetchone()
        if exists:
            raise HTTPException(status.HTTP_409_CONFLICT, "用户名已存在")
        conn.execute(
            "INSERT INTO users (username, password_hash, is_admin, sync_token) "
            "VALUES (?, ?, ?, ?)",
            (
                req.username.strip(),
                hash_password(req.password),
                1 if req.is_admin else 0,
                generate_sync_token(),
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "username": req.username.strip(), "is_admin": req.is_admin}


@router.post("/users/{user_id}/reset-password")
def reset_password(
    user_id: int,
    req: ResetPasswordRequest,
    admin: CurrentUser = Depends(require_admin),
):
    """重置某用户密码。"""
    conn = get_conn()
    try:
        cur = conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (hash_password(req.password), user_id),
        )
        conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "用户不存在")
    finally:
        conn.close()
    return {"ok": True, "user_id": user_id}


@router.post("/users/{user_id}/sync-token")
def regenerate_sync_token(
    user_id: int,
    admin: CurrentUser = Depends(require_admin),
):
    """重新生成某用户的券商同步令牌（旧令牌立即失效）。"""
    new_token = generate_sync_token()
    conn = get_conn()
    try:
        cur = conn.execute(
            "UPDATE users SET sync_token = ? WHERE id = ?", (new_token, user_id)
        )
        conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "用户不存在")
    finally:
        conn.close()
    return {"ok": True, "user_id": user_id, "sync_token": new_token}


@router.delete("/users/{user_id}")
def delete_user(user_id: int, admin: CurrentUser = Depends(require_admin)):
    """删除用户（连带其自选股/持仓/配置/历史，ON DELETE CASCADE）。"""
    if user_id == admin.id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "不能删除自己")
    conn = get_conn()
    try:
        cur = conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "用户不存在")
    finally:
        conn.close()
    return {"ok": True, "user_id": user_id}
