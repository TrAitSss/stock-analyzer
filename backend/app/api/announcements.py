"""公告栏 API - 系统更新优化与重大事项发布

- GET    /api/announcements         公告列表（登录即可看，管理员与家人共用）
- POST   /api/announcements         发布新公告（管理员）
- DELETE /api/announcements/{aid}   撤回公告（管理员）
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.auth import CurrentUser, get_current_user, require_admin
from app.db import get_conn

logger = logging.getLogger("app.api.announcements")

router = APIRouter(tags=["announcements"])

_TAGS = {"update", "event"}


class AnnounceIn(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    body: str = Field(min_length=1, max_length=4000)
    tag: str = "update"


def _row_to_dict(row) -> dict:
    return {
        "id": row["id"],
        "title": row["title"],
        "body": row["body"],
        "tag": row["tag"],
        "author": row["author"],
        "created_at": row["created_at"],
    }


@router.get("/api/announcements")
def list_announcements(limit: int = 50, user: CurrentUser = Depends(get_current_user)):
    """公告列表，按发布时间倒序。limit 上限 100。"""
    limit = max(1, min(limit, 100))
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT id, title, body, tag, author, created_at FROM announcements "
            "ORDER BY created_at DESC, id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return {"items": [_row_to_dict(r) for r in rows]}
    finally:
        conn.close()


@router.post("/api/announcements")
def create_announcement(payload: AnnounceIn, admin: CurrentUser = Depends(require_admin)):
    """发布新公告（管理员）。"""
    if payload.tag not in _TAGS:
        raise HTTPException(status_code=422, detail="tag 仅支持 update / event")
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO announcements (title, body, tag, author) VALUES (?, ?, ?, ?)",
            (payload.title.strip(), payload.body.strip(), payload.tag, admin.username),
        )
        conn.commit()
        row = conn.execute(
            "SELECT id, title, body, tag, author, created_at FROM announcements WHERE id = ?",
            (cur.lastrowid,),
        ).fetchone()
        logger.info("[公告] %s 发布「%s」", admin.username, payload.title)
        return _row_to_dict(row)
    finally:
        conn.close()


@router.delete("/api/announcements/{aid}")
def delete_announcement(aid: int, admin: CurrentUser = Depends(require_admin)):
    """撤回公告（管理员）。"""
    conn = get_conn()
    try:
        cur = conn.execute("DELETE FROM announcements WHERE id = ?", (aid,))
        conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="公告不存在或已撤回")
        logger.info("[公告] %s 撤回 #%s", admin.username, aid)
        return {"ok": True}
    finally:
        conn.close()
