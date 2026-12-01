"""指数定投信号 API（2026-09-16）——长期投资指导

- GET /api/dca/signal   当前定投信号（登录即可看，推荐页定投卡片数据源）
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends

from app.auth import get_current_user
from app.services.dca_advisor import get_dca_signal

logger = logging.getLogger("app.api.dca")

router = APIRouter(tags=["dca"])


@router.get("/api/dca/signal")
def dca_signal(user=Depends(get_current_user)):
    s = get_dca_signal()
    if not s:
        return {"signal": None, "reason": "估值数据未就绪（每日 17:00 扫描后更新）"}
    return {"signal": s}
