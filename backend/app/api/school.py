"""代码学校学习进度 API（2026-10-31 上线）

配套静态教学站 /school/（stock.yami.ink/school/，代码学校）。
- GET  /api/school/progress   读自己的学习进度（需登录）
- POST /api/school/progress   全量写学习进度（需登录）

设计（2026-10-31 定）：
- 教学站本身静态公开；进度同步只在登录时生效——主站 cookie 与 /school/ 同域共享，
  前端拿到 401 自动退回 localStorage 本地保存，接口**不提供任何匿名写路径**
  （公开可写的进度端点会被脚本随便涂改，这是刻意不给的）。
- 表按需建（CREATE TABLE IF NOT EXISTS，首请求时建），不动 db.py——教学附属
  功能不污染主 schema 管理文件。
- done = {课程号: 学完标记}；read = {课程号: 阅读进度百分比 0~100}。
  全量替换语义：前端每次发送完整状态，服务端不做合并（最简、幂等）。
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.auth import CurrentUser, get_current_user
from app.db import get_conn

logger = logging.getLogger("app.api.school")

router = APIRouter(tags=["school"])

# 课程号白名单：1~9（当前 7 门，留 8/9 给扩展课）
_COURSE_RE = re.compile(r"^[1-9]$")


class ProgressIn(BaseModel):
    done: dict = Field(default_factory=dict, description="{课程号: bool}")
    read: dict = Field(default_factory=dict, description="{课程号: 0~100}")


def _ensure_table(conn) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS school_progress ("
        " user_id INTEGER PRIMARY KEY,"
        " done_json TEXT NOT NULL DEFAULT '{}',"
        " read_json TEXT NOT NULL DEFAULT '{}',"
        " updated_at TEXT NOT NULL)"
    )


def _clean(payload: dict, kind: str) -> dict:
    """只留课程号 1~9 的合法值：done→bool，read→int 0~100。越界键直接丢弃。"""
    out: dict = {}
    for k, v in (payload or {}).items():
        if not _COURSE_RE.match(str(k)):
            continue
        if kind == "done":
            if isinstance(v, bool):
                out[str(k)] = v
        else:
            if isinstance(v, bool) or not isinstance(v, int):
                continue
            out[str(k)] = max(0, min(100, v))
    return out


@router.get("/api/school/progress")
def get_progress(user: CurrentUser = Depends(get_current_user)):
    conn = get_conn()
    try:
        _ensure_table(conn)
        row = conn.execute(
            "SELECT done_json, read_json, updated_at FROM school_progress "
            "WHERE user_id = ?", (user.id,)).fetchone()
        if not row:
            return {"done": {}, "read": {}, "updated_at": None}
        return {
            "done": json.loads(row["done_json"] or "{}"),
            "read": json.loads(row["read_json"] or "{}"),
            "updated_at": row["updated_at"],
        }
    finally:
        conn.close()


@router.post("/api/school/progress")
def save_progress(payload: ProgressIn,
                  user: CurrentUser = Depends(get_current_user)):
    done = _clean(payload.done, "done")
    read = _clean(payload.read, "read")
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_conn()
    try:
        _ensure_table(conn)
        conn.execute(
            "INSERT INTO school_progress (user_id, done_json, read_json, updated_at) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET "
            "done_json=excluded.done_json, read_json=excluded.read_json, "
            "updated_at=excluded.updated_at",
            (user.id, json.dumps(done, ensure_ascii=False),
             json.dumps(read, ensure_ascii=False), now))
        conn.commit()
        return {"ok": True, "done": done, "read": read, "updated_at": now}
    finally:
        conn.close()
