"""手动持仓管理 + 每日持仓深度评估

手动持仓：今日审股卡片「记一笔」（quick-add）+ 持仓页直接改/卖/删（quick-edit）。

每日深度评估：对 manual_positions 每只股票复用 ai.py 的上下文组装 +
_POSITION_SYSTEM_PROMPT 调 LLM 给出 hold/reduce/clear + 目标/止损/理由，
由 portfolio_report.py 每日收盘后触发并推送 Server酱。

注：AI 对话记账（/chat、/chat/history）已于 2026-09-07 下线——quick-add/quick-edit
表单已覆盖全部记账场景，对话解析是冗余路径。历史对话存档保留在 portfolio_chat 表。
"""

# 注意：此文件绝不能加 from __future__ import annotations！
# slowapi @limiter.limit 装饰器 + future annotations 组合下，fastapi 0.115.0 会把
# Pydantic body 模型注解解析成 query 参数（body_params 空 → 422 Field required），
# 2026-08-30 线上抓到的真实 bug。同理 Annotated[..., Body()] / = Body(...) 也不可靠，
# 只有去掉 future annotations（真实类注解）才能让 limiter 端点正常解析 body。

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.auth import CurrentUser, get_current_user
from app.core.limiter import limiter
from app.data.akshare_loader import get_stock_daily
from app.db import get_conn
from app.services.llm import chat_json, is_configured, LLMError

logger = logging.getLogger("app.api.portfolio_chat")

router = APIRouter(prefix="/api/ai/portfolio", tags=["portfolio"])


class QuickEditRequest(BaseModel):
    """手动持仓管理（Phase5）：改数量/成本、卖出、删除。无 LLM 解析。"""
    symbol: str = Field(..., min_length=6, max_length=6)
    action: str = Field(..., pattern="^(modify|sell|delete)$")
    volume: int | None = Field(None, ge=1, le=100_000_000, description="modify=修改后总数量；sell=卖出股数（缺省=全部卖出）")
    cost: float | None = Field(None, gt=0, description="modify=新成本价")
    note: str = Field("", max_length=100)


@router.post("/quick-edit")
@limiter.limit("20/minute")
def quick_edit(
    request: Request,
    req: QuickEditRequest,
    user: CurrentUser = Depends(get_current_user),
):
    """手动持仓管理：改数量/成本、卖出（部分/全部=删除）、直接删除（Phase5）。

    用户在持仓页直接操作，不再依赖 AI 对话解析。
    """
    symbol = req.symbol.strip()
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT id, volume, cost, name, note FROM manual_positions "
            "WHERE user_id = ? AND symbol = ?",
            (user.id, symbol),
        ).fetchone()
        if not row:
            return {"ok": False, "error": f"未找到 {symbol} 的持仓记录（请先「记一笔」建仓）"}
        old_vol = int(row["volume"])

        if req.action == "delete":
            conn.execute("DELETE FROM manual_positions WHERE user_id=? AND id=?", (user.id, row["id"]))
            reply = f"✓ 已删除 {symbol} 的持仓记录"
        elif req.action == "sell":
            # 缺省（volume 未传）= 全部卖出；显式传 0 已被 Pydantic ge=1 拦截（2026-09-01 UX审查 f1/f5）
            sell_vol = old_vol if req.volume is None else req.volume
            if sell_vol > old_vol:
                return {"ok": False, "error": f"卖出 {sell_vol} 股超过持仓 {old_vol} 股，请重新输入"}
            if sell_vol >= old_vol:
                conn.execute("DELETE FROM manual_positions WHERE user_id=? AND id=?", (user.id, row["id"]))
                reply = f"✓ 已清仓 {symbol}（{old_vol} 股全部卖出）"
            else:
                conn.execute(
                    "UPDATE manual_positions SET volume=?, updated_at=datetime('now','localtime') "
                    "WHERE user_id=? AND id=?",
                    (old_vol - sell_vol, user.id, row["id"]),
                )
                reply = f"✓ 已卖出 {symbol} {sell_vol} 股（剩余 {old_vol - sell_vol} 股）"
        else:  # modify
            updates: list[str] = []
            args: list = []
            if req.volume is not None:
                updates.append("volume=?")
                args.append(req.volume)
            if req.cost is not None:
                updates.append("cost=?")
                args.append(round(req.cost, 3))
            if req.note:
                updates.append("note=?")
                args.append(req.note)
            if not updates:
                return {"ok": False, "error": "请提供要修改的数量/成本/备注（当前 "
                        f"{old_vol} 股 · 成本 ¥{row['cost'] or '—'}）"}
            updates.append("updated_at=datetime('now','localtime')")
            args.extend([user.id, row["id"]])
            conn.execute(
                f"UPDATE manual_positions SET {', '.join(updates)} WHERE user_id=? AND id=?",
                args,
            )
            reply = f"✓ 已修改 {symbol}"
            if req.volume is not None:
                reply += f"：{req.volume} 股"
            if req.cost is not None:
                reply += f" · 成本 ¥{req.cost}"
            if req.note:
                reply += f" · 备注：{req.note}"
        conn.commit()
    finally:
        conn.close()
    return {"ok": True, "reply": reply, "symbol": symbol}


class QuickAddRequest(BaseModel):
    """今日审股卡片「记一笔」：轻量建仓登记（无 LLM 解析）。"""
    symbol: str = Field(..., min_length=6, max_length=6)
    volume: int = Field(..., ge=1, le=10_000_000)
    cost: float | None = Field(None, gt=0)
    note: str = Field("", max_length=100)


@router.post("/quick-add")
@limiter.limit("10/minute")
def quick_add(
    request: Request,
    req: QuickAddRequest,
    user: CurrentUser = Depends(get_current_user),
):
    """从今日审股卡片一键登记建仓（Phase2）：来源标记 recommend，供持仓页展示推荐后表现。"""
    symbol = req.symbol.strip()
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT id, volume, cost, name, note FROM manual_positions "
            "WHERE user_id = ? AND symbol = ?",
            (user.id, symbol),
        ).fetchone()
        today = datetime.now().strftime("%Y-%m-%d")
        if row:
            old_vol = int(row["volume"])
            old_cost = float(row["cost"]) if row["cost"] else None
            new_vol = old_vol + req.volume
            if req.cost and old_cost:
                new_cost = (old_cost * old_vol + req.cost * req.volume) / new_vol
            else:
                new_cost = req.cost if req.cost else old_cost
            conn.execute(
                "UPDATE manual_positions SET volume=?, cost=?, note=?, "
                "updated_at=datetime('now','localtime') WHERE user_id=? AND id=?",
                (new_vol, round(new_cost, 3), req.note or row["note"] or "",
                 user.id, row["id"]),
            )
            reply = (f"✓ 已加仓 {symbol}：{old_vol} + {req.volume} = {new_vol} 股"
                     f"（加权成本 ¥{round(new_cost, 2)}）")
        else:
            conn.execute(
                "INSERT INTO manual_positions (user_id, symbol, name, volume, cost, note, source, recommend_date) "
                "VALUES (?, ?, '', ?, ?, ?, 'recommend', ?)",
                (user.id, symbol, req.volume, req.cost, req.note, today),
            )
            reply = f"✓ 已登记建仓 {symbol}：{req.volume} 股" + (f"，成本 ¥{req.cost}" if req.cost else "")
        conn.commit()
        # 返回持仓总量供前端同步「已建仓」徽章（2026-09-01 UX审查 f10：setBuilt 曾用本次增量而非累计）
        total_vol = req.volume if not row else int(row["volume"]) + req.volume
    finally:
        conn.close()
    return {"ok": True, "reply": reply, "symbol": symbol, "total_volume": total_vol}


@router.get("/positions")
def portfolio_positions(user: CurrentUser = Depends(get_current_user)):
    """返回手动持仓列表（附现价/浮动盈亏 + Phase2 推荐来源与推荐后表现）。"""
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT id, symbol, name, volume, cost, note, source, recommend_date, created_at "
            "FROM manual_positions WHERE user_id = ? ORDER BY symbol",
            (user.id,),
        ).fetchall()
        # 批量查这些持仓的 AI 推荐（含前向收益/命中），供「来自系统推荐」标注。
        # Phase4 修复：收集全部历史推荐，按 recommend_date 精确匹配「建仓那天的推荐」，
        # 而非取最近一次——同一股票多次被推荐时，徽章必须对应"用户买入那次"的表现。
        rec_map: dict[str, list[dict]] = {}
        if rows:
            syms = [r["symbol"] for r in rows]
            ph = ",".join("?" * len(syms))
            for rr in conn.execute(
                "SELECT symbol, date, verdict, fwd_1d, fwd_5d, vs_benchmark, hit "
                f"FROM market_research_daily WHERE ai_ok = 1 AND symbol IN ({ph}) "
                "ORDER BY date DESC",
                syms,
            ).fetchall():
                rec_map.setdefault(rr["symbol"], []).append({
                    "date": rr["date"], "verdict": rr["verdict"],
                    "fwd_1d": rr["fwd_1d"], "fwd_5d": rr["fwd_5d"],
                    "vs_benchmark": rr["vs_benchmark"], "hit": rr["hit"],
                })
    finally:
        conn.close()

    items = []
    total_cost = 0.0
    total_mv = 0.0
    for r in rows:
        p = dict(r)
        current = None
        try:
            # 注意：get_stock_daily(symbol, start, end)——start 在前、end 在后（审查修复，曾写反导致现价取不到）
            today = datetime.now().strftime("%Y-%m-%d")
            start_30d = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")
            df = get_stock_daily(p["symbol"], start_30d, today)
            if df is not None and not df.empty:
                current = round(float(df.iloc[-1]["close"]), 2)
        except Exception:
            current = None
        cost = float(p["cost"]) if p["cost"] else None
        pnl = (current - cost) * int(p["volume"]) if (current and cost) else None
        pnl_pct = (current - cost) / cost * 100 if (current and cost) else None
        mv = current * int(p["volume"]) if current else (cost * int(p["volume"]) if cost else 0)
        p["current_price"] = current
        p["pnl"] = round(pnl, 2) if pnl is not None else None
        p["pnl_pct"] = round(pnl_pct, 2) if pnl_pct is not None else None
        p["market_value"] = round(mv, 2) if mv else 0
        # Phase2/4：来自系统推荐的持仓，附「建仓那天的推荐」及推荐后表现
        #（优先按 recommend_date 精确匹配，无则取最近一次——2026-09-01 审查修复数据误导）
        _recs = rec_map.get(p["symbol"])
        _rec = None
        if _recs:
            if p.get("recommend_date"):
                _rec = next((x for x in _recs if x["date"] == p["recommend_date"]), None)
            _rec = _rec or _recs[0]
        p["recommend"] = _rec
        if cost:
            total_cost += cost * int(p["volume"])
        if mv:
            total_mv += mv
        items.append(p)

    return {
        "ok": True,
        "items": items,
        "total": len(items),
        "total_cost": round(total_cost, 2),
        "total_mv": round(total_mv, 2),
        "total_pnl": round(total_mv - total_cost, 2),
        "total_pnl_pct": round((total_mv - total_cost) / total_cost * 100, 2) if total_cost else 0,
    }


@router.get("/evaluate")
@limiter.limit("5/hour")
def evaluate_portfolio(
    request: Request,
    user: CurrentUser = Depends(get_current_user),
):
    """对手动持仓逐只做 AI 深度评估（hold/reduce/clear + 目标/止损 + 理由）。

    复用 ai.py 的 _build_context + _POSITION_SYSTEM_PROMPT + 规则降级，
    与 /api/ai/position-advice 逻辑一致，只是数据源为 manual_positions。
    """
    from app.api.ai import (
        _build_context,
        _POSITION_SYSTEM_PROMPT,
        _build_position_user_prompt,
        _normalize_position_advice,
        _fallback_position_advice,
    )

    if not is_configured(user.id):
        return {"configured": False, "error": "未配置 API Key，无法 AI 评估。", "items": []}

    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT symbol, name, volume, cost FROM manual_positions WHERE user_id = ? ORDER BY symbol",
            (user.id,),
        ).fetchall()
    finally:
        conn.close()

    if not rows:
        return {"configured": True, "error": "暂无手动持仓，请先在今日审股卡片「记一笔」或持仓页登记。", "items": []}

    positions = [dict(r) for r in rows]
    if len(positions) > 10:
        positions = positions[:10]

    total_mv = sum(
        (float(p.get("cost") or 0)) * float(p.get("volume") or 0) for p in positions
    )

    results = []

    def _one(pos: dict) -> dict:
        symbol = pos["symbol"]
        fallback_reason = None
        try:
            ctx = _build_context(symbol)
        except Exception as e:
            return {"symbol": symbol, "name": pos.get("name"), "error": f"数据准备失败: {e}"}
        try:
            result = chat_json(
                user.id,
                system_prompt=_POSITION_SYSTEM_PROMPT,
                user_prompt=_build_position_user_prompt(symbol, ctx, pos, total_mv),
                temperature=0.3,
                caller="持仓评估",
            )
        except (LLMError, Exception) as e:
            fallback_reason = str(e)
        normalized = _fallback_position_advice(ctx, pos, fallback_reason) if fallback_reason else \
            _normalize_position_advice(result, ctx, pos)
        return {
            "symbol": symbol,
            "name": pos.get("name"),
            "volume": pos.get("volume"),
            "cost": pos.get("cost"),
            "current_price": ctx["close"],
            "weight_pct": round((float(pos.get("cost") or 0) * float(pos.get("volume") or 0) / total_mv * 100)
                                if total_mv > 0 else 0, 1),
            "context_snapshot": {
                "close": ctx["close"],
                "trend": ctx["trend"],
                "tech_score": ctx.get("tech_score"),
                "news_score": ctx["news"].get("score"),
                "fund_score": ctx["fundamental"].get("score"),
                "industry": ctx["fundamental"].get("industry"),
            },
            **normalized,
        }

    with ThreadPoolExecutor(max_workers=3) as ex:
        futs = {ex.submit(_one, p): p for p in positions}
        for fut in as_completed(futs):
            try:
                results.append(fut.result())
            except Exception as e:
                results.append({"symbol": futs[fut]["symbol"], "error": str(e)})

    action_order = {"clear": 0, "reduce": 1, "hold": 2}
    results.sort(key=lambda x: (action_order.get(x.get("action", "hold"), 2), -x.get("confidence", 0)))
    action_counts = {"hold": 0, "reduce": 0, "clear": 0}
    for r in results:
        if r.get("action") in action_counts:
            action_counts[r["action"]] += 1

    return {
        "configured": True,
        "items": results,
        "total": len(results),
        "action_counts": action_counts,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
