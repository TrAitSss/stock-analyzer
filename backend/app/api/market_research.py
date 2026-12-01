"""开市前 AI 审股 API - 全局共享（所有登录用户可读）"""
import json
from datetime import timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query

from app.auth import CurrentUser, get_current_user, require_admin
from app.db import get_conn
from app.services.market_research import beijing_now, today as beijing_today
from app.services.player_view import views_for

router = APIRouter(prefix="/api/market-research", tags=["market-research"])

VERDICT_CN = {"BUY": "建议关注", "HOLD": "持有观望", "SELL": "注意风险"}


def _parse_list(s):
    if not s:
        return []
    try:
        v = json.loads(s)
        return v if isinstance(v, list) else [str(v)]
    except Exception:
        return []


def _build_buy_plan(verdict, confidence, target_price, stop_loss, close) -> str:
    """购买方案（Phase3，规则模板生成，零 LLM 成本）。

    按 verdict + 置信度给可执行的买入/观望/回避方案；结合目标价/止损价给出空间。
    """
    v = (verdict or "").upper()
    conf = confidence if isinstance(confidence, (int, float)) else 50
    if v == "SELL":
        plan = "回避为主：未持仓不参与；已持仓者按止损纪律执行，反弹减仓。"
    elif v == "HOLD":
        plan = "观望为主：暂不追入，等待回踩企稳后再评估；若放量突破前高可转为关注。"
    else:  # BUY
        # 2026-09-21：这里的分档是「当天全部 BUY **合计**投入多少」，与买入指引里的
        # 「**本股**仓位上限 n%」是两个维度 → 文案显式写出「合计」，避免家人看到两个数字以为是矛盾
        if conf >= 70:
            plan = "可分批建仓（合计≤3成仓）：开盘轻仓试探，回踩企稳后加仓至计划仓位。"
        elif conf >= 55:
            plan = "轻仓试探（合计1-2成）：开盘小仓位介入，回踩支撑确认后再逐步加仓。"
        else:
            plan = "谨慎参与（合计≤1成）：信号偏弱，回踩支撑企稳再考虑，不追高。"
        if target_price and close:
            plan += f" 上行目标 ¥{target_price}（{(target_price / close - 1) * 100:+.1f}%）。"
    if stop_loss and close and v != "SELL":
        plan += f" 止损 ¥{stop_loss}（{(stop_loss / close - 1) * 100:.1f}%），破位离场。"
    return plan


def _row_to_item(r) -> dict:
    item = {
        "symbol": r["symbol"],
        "name": r["name"],
        "verdict": r["verdict"],
        "verdict_cn": VERDICT_CN.get(r["verdict"], "观望"),
        "confidence": r["confidence"],
        "target_price": r["target_price"],
        "stop_loss": r["stop_loss"],
        "reasoning": r["reasoning"],
        "risk_factors": _parse_list(r["risk_factors"]),
        "catalysts": _parse_list(r["catalysts"]),
        "action_advice": r["action_advice"],
        "close": r["close"],
        "pct_change": r["pct_change"],
        "screen_score": r["screen_score"],
        "ai_ok": bool(r["ai_ok"]),
        "generated_at": r["generated_at"],
    }
    # 购买方案（Phase3，规则模板）
    item["buy_plan"] = _build_buy_plan(
        item["verdict"], item["confidence"], item["target_price"], item["stop_loss"], item["close"])
    # 推荐战绩跟踪（Phase1）：兼容旧列缺失
    for k in ("fwd_1d", "fwd_5d", "fwd_20d", "vs_benchmark", "hit"):
        try:
            item[k] = r[k]
        except Exception:
            item[k] = None
    # 买入指引（2026-09-21）：买入价格区间 + 单只仓位上限（原只在内存里算完被丢，家人失去该信息）
    for k in ("price_low", "price_high", "position_pct"):
        try:
            item[k] = r[k]
        except Exception:
            item[k] = None
    return item


@router.get("/today")
def get_today(user: CurrentUser = Depends(get_current_user)):
    """今日开市前 AI 审股（全局共享，所有登录用户可读）。"""
    date = beijing_today()  # 与服务层落库 key 一致（服务器可能在 UTC，本地日期会晚 8 小时）
    conn = get_conn()
    try:
        status = conn.execute(
            "SELECT status, started_at, finished_at, errors, generated_at "
            "FROM market_research_status WHERE date=?", (date,)
        ).fetchone()
        rows = conn.execute(
            "SELECT * FROM market_research_daily WHERE date=? ORDER BY screen_score DESC",
            (date,),
        ).fetchall()
        # 选手规则复核（2026-11-18）：审股池与综合分 Top10 是两套口径，
        # 这里只给「按选手规则会不会买」的机械结论，不并排展示综合分排名数字。
        player_view = views_for(conn, date, [
            {"symbol": r["symbol"], "verdict": r["verdict"]} for r in rows])
    finally:
        conn.close()

    items = [_row_to_item(r) for r in rows]
    for it in items:
        it["players"] = player_view["items"].get(it["symbol"])
    return {
        "date": date,
        "status": status["status"] if status else "none",
        "started_at": status["started_at"] if status else None,
        "finished_at": status["finished_at"] if status else None,
        "errors": status["errors"] if status else None,
        "items": items,
        "count": len(rows),
        "player_view": {"gate": player_view["gate"],
                        "top10": player_view["top10"]},
    }


@router.get("/history")
def get_history(
    days: int = Query(5, ge=1, le=30),
    user: CurrentUser = Depends(get_current_user),
):
    """历史多日审股（供后续「昨日验证」闭环使用）。"""
    start = (beijing_now() - timedelta(days=days)).strftime("%Y-%m-%d")
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT * FROM market_research_daily WHERE date >= ? "
            "ORDER BY date DESC, screen_score DESC",
            (start,),
        ).fetchall()
    finally:
        conn.close()
    groups: dict[str, list] = {}
    for r in rows:
        groups.setdefault(r["date"], []).append(_row_to_item(r))
    return {
        "days": [{"date": d, "items": groups[d]} for d in sorted(groups, reverse=True)],
        "total": len(rows),
    }


@router.get("/stats")
def track_stats(
    days: int = Query(30, ge=1, le=90),
    user: CurrentUser = Depends(get_current_user),
):
    """推荐战绩（Phase1）：近 N 天各 verdict 的命中率 + 平均前向收益 + 沪深300 超额。

    让「每天推的股票后来表现如何」可见——用数据回答"推荐到底靠不靠谱"。
    2026-09-20 修复：原实现把 BUY/HOLD/SELL 的**原样收益**混在一起求平均（`avg_vs_benchmark`
    等），而 SELL 只有下跌才算对、HOLD 本无方向 → 首页把这个混合值当「5 日超额(沪深300)」
    红字展示。线上实测：BUY 为 +1.713%，混合后变成 −0.949%，会让人误判系统跑输基准。
    现改为按 verdict 分开返回，不再输出混合数（口径见 by_verdict）。
    """
    start = (beijing_now() - timedelta(days=days)).strftime("%Y-%m-%d")
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT date, verdict, fwd_1d, fwd_5d, fwd_20d, vs_benchmark, hit "
            "FROM market_research_daily WHERE date >= ? AND ai_ok = 1",
            (start,),
        ).fetchall()
    finally:
        conn.close()
    rows = [dict(r) for r in rows]

    def _avg(xs):
        return round(sum(xs) / len(xs), 2) if xs else None

    hit_rows = [r for r in rows if r["hit"] is not None]
    n_hits = sum(1 for r in hit_rows if r["hit"])

    def _vstat(v: str) -> dict:
        """单个 verdict 的战绩。收益/超额只在该 verdict 内部平均——不再跨方向混算。"""
        vr = [r for r in rows if (r["verdict"] or "").upper() == v]
        vh = [x for x in vr if x["hit"] is not None]
        nh = sum(1 for x in vh if x["hit"])
        return {
            "count": len(vr),
            "judged": len(vh),
            "hits": nh,
            "hit_rate": round(nh / len(vh) * 100, 1) if vh else None,
            "avg_fwd_5d": _avg([x["fwd_5d"] for x in vr if x["fwd_5d"] is not None]),
            "avg_vs_benchmark": _avg([x["vs_benchmark"] for x in vr if x["vs_benchmark"] is not None]),
        }

    # 近 7 天每日战绩（供前端小表）：**只看 BUY**——这是家人真正照着买的那一档，
    # 混入 HOLD/SELL 会让「近 7 日表现」既不是推荐战绩、也不是方向准确率。
    daily: dict[str, list] = {}
    for r in rows:
        daily.setdefault(r["date"], []).append(r)
    last7 = []
    for d in sorted(daily, reverse=True)[:7]:
        db_ = [x for x in daily[d] if (x["verdict"] or "").upper() == "BUY"]
        dh = [x for x in db_ if x["hit"] is not None]
        df5 = [x for x in db_ if x["fwd_5d"] is not None]
        last7.append({
            "date": d,
            "count": len(db_),
            "hits": sum(1 for x in dh if x["hit"]),
            "judged": len(dh),
            "avg_5d": _avg([x["fwd_5d"] for x in df5]),
        })

    return {
        "days": days,
        "total": len(rows),
        "judged": len(hit_rows),
        "hits": n_hits,
        "hit_rate": round(n_hits / len(hit_rows) * 100, 1) if hit_rows else None,
        "by_verdict": {v: _vstat(v) for v in ("BUY", "HOLD", "SELL")},
        "last7": last7,
    }


@router.get("/prev-review")
def prev_review(user: CurrentUser = Depends(get_current_user)):
    """昨日推荐回顾（Phase3）：假设按昨日推荐价买入，今日收盘收益多少。

    用户口径：昨日推荐 → 今日收益 = fwd_1d（推荐日收盘买入，下一交易日收盘卖出）。
    fwd_1d 由 17:00 回填任务计算；盘中访问显示待收盘更新。HOLD 不参与命中统计。
    """
    today = beijing_today()
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT MAX(date) AS d FROM market_research_daily WHERE date < ?",
            (today,)).fetchone()
        prev = row["d"]
        if not prev:
            return {"date": None, "items": [], "summary": None}
        rows = conn.execute(
            "SELECT symbol, name, verdict, close, fwd_1d, hit, screen_score "
            "FROM market_research_daily WHERE date = ? ORDER BY screen_score DESC",
            (prev,)).fetchall()
    finally:
        conn.close()
    if not rows:
        return {"date": prev, "items": [], "summary": None}

    items = []
    rets, hits_1d = [], []
    for r in rows:
        p = dict(r)
        p["verdict_cn"] = VERDICT_CN.get(p["verdict"], "观望")
        # 1 日方向命中（用户口径：BUY 昨日买入今日涨 / SELL 今日跌）；HOLD 不判定
        p["hit_1d"] = None
        if p["fwd_1d"] is not None:
            v = (p["verdict"] or "").upper()
            if v == "BUY":
                p["hit_1d"] = 1 if p["fwd_1d"] > 0 else 0
            elif v == "SELL":
                p["hit_1d"] = 1 if p["fwd_1d"] < 0 else 0
            rets.append(p["fwd_1d"])
            if p["hit_1d"] is not None:
                hits_1d.append(p["hit_1d"])
        items.append(p)

    if not rets:
        # 已回填但都无数据（如停牌）或盘中未回填
        return {"date": prev, "today": today, "count": len(rows),
                "judged": 0, "items": items, "summary": None}

    avg_ret = round(sum(rets) / len(rets), 2)
    up = sum(1 for x in rets if x > 0)
    down = sum(1 for x in rets if x < 0)

    # 沪深300 同期 1 日超额（昨日收盘 → 今日收盘），数据不足时 None（等收盘入库）
    bench_1d = None
    try:
        from app.services.recommend_track import _bench_ret, _load_bench
        bench_1d = _bench_ret(_load_bench(), prev, today)
        if bench_1d is not None:
            bench_1d = round(bench_1d, 2)
    except Exception:
        bench_1d = None

    summary = {
        "avg_ret_1d": avg_ret,
        "up": up,
        "down": down,
        "judged": len(rets),
        "hit_1d": sum(hits_1d),
        "hit_1d_judged": len(hits_1d),
        "bench_1d": bench_1d,
        "avg_vs_bench": round(avg_ret - bench_1d, 2) if bench_1d is not None else None,
    }
    return {"date": prev, "today": today, "count": len(rows),
            "judged": len(rets), "items": items, "summary": summary}


@router.post("/generate")
def generate(
    background_tasks: BackgroundTasks,
    force: bool = Query(False, description="强制重新生成（默认 False：空参会走交易日/已生成保护）"),
    admin: CurrentUser = Depends(require_admin),
):
    """手动触发/补跑开市前 AI 审股（仅管理员）。后台异步执行，立即返回。"""
    from app.services.market_research import run_premarket
    background_tasks.add_task(run_premarket, force)
    return {"ok": True, "triggered": True}
