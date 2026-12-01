"""信息差看板 API - 龙虎榜/北向资金/限售解禁/板块资金流

数据源：akshare（盘后数据，带缓存）
- GET /api/info-edge/dashboard        综合看板汇总
- GET /api/info-edge/lhb               龙虎榜明细
- GET /api/info-edge/northbound        北向资金
- GET /api/info-edge/restricted        限售解禁清单
- GET /api/info-edge/sector-flow       板块资金流
- GET /api/info-edge/stock/{symbol}    个股信息差详情
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, Query

from app.auth import CurrentUser, get_current_user
from app.db import get_conn
from app.services.info_edge import (
    get_lhb_detail,
    get_lhb_top_net_buy,
    get_northbound_summary,
    get_northbound_history,
    get_restricted_release,
    get_upcoming_releases,
    get_sector_fund_flow,
    get_concept_fund_flow_realtime,
)

# 持仓数据库：统一走 app.db.get_conn()（读取 config.DB_PATH，支持环境变量覆盖）
# 保留 _POSITIONS_DB 仅用于启动探测（可被 DB_PATH 覆盖）

router = APIRouter(prefix="/api/info-edge", tags=["info-edge"])


def _df_to_records(df):
    """DataFrame 转 list[dict]，处理 NaN"""
    if df is None or df.empty:
        return []
    return df.where(df.notna(), None).to_dict(orient="records")


def _safe_round(value, ndigits=2):
    """安全 round，None 透传"""
    if value is None:
        return None
    try:
        v = float(value)
        if v != v:  # NaN
            return None
        return round(v, ndigits)
    except (TypeError, ValueError):
        return None


# ==================== 综合看板 ====================

@router.get("/dashboard")
def get_dashboard():
    """信息差综合看板：龙虎榜Top + 北向资金 + 解禁清单 + 板块资金流

    一次性聚合4大数据源，供前端首页看板渲染。
    """
    result = {
        "lhb_top": [],
        "northbound": {"summary": [], "history": []},
        "restricted_top": [],
        "sector_flow": [],
        "errors": [],
    }

    # 1. 龙虎榜净买额 Top 15
    try:
        df = get_lhb_top_net_buy(top_n=15)
        result["lhb_top"] = _format_lhb(df)
    except Exception as e:
        result["errors"].append(f"龙虎榜: {e}")

    # 2. 北向资金（今日汇总 + 近30日历史）
    try:
        summary = get_northbound_summary()
        # 只取北向（沪股通+深股通），过滤南向港股通
        nb_summary = summary[summary["direction"] == "北向"] if not summary.empty else summary
        result["northbound"]["summary"] = _format_northbound_summary(nb_summary)
    except Exception as e:
        result["errors"].append(f"北向汇总: {e}")

    try:
        history = get_northbound_history(symbol="北向资金", days=30)
        result["northbound"]["history"] = _format_northbound_history(history)
    except Exception as e:
        result["errors"].append(f"北向历史: {e}")

    # 3. 限售解禁 Top 15（按市值降序）
    try:
        df = get_upcoming_releases(top_n=15)
        result["restricted_top"] = _format_restricted(df)
    except Exception as e:
        result["errors"].append(f"限售解禁: {e}")

    # 4. 板块资金流 Top 20（概念板块，主力净流入）
    try:
        df = get_sector_fund_flow(sector_type="概念资金流", indicator="今日")
        if not df.empty:
            df = df.head(20)
        result["sector_flow"] = _format_sector_flow(df)
    except Exception as e:
        result["errors"].append(f"板块资金流: {e}")

    return result


# ==================== 单数据源详情 ====================

@router.get("/lhb")
def get_lhb(
    days_back: int = Query(30, ge=1, le=180, description="回看天数"),
    top_n: int = Query(50, ge=1, le=500, description="返回条数上限"),
):
    """龙虎榜明细（机构/游资席位异动）"""
    try:
        df = get_lhb_detail(days_back=days_back)
        if not df.empty and top_n:
            df = df.head(top_n)
        return {"data": _format_lhb(df), "count": len(df)}
    except Exception as e:
        return {"error": f"获取龙虎榜失败: {e}"}


@router.get("/northbound")
def get_northbound(
    days: int = Query(30, ge=1, le=365, description="历史天数"),
):
    """北向资金：今日汇总 + 历史净流入"""
    try:
        summary = get_northbound_summary()
        nb_summary = summary[summary["direction"] == "北向"] if not summary.empty else summary
        history = get_northbound_history(symbol="北向资金", days=days)
        return {
            "summary": _format_northbound_summary(nb_summary),
            "history": _format_northbound_history(history),
        }
    except Exception as e:
        return {"error": f"获取北向资金失败: {e}"}


@router.get("/restricted")
def get_restricted(
    forward_days: int = Query(90, ge=1, le=365, description="向前看天数"),
    top_n: int = Query(50, ge=1, le=500, description="返回条数上限"),
):
    """限售解禁清单"""
    try:
        df = get_restricted_release(forward_days=forward_days)
        if not df.empty and top_n:
            df = df.head(top_n)
        return {"data": _format_restricted(df), "count": len(df)}
    except Exception as e:
        return {"error": f"获取限售解禁失败: {e}"}


@router.get("/sector-flow")
def get_sector_flow(
    sector_type: str = Query("概念资金流", description="行业资金流/概念资金流"),
    indicator: str = Query("今日", description="今日/5日/10日"),
    top_n: int = Query(30, ge=1, le=100, description="返回条数上限"),
):
    """板块资金流排名"""
    try:
        df = get_sector_fund_flow(sector_type=sector_type, indicator=indicator)
        if not df.empty and top_n:
            df = df.head(top_n)
        return {"data": _format_sector_flow(df), "count": len(df)}
    except Exception as e:
        return {"error": f"获取板块资金流失败: {e}"}


@router.get("/stock/{symbol}")
def get_stock_info_edge(symbol: str):
    """个股信息差详情：该股是否在龙虎榜/解禁清单中"""
    result = {
        "symbol": symbol,
        "in_lhb": [],
        "in_restricted": [],
        "errors": [],
    }
    try:
        df = get_lhb_detail(days_back=60)
        if not df.empty:
            hits = df[df["code"] == symbol]
            result["in_lhb"] = _format_lhb(hits)
    except Exception as e:
        result["errors"].append(f"龙虎榜查询: {e}")

    try:
        df = get_restricted_release(forward_days=180)
        if not df.empty:
            hits = df[df["code"] == symbol]
            result["in_restricted"] = _format_restricted(hits)
    except Exception as e:
        result["errors"].append(f"解禁查询: {e}")

    return result


# ==================== 持仓预警 ====================

@router.get("/positions-alert")
def get_positions_alert(user: CurrentUser = Depends(get_current_user)):
    """扫描当前用户持仓股的信息差信号（龙虎榜异动 + 限售解禁）

    读取 broker_positions 表（仅当前用户），对每只持仓股检查：
    1. 近60天是否上龙虎榜 → 机构/游资席位异动
    2. 未来180天是否有限售解禁 → 抛压预警

    返回每只持仓股的告警列表 + 规则化卖出概率（C-3 替换为 ML 概率）
    """
    # 1. 读取当前用户持仓
    db = get_conn()
    db.row_factory = sqlite3.Row
    try:
        rows = db.execute(
            """
            SELECT symbol, name, volume, cost, current_price, pnl, pnl_pct
            FROM broker_positions
            WHERE user_id = ?
            ORDER BY (pnl_pct IS NULL), pnl_pct DESC
            """,
            (user.id,),
        ).fetchall()
    finally:
        db.close()

    if not rows:
        return {"alerts": [], "summary": {"total": 0, "alerted": 0}, "error": "无持仓数据"}

    positions = [dict(r) for r in rows]

    # 2. 批量拉取信息差数据（一次拉取，所有持仓共用）
    lhb_df = None
    restricted_df = None
    errors = []
    try:
        lhb_df = get_lhb_detail(days_back=60)
    except Exception as e:
        errors.append(f"龙虎榜: {e}")
    try:
        restricted_df = get_restricted_release(forward_days=180)
    except Exception as e:
        errors.append(f"限售解禁: {e}")

    # 3. 逐只持仓扫描
    alerts = []
    for pos in positions:
        symbol = pos["symbol"]
        pos_alert = {
            "symbol": symbol,
            "name": pos.get("name"),
            "volume": pos.get("volume"),
            "pnl_pct": pos.get("pnl_pct"),
            "lhb_hits": [],
            "restricted_hits": [],
            "sell_probability": 50,  # 基础50%，C-3替换为ML
            "risk_level": "normal",
            "signals": [],
        }

        # 龙虎榜扫描（取最近一次上榜）
        if lhb_df is not None and not lhb_df.empty:
            hits = lhb_df[lhb_df["code"] == symbol]
            if not hits.empty:
                latest = hits.sort_values("date", ascending=False).iloc[0:1]
                hit = _format_lhb(latest)[0]
                pos_alert["lhb_hits"].append(hit)
                # 信号判断
                net_buy = hit.get("net_buy") or 0
                after_1d = hit.get("after_1d")
                interpretation = hit.get("interpretation") or ""
                if net_buy < 0:
                    pos_alert["sell_probability"] += 20
                    pos_alert["signals"].append(f"龙虎榜净卖出 {net_buy/1e8:.2f}亿")
                elif "机构买入" in interpretation:
                    pos_alert["signals"].append(f"龙虎榜机构买入 {net_buy/1e8:.2f}亿")
                if after_1d is not None and after_1d < -5:
                    pos_alert["sell_probability"] += 15
                    pos_alert["signals"].append(f"上榜后1日跌 {after_1d:.1f}%")

        # 解禁扫描（取最近一次解禁）
        if restricted_df is not None and not restricted_df.empty:
            hits = restricted_df[restricted_df["code"] == symbol]
            if not hits.empty:
                latest = hits.sort_values("release_date", ascending=True).iloc[0:1]
                hit = _format_restricted(latest)[0]
                pos_alert["restricted_hits"].append(hit)
                # 信号判断
                release_date = hit.get("release_date")
                ratio = hit.get("ratio_to_float") or 0
                value = hit.get("actual_value") or 0
                days_to_release = _days_until(release_date)
                if days_to_release is not None:
                    if days_to_release <= 30 and ratio > 0.1:
                        pos_alert["sell_probability"] += 20
                        pos_alert["signals"].append(f"{days_to_release}天后解禁 {value/1e8:.1f}亿 占流通{ratio*100:.1f}%")
                    elif days_to_release <= 90:
                        pos_alert["sell_probability"] += 10
                        pos_alert["signals"].append(f"{days_to_release}天后解禁 {value/1e8:.1f}亿")
                    else:
                        pos_alert["signals"].append(f"{days_to_release}天后解禁（远期）")

        # 风险等级
        prob = max(0, min(100, pos_alert["sell_probability"]))
        pos_alert["sell_probability"] = prob
        if prob >= 70:
            pos_alert["risk_level"] = "high"
        elif prob >= 60:
            pos_alert["risk_level"] = "medium"

        if pos_alert["lhb_hits"] or pos_alert["restricted_hits"]:
            alerts.append(pos_alert)

    alerted_count = len(alerts)
    return {
        "alerts": alerts,
        "summary": {
            "total": len(positions),
            "alerted": alerted_count,
            "normal": len(positions) - alerted_count,
        },
        "errors": errors,
    }


def _days_until(date_str) -> int | None:
    """计算今天到 date_str 的天数"""
    if not date_str:
        return None
    try:
        target = datetime.strptime(str(date_str), "%Y-%m-%d")
        return (target - datetime.now()).days
    except (ValueError, TypeError):
        return None


# ==================== 格式化函数 ====================

def _format_lhb(df):
    records = []
    for _, r in df.iterrows():
        records.append({
            "code": r.get("code"),
            "name": r.get("name"),
            "date": r.get("date"),
            "interpretation": r.get("interpretation"),
            "close": _safe_round(r.get("close")),
            "pct_change": _safe_round(r.get("pct_change")),
            "net_buy": _safe_round(r.get("net_buy")),
            "buy_amount": _safe_round(r.get("buy_amount")),
            "sell_amount": _safe_round(r.get("sell_amount")),
            "turnover": _safe_round(r.get("turnover")),
            "net_buy_ratio": _safe_round(r.get("net_buy_ratio")),
            "turnover_rate": _safe_round(r.get("turnover_rate")),
            "float_mv": _safe_round(r.get("float_mv")),
            "reason": r.get("reason"),
            "after_1d": _safe_round(r.get("after_1d")),
            "after_2d": _safe_round(r.get("after_2d")),
            "after_5d": _safe_round(r.get("after_5d")),
            "after_10d": _safe_round(r.get("after_10d")),
        })
    return records


def _format_northbound_summary(df):
    records = []
    for _, r in df.iterrows():
        records.append({
            "date": r.get("date"),
            "channel": r.get("channel"),
            "board": r.get("board"),
            "direction": r.get("direction"),
            "net_buy": _safe_round(r.get("net_buy")),
            "fund_inflow": _safe_round(r.get("fund_inflow")),
            "up_count": int(r["up_count"]) if r.get("up_count") is not None and str(r.get("up_count")) != "nan" else None,
            "down_count": int(r["down_count"]) if r.get("down_count") is not None and str(r.get("down_count")) != "nan" else None,
            "related_index": r.get("related_index"),
            "index_pct": _safe_round(r.get("index_pct")),
        })
    return records


def _format_northbound_history(df):
    records = []
    for _, r in df.iterrows():
        records.append({
            "date": r.get("date"),
            "net_buy": _safe_round(r.get("net_buy")),
            "buy_amount": _safe_round(r.get("buy_amount")),
            "sell_amount": _safe_round(r.get("sell_amount")),
            "cumulative_net_buy": _safe_round(r.get("cumulative_net_buy")),
            "holding_mv": _safe_round(r.get("holding_mv")),
            "leading_stock": r.get("leading_stock"),
            "leading_pct": _safe_round(r.get("leading_pct")),
            "hs300": _safe_round(r.get("hs300")),
            "hs300_pct": _safe_round(r.get("hs300_pct")),
        })
    return records


def _format_restricted(df):
    records = []
    for _, r in df.iterrows():
        records.append({
            "code": r.get("code"),
            "name": r.get("name"),
            "release_date": r.get("release_date"),
            "share_type": r.get("share_type"),
            "release_shares": _safe_round(r.get("release_shares")),
            "actual_shares": _safe_round(r.get("actual_shares")),
            "actual_value": _safe_round(r.get("actual_value")),
            "ratio_to_float": _safe_round(r.get("ratio_to_float"), 4),
            "pre_close": _safe_round(r.get("pre_close")),
            "pre_20d_pct": _safe_round(r.get("pre_20d_pct")),
            "after_20d_pct": _safe_round(r.get("after_20d_pct")),
        })
    return records


def _format_sector_flow(df):
    records = []
    for _, r in df.iterrows():
        records.append({
            "name": r.get("name"),
            "pct_change": _safe_round(r.get("pct_change")),
            "main_net": _safe_round(r.get("main_net")),
            "main_net_pct": _safe_round(r.get("main_net_pct")),
            "super_large_net": _safe_round(r.get("super_large_net")),
            "large_net": _safe_round(r.get("large_net")),
            "medium_net": _safe_round(r.get("medium_net")),
            "small_net": _safe_round(r.get("small_net")),
            "top_stock": r.get("top_stock"),
        })
    return records
