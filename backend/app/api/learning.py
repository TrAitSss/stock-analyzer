"""自我学习 API - 经验看板 + 手动触发验证

- GET  /api/learning/stats    经验看板数据（累计次数/命中率/权重/趋势）
- POST /api/learning/verify   立即执行事后验证回填 + 权重自适应
- POST /api/learning/scan     手动触发全市场扫描流水线
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends

from app.auth import CurrentUser, get_current_user, require_admin
from app.services.learning import (
    get_dashboard_stats,
    recalibrate_weights,
    verify_pending,
)

logger = logging.getLogger("app.api.learning")

router = APIRouter(prefix="/api/learning", tags=["learning"])


@router.get("/stats")
def learning_stats(user: CurrentUser = Depends(get_current_user)):
    """经验看板：累计预测、总体/各源命中率、当前生效权重、近30天趋势（只读，登录即可看）。"""
    stats = get_dashboard_stats()
    # 学习引擎 2.0：因子有效性 + 相对基准超额 + 最新洞察 + 今日扫描状态 + Top榜 + 收市日报
    from app.db import get_conn
    from app.services.market_scanner import (
        get_factor_ic_summary, get_latest_report, get_scan_top10,
    )
    stats["factor_ic"] = get_factor_ic_summary()
    stats["scan_top10"] = get_scan_top10()
    stats["daily_report"] = get_latest_report()
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT AVG(actual_return_pct - benchmark_return_pct) AS avg_excess, "
            "       SUM(CASE WHEN benchmark_return_pct IS NOT NULL THEN 1 ELSE 0 END) AS n "
            "FROM prediction_records WHERE hit IS NOT NULL AND benchmark_return_pct IS NOT NULL"
        ).fetchone()
        stats["benchmark"] = {
            "avg_excess_pct": round(float(row["avg_excess"]), 3) if row["avg_excess"] is not None else None,
            "samples": int(row["n"] or 0),
        }
        stats["insights"] = [dict(r) for r in conn.execute(
            "SELECT regime, pattern, evidence, confidence, created_at FROM insights "
            "WHERE status='active' ORDER BY confidence DESC LIMIT 8").fetchall()]
        scan = conn.execute(
            "SELECT * FROM scan_status ORDER BY date DESC LIMIT 1").fetchone()
        if scan:
            sd = dict(scan)
            # regime 藏在 meta_json 里，解析到顶级字段供前端直接展示
            try:
                import json as _json
                meta = _json.loads(sd.get("meta_json") or "{}")
                sd["regime"] = meta.get("regime")
            except Exception:
                sd["regime"] = None
            stats["scan_status"] = sd
        else:
            stats["scan_status"] = None
    finally:
        conn.close()
    return stats


@router.post("/verify")
def run_verify(admin: CurrentUser = Depends(require_admin)):
    """手动触发事后验证回填 + 权重自适应（仅管理员；正常由后台任务自动执行）。"""
    stats = verify_pending(max_rows=300)
    weights = recalibrate_weights()
    return {"ok": True, "verify": stats, "weights": weights}


@router.post("/scan")
def run_scan(admin: CurrentUser = Depends(require_admin)):
    """手动触发全市场扫描流水线（仅管理员）：因子扫描 → IC → LLM 精析 → 蒸馏。

    force=True 忽略当日标记重跑（冷启动/调试用）。可能耗时 10-30 分钟（含历史回填）。
    """
    from app.services.market_scanner import (
        distill_insights, run_daily_scan, run_scan_deep, update_factor_ic,
    )
    r1 = run_daily_scan(force=True)
    out: dict = {"scan": r1}
    if not r1.get("skipped"):
        out["factor_ic"] = update_factor_ic()
        out["deep"] = run_scan_deep()
        out["distill"] = distill_insights(force=True)
    return {"ok": True, **out}
