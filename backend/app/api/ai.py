"""AI 综合研判 API - 调用 DeepSeek 对个股做 LLM 多维度研判

复用 recommend.py 已组装的技术面/新闻面/基本面数据，拼接为结构化 prompt，
要求模型输出严格 JSON：{verdict, target_price, stop_loss, reasoning, risk_factors, ...}
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.auth import CurrentUser, get_current_user
from app.core.limiter import limiter
from app.data.akshare_loader import get_stock_daily
from app.db import get_conn
from app.services.info_edge import get_lhb_detail, get_restricted_release
from app.services.llm import (
    chat_json, is_configured, resolve_llm_user_id, get_config_info, save_config,
    test_connection, LLMError,
    list_presets, ensure_default_preset, upsert_preset, delete_preset,
    activate_preset, test_config_direct, test_preset as llm_test_preset,
    get_preset_api_key, get_active_api_key,
)

router = APIRouter(prefix="/api/ai", tags=["ai"])


@router.get("/research")
@limiter.limit("10/minute")
def ai_research(
    request: Request,
    symbol: str = Query(..., description="股票代码，如 000001"),
    user: CurrentUser = Depends(get_current_user),
):
    """LLM 综合研判：技术面 + 新闻面 + 基本面 → 结构化结论"""
    # 家人未配置 key 时 fallback 到 admin(user1) 的 key（只读复用）
    llm_uid = resolve_llm_user_id(user.id)
    if llm_uid is None:
        return {
            "symbol": symbol,
            "configured": False,
            "error": "未配置 API Key，无法调用 AI 研判",
        }

    # === 1. 组装上下文数据（复用 recommend.py 的内部函数，避免重复实现）===
    try:
        context = _build_context(symbol)
    except Exception as e:
        return {"symbol": symbol, "configured": True, "error": f"数据准备失败: {e}"}

    # === 2. 调用 LLM ===
    try:
        result = chat_json(
            llm_uid,
            system_prompt=_SYSTEM_PROMPT,
            user_prompt=_build_user_prompt(symbol, context),
            temperature=0.3,
            caller="研判",
        )
    except LLMError as e:
        return {"symbol": symbol, "configured": True, "error": str(e), "stage": "llm_call"}

    # === 3. 规范化输出（兜底字段）===
    normalized = _normalize_result(result, context)
    edge = context.get("info_edge") or {}
    response = {
        "symbol": symbol,
        "configured": True,
        "model": "deepseek-chat",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "context_snapshot": {
            "close": context["close"],
            "pct_change": context["pct_change"],
            "trend": context["trend"],
            "tech_score": context.get("tech_score"),
            "news_score": context["news"].get("score"),
            "fund_score": context["fundamental"].get("score"),
            "info_edge": {
                "lhb_count": len(edge.get("lhb_hits") or []),
                "restricted_count": len(edge.get("restricted_hits") or []),
                "errors": edge.get("errors") or [],
            },
        },
        **normalized,
    }

    # === 4. 持久化到 per-user 研判历史（仅成功时） ===
    try:
        _save_history(user.id, symbol, normalized, response)
    except Exception:
        # 历史写入失败不阻断返回结果
        pass

    # === 5. 自我学习：AI 研判结论落库（参与全站经验统计） ===
    from app.services.learning import record_prediction
    ai_verdict = (normalized.get("verdict") or "HOLD").upper()
    ai_score = normalized.get("score")
    ai_conf = normalized.get("confidence")
    record_prediction(
        user.id, symbol, "ai",
        {"BUY": "UP", "SELL": "DOWN"}.get(ai_verdict, "HOLD"),
        score=ai_score if ai_score is not None else ai_conf,
        confidence=ai_conf,
        entry_close=context.get("close"),
        insight_ids=[i["id"] for i in (context.get("experience_insights") or [])
                     if i.get("id") is not None],
    )

    return response


@router.get("/status")
def ai_status(user: CurrentUser = Depends(get_current_user)):
    """前端探测 AI 模块是否可用（不调用 LLM）"""
    return {"configured": is_configured(user.id), "model": get_config_info(user.id)["model"]}


# ============================================================
# 研判历史（per-user）
# ============================================================

def _save_history(user_id: int, symbol: str, normalized: dict, full_response: dict) -> None:
    """把成功研判结果写入 ai_research_history 表。"""
    conn = get_conn()
    try:
        conn.execute(
            "INSERT INTO ai_research_history (user_id, symbol, verdict, confidence, result_json) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                user_id,
                symbol,
                normalized.get("verdict"),
                normalized.get("confidence"),
                json.dumps(full_response, ensure_ascii=False, default=str),
            ),
        )
        conn.commit()
    finally:
        conn.close()


@router.get("/history")
def list_history(
    symbol: str | None = Query(None, description="可选：按股票代码过滤"),
    limit: int = Query(50, ge=1, le=200),
    user: CurrentUser = Depends(get_current_user),
):
    """返回当前用户的研判历史列表（含摘要字段，供前端按日期分组展示）"""
    conn = get_conn()
    try:
        if symbol:
            rows = conn.execute(
                "SELECT id, symbol, verdict, confidence, created_at, result_json "
                "FROM ai_research_history WHERE user_id = ? AND symbol = ? "
                "ORDER BY created_at DESC LIMIT ?",
                (user.id, symbol, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, symbol, verdict, confidence, created_at, result_json "
                "FROM ai_research_history WHERE user_id = ? "
                "ORDER BY created_at DESC LIMIT ?",
                (user.id, limit),
            ).fetchall()
        items: list[dict] = []
        for r in rows:
            d = {
                "id": r["id"],
                "symbol": r["symbol"],
                "verdict": r["verdict"],
                "confidence": r["confidence"],
                "created_at": r["created_at"],
            }
            # 从 result_json 提取摘要字段，供列表直接展示（解析失败不影响列表）
            try:
                res = json.loads(r["result_json"]) if r["result_json"] else {}
                reasoning = res.get("reasoning") or ""
                d["reasoning"] = reasoning
                d["reasoning_summary"] = reasoning[:140] + ("…" if len(reasoning) > 140 else "")
                d["action_advice"] = res.get("action_advice") or ""
                d["target_price"] = res.get("target_price")
                d["stop_loss"] = res.get("stop_loss")
                d["time_horizon"] = res.get("time_horizon") or ""
                d["risk_factors"] = _as_str_list(res.get("risk_factors"))
                d["catalysts"] = _as_str_list(res.get("catalysts"))
                d["upside_pct"] = res.get("upside_pct")
                d["downside_pct"] = res.get("downside_pct")
                d["generated_at"] = res.get("generated_at") or r["created_at"]
            except Exception:
                d["reasoning"] = ""
                d["reasoning_summary"] = ""
                d["action_advice"] = ""
                d["target_price"] = None
                d["stop_loss"] = None
                d["time_horizon"] = ""
                d["risk_factors"] = []
                d["catalysts"] = []
                d["upside_pct"] = None
                d["downside_pct"] = None
                d["generated_at"] = r["created_at"]
            items.append(d)
        return {"items": items, "total": len(items)}
    finally:
        conn.close()


@router.get("/history/{history_id}")
def get_history_detail(history_id: int, user: CurrentUser = Depends(get_current_user)):
    """返回某条研判历史的完整结果（含 result_json）"""
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT id, symbol, verdict, confidence, result_json, created_at "
            "FROM ai_research_history WHERE id = ? AND user_id = ?",
            (history_id, user.id),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        raise HTTPException(404, "历史记录不存在")
    item = dict(row)
    try:
        item["result"] = json.loads(item.pop("result_json"))
    except (json.JSONDecodeError, TypeError):
        item["result"] = None
    return item


@router.delete("/history/{history_id}")
def delete_history(history_id: int, user: CurrentUser = Depends(get_current_user)):
    """删除某条研判历史（仅限本人）"""
    conn = get_conn()
    try:
        cur = conn.execute(
            "DELETE FROM ai_research_history WHERE id = ? AND user_id = ?",
            (history_id, user.id),
        )
        conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(404, "历史记录不存在")
    finally:
        conn.close()
    return {"ok": True, "id": history_id}


# ============================================================
# LLM 配置管理（per-user，网页设置页用）
# ============================================================

class LLMConfigRequest(BaseModel):
    """LLM 配置请求体。api_key 留空 = 保留原 Key，只更新 BaseURL/Model（2026-09-01 修复）。"""
    api_key: str = Field("", description="API Key（如 sk-xxx；留空保留原 Key）")
    base_url: str = Field("https://api.deepseek.com/v1", description="API Base URL")
    model: str = Field("deepseek-chat", description="模型名")


@router.get("/config")
def get_llm_config(user: CurrentUser = Depends(get_current_user)):
    """返回当前用户的 LLM 配置（API Key 脱敏）"""
    return get_config_info(user.id)


@router.post("/config")
def set_llm_config(req: LLMConfigRequest, user: CurrentUser = Depends(get_current_user)):
    """更新当前用户的 LLM 配置（加密存储，热生效无需重启）。

    2026-09-01 修复：api_key 为空 = 保留原 Key（仅更新 BaseURL/Model），
    与设置页「留空不变」文案对齐（save_config 已支持）。
    """
    try:
        save_config(user.id, req.api_key, req.base_url, req.model)
        return {
            "ok": True,
            **get_config_info(user.id),
        }
    except LLMError as e:
        raise HTTPException(500, f"保存配置失败: {e}")
    except Exception as e:
        raise HTTPException(500, f"保存配置失败: {e}")


@router.post("/test")
@limiter.limit("5/minute")
def test_llm(request: Request, user: CurrentUser = Depends(get_current_user)):
    """测试当前用户的 LLM 配置是否能调通（发最小请求）"""
    return test_connection(user.id)


# ============================================================
# 多套模型渠道（保存 / 切换 / 测试 / 同步服务器）
# ============================================================

class PresetRequest(BaseModel):
    """新建或更新一个渠道。id 为空 = 新建；api_key 留空 = 保留原 Key。"""
    id: int | None = None
    name: str = Field(..., min_length=1, max_length=40)
    provider: str = Field("custom", max_length=40)
    base_url: str = Field(..., min_length=1, max_length=300)
    model: str = Field(..., min_length=1, max_length=120)
    api_key: str = Field("", max_length=500)


class PresetTestRequest(BaseModel):
    """测试尚未保存的表单配置；api_key 留空时按 id 取渠道 Key，再回退到当前配置。"""
    id: int | None = None
    api_key: str = Field("", max_length=500)
    base_url: str = Field(..., min_length=1, max_length=300)
    model: str = Field(..., min_length=1, max_length=120)


class ActivatePresetRequest(BaseModel):
    apply_global: bool = Field(False, description="同时写入服务器后台（admin/user1）")


@router.get("/presets")
def get_llm_presets(user: CurrentUser = Depends(get_current_user)):
    """列出我的渠道；首次访问把已有配置落成默认渠道。"""
    return {
        "items": ensure_default_preset(user.id),
        "config": get_config_info(user.id),
        "is_admin": user.is_admin,
        "server_user_id": 1,
    }


@router.post("/presets")
def save_llm_preset(req: PresetRequest, user: CurrentUser = Depends(get_current_user)):
    """新建 / 更新渠道；改的是生效渠道时立即热同步到当前配置。"""
    try:
        pid = upsert_preset(
            user.id, req.id, req.name, req.provider,
            req.base_url, req.model, req.api_key,
        )
        return {
            "ok": True,
            "id": pid,
            "items": list_presets(user.id),
            "config": get_config_info(user.id),
        }
    except LLMError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(500, f"保存渠道失败: {e}")


@router.delete("/presets/{preset_id}")
def remove_llm_preset(preset_id: int, user: CurrentUser = Depends(get_current_user)):
    """删除渠道；若它是生效渠道，只解除绑定、保留当前 Key。"""
    try:
        delete_preset(user.id, preset_id)
        return {
            "ok": True,
            "items": list_presets(user.id),
            "config": get_config_info(user.id),
        }
    except LLMError as e:
        raise HTTPException(404, str(e))
    except Exception as e:
        raise HTTPException(500, f"删除渠道失败: {e}")


@router.post("/presets/{preset_id}/activate")
def activate_llm_preset(
    preset_id: int,
    req: ActivatePresetRequest | None = None,
    user: CurrentUser = Depends(get_current_user),
):
    """一键启用渠道（热生效）；管理员可同步到 user1（服务器定时任务）。"""
    apply_global = bool(req.apply_global) if req else False
    if apply_global and not user.is_admin:
        raise HTTPException(403, "只有管理员可以同步到服务器后台")
    try:
        result = activate_preset(user.id, preset_id, apply_global)
        return {
            **result,
            "items": list_presets(user.id),
            "config": get_config_info(user.id),
        }
    except LLMError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(500, f"启用渠道失败: {e}")


@router.post("/presets/{preset_id}/test")
@limiter.limit("5/minute")
def test_llm_preset(
    request: Request,
    preset_id: int,
    user: CurrentUser = Depends(get_current_user),
):
    """测试某个已保存渠道，不切换。"""
    return llm_test_preset(user.id, preset_id)


@router.post("/test-config")
@limiter.limit("5/minute")
def test_llm_config(
    request: Request,
    req: PresetTestRequest,
    user: CurrentUser = Depends(get_current_user),
):
    """测试表单里的配置（未保存也能先验证）。"""
    key = (req.api_key or "").strip()
    if not key and req.id:
        key = get_preset_api_key(user.id, req.id)
    if not key:
        key = get_active_api_key(user.id)
    return test_config_direct(key, req.base_url, req.model)


# ============================================================
# Prompt 与数据组装
# ============================================================

_SYSTEM_PROMPT = """你是一位严谨的 A 股投资分析师，需要基于技术面、新闻情绪、基本面、信息差（资金面/龙虎榜/限售解禁）四维度对个股做综合研判。

【输出要求】
1. 严格输出 JSON，不带任何解释性文字、不使用 markdown 代码块包裹
2. 字段固定如下：
{
  "verdict": "BUY" | "HOLD" | "SELL",
  "confidence": 0~100 的整数,
  "target_price": 数字,           // 1-3 个月目标价（人民币元）
  "stop_loss": 数字,              // 止损价（人民币元）
  "time_horizon": "1周" | "2周" | "1月" | "3月",
  "reasoning": "200~400 字的中文分析，需引用具体数据（如 PE/ROE/MACD/新闻关键词/龙虎榜净买额/解禁市值）",
  "risk_factors": ["风险1", "风险2", "风险3"],
  "catalysts": ["催化剂1", "催化剂2"],
  "action_advice": "1 句话操作建议"
}

【判断原则】
- BUY: 综合评分≥65 且技术面/新闻面/基本面/信息差至少两项偏多
- SELL: 综合评分≤45 或出现重大风险（如业绩暴雷、跌破关键支撑、龙虎榜机构净卖出、近期大额解禁抛压）
- HOLD: 多空交织或方向不明
- target_price / stop_loss 必须基于当前价合理推算（如阻力位附近设目标，支撑位下方设止损），不得脱离行情
- reasoning 必须引用上下文中给出的具体数字，避免空泛
- 信息差权重：龙虎榜机构净买入为正向催化；龙虎榜净卖出/游资出货为负向风险；30天内大额解禁（占流通>10%）为重要负向风险；90天内解禁需谨慎
- 不夸大、不臆测，数据不足时降低 confidence 并在 reasoning 中说明"""


def _build_context(symbol: str) -> dict:
    """组装 LLM 上下文数据（复用 recommend.py 内部函数）"""
    from app.api.recommend import (
        _analyze_technical,
        _fetch_news_sentiment,
        _fetch_fundamental_score,
    )

    end = datetime.now().strftime("%Y-%m-%d")
    start = (datetime.now() - timedelta(days=180)).strftime("%Y-%m-%d")
    df = get_stock_daily(symbol, start, end)
    if df.empty or len(df) < 30:
        raise ValueError(f"无法获取 {symbol} 的足够数据（仅 {len(df)} 条）")

    latest = df.iloc[-1]
    prev = df.iloc[-2] if len(df) > 1 else latest
    close = float(latest["close"])
    prev_close = float(prev["close"])
    pct = (close - prev_close) / prev_close * 100

    # 新鲜度守卫（2026-10-17 ADR-078 P0-6，蜂群数据官 F2）：新浪个股日线源死后，
    # stale parquet 缓存兜底成为主路径（实测 588/1240 个缓存 >30 天未刷新），
    # 诊股曾把两个月前的行情当"今天"。这里算出数据滞后天数置入 ctx，
    # 超阈值时在 prompt 显式标注——让 LLM 与使用者都知道结论的时效边界。
    try:
        _latest_d = datetime.strptime(str(latest["date"])[:10], "%Y-%m-%d").date()
        stale_days = (datetime.now().date() - _latest_d).days
    except Exception:
        stale_days = None

    # 市场环境
    ma5 = float(df["close"].rolling(5).mean().iloc[-1])
    ma20 = float(df["close"].rolling(20).mean().iloc[-1])
    ma60 = df["close"].rolling(60).mean().iloc[-1] if len(df) >= 60 else None
    if close > ma5 > ma20:
        trend = "上升趋势"
        regime = "trend_up"
    elif close < ma5 < ma20:
        trend = "下降趋势"
        regime = "trend_down"
    else:
        trend = "震荡整理"
        regime = "range"

    tech = _analyze_technical(df, regime)
    news = _fetch_news_sentiment(symbol)
    fund = _fetch_fundamental_score(symbol)
    info_edge = _fetch_info_edge(symbol)

    recent_60 = df.tail(60)
    support = float(recent_60["low"].min())
    resistance = float(recent_60["high"].max())

    # 近 10 日收盘序列（让 LLM 感知走势形状）
    last10 = df.tail(10)[["date", "close", "volume"]].to_dict(orient="records")

    # 注意：先组装进局部变量 ctx，注入经验洞察后再统一 return。
    # （曾因直接 return {...} 导致下方经验注入代码不可达——蒸馏闭环从未生效，2026-09-01 全线审查修复）
    ctx = {
        "symbol": symbol,
        "date": str(latest["date"]),
        "data_stale_days": stale_days,
        "close": round(close, 2),
        "pct_change": round(pct, 2),
        "ma5": round(ma5, 2),
        "ma20": round(ma20, 2),
        "ma60": round(float(ma60), 2) if ma60 is not None and pd.notna(ma60) else None,
        "trend": trend,
        "regime": regime,
        "support": round(support, 2),
        "resistance": round(resistance, 2),
        "last_10_days": [
            {"date": str(r["date"]), "close": round(float(r["close"]), 2), "volume": int(r["volume"])}
            for r in last10
        ],
        "tech_score": tech["tech_score"],
        "tech_votes": {"buy": tech["vote_buy"], "sell": tech["vote_sell"], "hold": tech["vote_hold"]},
        "tech_signals": [
            {"name": s["name"], "action": s["action"], "detail": s["detail"]}
            for s in tech["signals"]
        ],
        "news": {
            "score": news.get("score"),
            "label": news.get("label"),
            "stats": news.get("stats", {}),
            "top_news": (news.get("news") or [])[:5],
        },
        "fundamental": {
            "score": fund.get("score"),
            "grade": fund.get("grade"),
            "industry": fund.get("industry"),
            "roe": fund.get("roe"),
            "revenue_growth": fund.get("revenue_growth"),
            "profit_growth": fund.get("profit_growth"),
            "debt_ratio": fund.get("debt_ratio"),
            "pe": fund.get("pe"),
            "pb": fund.get("pb"),
            "detail": fund.get("detail"),
        },
        "info_edge": info_edge,
    }
    # P2 经验蒸馏闭环：检索当前市场状态下有效的经验洞察，注入研判 prompt
    # （FinMem/FactorMiner 式经验复用；无洞察时为空列表，不占 prompt 篇幅）
    # 检索键必须用市场 regime 而非上方个股 regime——蒸馏侧按 get_market_regime()
    # 落库，用个股 trend 检索会永远只命中 'all' 兜底洞察（review r1 f6）
    try:
        from app.services.market_scanner import retrieve_insights
        from app.services.learning import get_market_regime
        ctx["experience_insights"] = retrieve_insights(get_market_regime())
    except Exception:
        ctx["experience_insights"] = []
    # E2 实证注入：当前 regime 的源权重 / 各源加权命中率 / 有效与失效因子 IC。
    # 让诊股 LLM 看到系统自身的实证校准（与 P0 五源调权同源数据，非另起炉灶）
    try:
        from app.services.learning import (
            get_effective_weights, _source_hit_rates)
        from app.services.market_scanner import get_factor_ic_summary
        mkt_regime = get_market_regime()
        weights = get_effective_weights(mkt_regime)
        rates = _source_hit_rates(days=30, regime=mkt_regime)
        src_rates = {s: v for s, v in rates.items() if v.get("n_eff")}
        ic = get_factor_ic_summary()
        from app.services.weekday_effect import weekday_prompt_line
        from app.services.dca_advisor import dca_prompt_line
        ctx["empirical_evidence"] = {
            "market_regime": mkt_regime,
            "source_weights": weights,
            "source_rates": src_rates,
            "top_factors": [x for x in ic if x.get("effective") is True][:3],
            "failed_factors": [x for x in ic if x.get("effective") is False][:2],
            "weekday_line": weekday_prompt_line(),
            "dca_line": dca_prompt_line(),
        }
    except Exception:
        ctx["empirical_evidence"] = None
    return ctx


def _fetch_info_edge(symbol: str) -> dict:
    """拉取个股信息差数据：龙虎榜命中 + 限售解禁命中

    供 AI 研判 prompt 使用。任一数据源失败不阻断研判。
    """
    result = {
        "lhb_hits": [],
        "restricted_hits": [],
        "errors": [],
    }
    try:
        df = get_lhb_detail(days_back=60)
        if df is not None and not df.empty:
            hits = df[df["code"] == symbol].sort_values("date", ascending=False).head(3)
            for _, r in hits.iterrows():
                result["lhb_hits"].append({
                    "date": r.get("date"),
                    "interpretation": r.get("interpretation"),
                    "net_buy_yi": _safe_div(r.get("net_buy"), 1e8),
                    "pct_change": _safe_round(r.get("pct_change")),
                    "after_1d": _safe_round(r.get("after_1d")),
                    "after_5d": _safe_round(r.get("after_5d")),
                    "reason": r.get("reason"),
                })
    except Exception as e:
        result["errors"].append(f"龙虎榜: {e}")

    try:
        df = get_restricted_release(forward_days=180)
        if df is not None and not df.empty:
            hits = df[df["code"] == symbol].sort_values("release_date", ascending=True).head(3)
            for _, r in hits.iterrows():
                release_date = r.get("release_date")
                days_to = _days_until(release_date)
                result["restricted_hits"].append({
                    "release_date": release_date,
                    "days_to_release": days_to,
                    "share_type": r.get("share_type"),
                    "actual_value_yi": _safe_div(r.get("actual_value"), 1e8),
                    "ratio_to_float": _safe_round(r.get("ratio_to_float"), 4),
                    "pre_20d_pct": _safe_round(r.get("pre_20d_pct")),
                    "after_20d_pct": _safe_round(r.get("after_20d_pct")),
                })
    except Exception as e:
        result["errors"].append(f"解禁: {e}")

    return result


def _safe_round(value, ndigits=2):
    if value is None:
        return None
    try:
        v = float(value)
        if v != v:  # NaN
            return None
        return round(v, ndigits)
    except (TypeError, ValueError):
        return None


def _safe_div(value, divisor):
    if value is None:
        return None
    try:
        v = float(value)
        if v != v:
            return None
        return round(v / divisor, 2)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _days_until(date_str) -> int | None:
    if not date_str:
        return None
    try:
        target = datetime.strptime(str(date_str), "%Y-%m-%d")
        return (target - datetime.now()).days
    except (ValueError, TypeError):
        return None


def _build_user_prompt(symbol: str, ctx: dict) -> str:
    """构造用户提示词：把所有上下文以紧凑结构化文本喂给模型"""
    news = ctx["news"]
    fund = ctx["fundamental"]
    edge = ctx.get("info_edge") or {"lhb_hits": [], "restricted_hits": [], "errors": []}
    # 数据滞后标注（2026-10-17 ADR-078 P0-6）：滞后的行情不再被当作"今天"静默使用
    _ds = ctx.get("data_stale_days")
    _stale_note = (f"   ⚠️ 数据滞后 {_ds} 天（非最新交易日行情，请对结论时效保持警惕）"
                   if isinstance(_ds, int) and _ds > 3 else "")

    news_brief = "无新闻数据"
    if news.get("top_news"):
        items = []
        for n in news["top_news"][:5]:
            items.append(f"  - [{n.get('label','中性')}] {n.get('title','')}（{n.get('time','')}）")
        news_brief = "\n".join(items)

    fund_brief = (
        f"评分 {fund.get('score')}/100（{fund.get('grade')}级），"
        f"行业={fund.get('industry') or '未知'}, "
        f"ROE={fund.get('roe')}%, 营收增速={fund.get('revenue_growth')}%, "
        f"利润增速={fund.get('profit_growth')}%, PE={fund.get('pe')}, "
        f"PB={fund.get('pb')}, 负债率={fund.get('debt_ratio')}%"
    )

    signals_brief = "\n".join(
        f"  - {s['name']}：{s['action']}（{s['detail']}）"
        for s in ctx["tech_signals"]
    ) or "  无信号"

    last10_brief = "  " + " → ".join(
        f"{d['date']}={d['close']}(vol {d['volume']})"
        for d in ctx["last_10_days"]
    )

    # 信息差：龙虎榜
    lhb_hits = edge.get("lhb_hits") or []
    if lhb_hits:
        lhb_lines = []
        for h in lhb_hits:
            net = h.get("net_buy_yi")
            net_str = f"净买额 {net:+.2f}亿" if net is not None else "净买额 —"
            after_1d = h.get("after_1d")
            after_1d_str = f"，上榜后1日 {after_1d:+.2f}%" if after_1d is not None else ""
            lhb_lines.append(
                f"  - {h.get('date')}：{h.get('interpretation') or '未解读'}，{net_str}{after_1d_str}（{h.get('reason') or '—'}）"
            )
        lhb_brief = "\n".join(lhb_lines)
    else:
        lhb_brief = "  近60日未上龙虎榜"

    # 信息差：限售解禁
    rest_hits = edge.get("restricted_hits") or []
    if rest_hits:
        rest_lines = []
        for h in rest_hits:
            days_to = h.get("days_to_release")
            value = h.get("actual_value_yi")
            ratio = h.get("ratio_to_float")
            days_str = f"{days_to}天后" if days_to is not None else "—"
            value_str = f"{value:.2f}亿" if value is not None else "—"
            ratio_str = f"占流通{ratio*100:.2f}%" if ratio is not None else "占比 —"
            rest_lines.append(
                f"  - {h.get('release_date')}（{days_str}）：{h.get('share_type') or '—'}，解禁市值 {value_str}，{ratio_str}"
            )
        rest_brief = "\n".join(rest_lines)
    else:
        rest_brief = "  未来180天无限售解禁"

    edge_errors = edge.get("errors") or []
    edge_err_brief = f"\n  数据源异常：{', '.join(edge_errors)}" if edge_errors else ""

    # 经验洞察简要（P2 蒸馏闭环注入；空时明确写"暂无"避免 f-string KeyError）
    ins_list = ctx.get("experience_insights") or []
    insights_brief = (
        "\n".join(f"- {it['pattern']}（依据: {it['evidence']}，置信 {it['confidence']:.0%}）"
                  for it in ins_list) if ins_list else "暂无（系统经验积累中）"
    )

    # E2 实证数据简要：系统自身的校准证据（源权重/加权命中率/因子IC）
    ev = ctx.get("empirical_evidence") or {}
    ev_lines = []
    if ev.get("market_regime"):
        ev_lines.append(f"当前市场状态：{ev['market_regime']}")
    if ev.get("weekday_line"):
        ev_lines.append(ev["weekday_line"])
    if ev.get("dca_line"):
        ev_lines.append(ev["dca_line"])
    if ev.get("source_weights"):
        w = ev["source_weights"]
        ev_lines.append("信号源权重（历史验证自适应）：" + ", ".join(
            f"{s}={round(v, 2)}" for s, v in w.items()))
    if ev.get("source_rates"):
        ev_lines.append("各源近30天加权命中率：" + "; ".join(
            f"{s} {v['weighted_rate']}（n_eff={v['n_eff']}）"
            for s, v in ev["source_rates"].items()
            if v.get("weighted_rate") is not None))
    if ev.get("top_factors"):
        ev_lines.append("当前市况有效因子：" + "; ".join(
            f"{x['factor']}(IC {x['ic_mean']}, ICIR {x['icir']})" for x in ev["top_factors"]))
    if ev.get("failed_factors"):
        ev_lines.append("已失效因子（勿依赖）：" + "; ".join(
            f"{x['factor']}(IC {x['ic_mean']})" for x in ev["failed_factors"]))
    evidence_brief = "\n".join(f"- {l}" for l in ev_lines) if ev_lines else "暂无实证数据"

    return f"""请对 A 股 {symbol} 做综合研判，输出 JSON。

【当前行情】
- 日期：{ctx['date']}{_stale_note}
- 最新收盘价：¥{ctx['close']}（今日涨跌 {ctx['pct_change']:+.2f}%）
- 趋势：{ctx['trend']}
- MA：MA5={ctx['ma5']}, MA20={ctx['ma20']}, MA60={ctx.get('ma60')}
- 近 60 日支撑位：¥{ctx['support']}，阻力位：¥{ctx['resistance']}

【近 10 日走势】
{last10_brief}

【技术面】
- 综合评分：{ctx['tech_score']}/100
- 投票：买{ctx['tech_votes']['buy']} / 中{ctx['tech_votes']['hold']} / 空{ctx['tech_votes']['sell']}
- 策略明细：
{signals_brief}

【新闻情绪】
- 评分：{news.get('score')}/100（{news.get('label')}）
- 统计：{news.get('stats')}
- 重要新闻：
{news_brief}

【基本面】
- {fund_brief}
- 说明：{fund.get('detail') or '无'}

【信息差·资金面/龙虎榜/解禁】
- 龙虎榜（近60日）：
{lhb_brief}
- 限售解禁（未来180天）：
{rest_brief}{edge_err_brief}

【系统实证数据】（系统历史验证的量化校准，研判时据此调整对各信号的信任度）
{evidence_brief}

【系统经验洞察】（历史预测验证蒸馏，参考但勿盲从）
{insights_brief}

请基于以上数据，给出严格的 JSON 研判结果。研判时务必考虑信息差因素：龙虎榜机构净买入为利好，净卖出为利空；近期大额解禁（30天内、占流通比>10%）为重要利空。"""


def _as_str_list(v) -> list[str]:
    """把 LLM 可能返回的字符串/None 归一为字符串列表，避免前端 .map 对字符串逐字符渲染。"""
    if isinstance(v, list):
        return [str(x) for x in v]
    if isinstance(v, str) and v.strip():
        return [v.strip()]
    return []


def _normalize_result(result: dict, ctx: dict) -> dict:
    """规范化 LLM 输出，确保前端字段稳定"""
    verdict = (result.get("verdict") or "HOLD").upper()
    if verdict not in ("BUY", "HOLD", "SELL"):
        verdict = "HOLD"

    confidence = result.get("confidence")
    try:
        confidence = int(confidence) if confidence is not None else 50
        confidence = max(0, min(100, confidence))
    except (ValueError, TypeError):
        confidence = 50

    def _to_float(v, default=None):
        if v is None:
            return default
        try:
            return round(float(v), 2)
        except (ValueError, TypeError):
            return default

    close = ctx["close"]
    target = _to_float(result.get("target_price"))
    stop = _to_float(result.get("stop_loss"))

    # 兜底：目标价/止损价缺失时基于支撑阻力位估算
    if target is None:
        target = round(close * (1.05 if verdict == "BUY" else 0.97), 2)
    if stop is None:
        stop = round(ctx["support"] * 0.98, 2)

    return {
        "verdict": verdict,
        "confidence": confidence,
        "target_price": target,
        "stop_loss": stop,
        "time_horizon": result.get("time_horizon") or "1月",
        "reasoning": result.get("reasoning") or "（模型未返回分析）",
        "risk_factors": _as_str_list(result.get("risk_factors")),
        "catalysts": _as_str_list(result.get("catalysts")),
        "action_advice": result.get("action_advice") or "",
        "upside_pct": round((target - close) / close * 100, 2),
        "downside_pct": round((stop - close) / close * 100, 2),
    }


# ============================================================
# 持仓调仓建议（功能 B）
# 复用 _build_context 组装个股上下文，附加持仓信息（成本/盈亏/占比），
# 用专门的 _POSITION_SYSTEM_PROMPT 让 LLM 输出 hold/reduce/clear + 行业替代
# ============================================================

_POSITION_SYSTEM_PROMPT = """你是一位严谨的 A 股投资顾问，针对用户已持有的个股给出调仓建议。

【输出要求】
1. 严格输出 JSON，不带任何解释性文字、不使用 markdown 代码块包裹
2. 字段固定如下：
{
  "action": "hold" | "reduce" | "clear",
  "confidence": 0~100 的整数,
  "reasoning": "150~300 字中文分析，必须引用持仓盈亏数据 + 技术面/新闻面/基本面/信息差具体数字",
  "reduce_pct": 数字,                   // 建议减仓比例（0~100，hold=0, clear=100, reduce=20~50）
  "target_price": 数字,                 // 1-3 个月目标价
  "stop_loss": 数字,                    // 武损价（跌破则建议 clear）
  "risk_factors": ["风险1", "风险2"],
  "catalysts": ["催化剂1", "催化剂2"],
  "alternatives": [                     // 同行业可替代标的（最多 3 个，仅当 action != hold 时给）
    {"symbol": "6位代码", "name": "名称", "reason": "为何可替代（1句话）"}
  ],
  "action_advice": "1 句话操作建议"
}

【判断原则】
- hold（持有）：趋势向上 + 基本面无恶化 + 无重大利空（解禁/龙虎榜净卖出）；即使短期回调但中期逻辑未破
- reduce（减仓 20-50%）：浮盈较多（>20%）且接近阻力位 / 技术面出现顶背离 / 龙虎榜机构净卖出 / 30天内解禁占流通>10%；落袋部分利润
- clear（清仓）：跌破关键支撑位 / 基本面恶化（业绩暴雷/利润大幅下滑） / 重大负面新闻 / 持仓严重亏损（<-15%）且趋势向下
- alternatives 只在 action != hold 时给出，必须是同行业质地更好的标的，symbol 为 6 位代码
- reasoning 必须结合用户持仓的盈亏情况（成本价 vs 现价）分析，不能脱离持仓上下文空谈
- 不夸大、不臆测，数据不足时降低 confidence"""


def _build_position_user_prompt(symbol: str, ctx: dict, position: dict, total_mv: float) -> str:
    """构造持仓调仓 prompt：在个股上下文基础上附加持仓信息"""
    # 复用原 user prompt 的数据组装逻辑，再追加持仓段
    base_prompt = _build_user_prompt(symbol, ctx)

    cost = position.get("cost")
    current = position.get("current_price") or ctx["close"]
    volume = position.get("volume", 0)
    pnl = position.get("pnl")
    pnl_pct = position.get("pnl_pct")
    mv = (current or 0) * (volume or 0)
    weight = (mv / total_mv * 100) if total_mv > 0 else 0

    pnl_str = f"¥{pnl:+.2f}" if pnl is not None else "—"
    pnl_pct_str = f"{pnl_pct:+.2f}%" if pnl_pct is not None else "—"
    cost_str = f"¥{cost:.2f}" if cost else "—"
    mv_str = f"¥{mv:,.0f}" if mv else "—"

    position_block = f"""

【用户持仓信息（重点参考）】
- 持仓数量：{volume} 股
- 成本价：{cost_str}
- 现价：¥{current}
- 浮动盈亏：{pnl_str}（{pnl_pct_str}）
- 持仓市值：{mv_str}（占账户总市值 {weight:.1f}%）

请基于以上个股上下文 + 用户持仓信息，给出调仓建议 JSON。
重点考虑：当前盈亏状态、占比是否过重、是否触及止损/止盈位、是否有更优同行业替代标的。"""

    return base_prompt + position_block


logger = logging.getLogger(__name__)


def resolve_position_price(pos: dict, ctx: dict) -> tuple[float | None, str | None, str]:
    """决议持仓的「现价」，返回 (价格, 该价格的日期, 来源)。**唯一真源 = ctx["close"]。**

    2026-09-21 修复（P1）：原实现直接采用券商快照 `broker_positions.current_price` 且
    **没有任何新鲜度校验**。线上实测 synced_at 停在 2026-08-07（1.5 个月前）：推送/网页写
    「现价 ¥14.87」，而该股当日实际收盘 13.43；同一份 prompt 里 `ctx` 给的却是 13.43
    → **数字自相矛盾**，并且 total_mv / 占比也跟着错。

    → 券商价只在「与该 bar 同日、且收盘后（≥15:00）同步」时才是更新鲜的来源，此时采用；
    其余情况一律用该股最后一根日线收盘，并留 warning 供排查。这样现价与 AI 看到的
    `ctx["close"]` 永远一致。
    """
    close = ctx.get("close")
    bar_date = str(ctx.get("date") or "")[:10] or None
    broker = pos.get("current_price")
    synced = str(pos.get("synced_at") or "")
    if broker is not None and close:
        same_day = synced[:10] == bar_date
        after_close = len(synced) >= 19 and synced[11:19] >= "15:00:00"
        if same_day and after_close:
            return float(broker), synced[:10], "券商快照"
        logger.warning("[持仓] %s 券商快照现价 %s 不作为现价（synced_at=%s vs bar %s 收盘 %s）→ 改用当日收盘",
                       pos.get("symbol"), broker, synced[:16] or "—", bar_date, close)
    if close:
        return float(close), bar_date, "当日收盘"
    if broker is not None:  # 该股无日线（新股/长期停牌）→ 退回券商价，但标清来源
        return float(broker), (synced[:10] or None), "券商快照(降级)"
    return None, None, "缺失"


def _fallback_position_advice(ctx: dict, position: dict, reason: str) -> dict:
    """LLM 不可用（余额不足/超时/解析失败）时的规则降级建议。

    不依赖任何外部模型，仅用已组装好的技术面/现价/趋势/持仓盈亏，
    按保守原则给出可用的调仓方向，保证每只持仓都有建议而非 None。
    """
    close = float(ctx["close"])
    support = float(ctx.get("support") or close * 0.95)
    resistance = float(ctx.get("resistance") or close * 1.08)
    tech = ctx.get("tech_score")
    news = (ctx.get("news") or {}).get("score")
    fund = (ctx.get("fundamental") or {}).get("score")
    pnl_pct = position.get("pnl_pct")
    cost = position.get("cost")
    regime = ctx.get("regime") or "range"

    # 计算保守综合分（取可用的技术/新闻/基本面均值，缺省视为 50 中性）
    parts = [s for s in (tech, news, fund) if isinstance(s, (int, float))]
    combined = sum(parts) / len(parts) if parts else 50

    # 决策规则：
    # 1) 严重亏损 + 下跌趋势 → 清仓
    # 2) 严重亏损 + 其他 → 减仓
    # 3) 上涨趋势 且 综合分偏多 → 持有
    # 4) 下降趋势 且 综合分走弱，或触及阻力位 → 减仓
    # 5) 震荡市且信号中性 → 持有
    action = "hold"
    reduce_pct = 0
    logic = []
    if pnl_pct is not None and pnl_pct <= -15 and regime == "trend_down":
        action, reduce_pct = "clear", 100
        logic.append("亏损超15%且处下跌趋势，建议清仓止损")
    elif pnl_pct is not None and pnl_pct <= -15:
        action, reduce_pct = "reduce", 30
        logic.append("亏损超15%，趋势未确认，建议减仓控风险")
    elif close >= resistance * 0.98 and combined >= 60:
        action, reduce_pct = "reduce", 30
        logic.append("逼近阻力位且已获利，建议部分止盈")
    elif regime == "trend_up" and combined >= 55:
        action, reduce_pct = "hold", 0
        logic.append("上升趋势且综合分偏多，建议继续持有")
    elif regime == "trend_down" and combined < 50:
        action, reduce_pct = "reduce", 30
        logic.append("下降趋势且综合分偏弱，建议逢反弹减仓")
    else:
        action, reduce_pct = "hold", 0
        logic.append("信号中性，建议持有观望")

    target = round(close * 1.05, 2) if action == "hold" else round(resistance * 0.99, 2)
    stop = round(support * 0.98, 2)

    score_detail = ""
    if all(isinstance(x, (int, float)) for x in (tech, news, fund)):
        score_detail = f"（技术 {tech} / 新闻 {news} / 基本面 {fund}）"
    pos_detail = ""
    if cost is not None and pnl_pct is not None:
        pos_detail = f"，持有成本 ¥{cost:.2f}、浮动盈亏 {pnl_pct:+.2f}%"
    reasoning = (
        f"（AI 模型暂不可用：{reason}，以下为系统规则降级建议）\n"
        f"{'；'.join(logic)}。\n"
        f"当前现价 ¥{close:.2f}（{ctx.get('trend', '')}），综合信号 {combined:.0f}/100"
        f"{score_detail}{pos_detail}。请结合自身判断并关注后续 AI 分析。"
    )

    return {
        "action": action,
        "confidence": 40,
        "reasoning": reasoning,
        "reduce_pct": reduce_pct,
        "target_price": target,
        "stop_loss": stop,
        "risk_factors": [f"AI 模型暂不可用（{reason}），建议以规则信号为辅"] + logic[:1],
        "catalysts": [],
        "alternatives": [],
        "action_advice": {
            "hold": "继续持有，等待 AI 模型恢复后再做深化研判",
            "reduce": "建议逢高减仓，控制风险敞口",
            "clear": "建议清仓离场，规避继续下行风险",
        }.get(action, "持有观望"),
        "upside_pct": round((target - close) / close * 100, 2),
        "downside_pct": round((stop - close) / close * 100, 2),
        "fallback": True,
    }


def _normalize_position_advice(result: dict, ctx: dict, position: dict) -> dict:
    """规范化持仓调仓 LLM 输出"""
    action = (result.get("action") or "hold").lower()
    if action not in ("hold", "reduce", "clear"):
        action = "hold"

    confidence = result.get("confidence")
    try:
        confidence = int(confidence) if confidence is not None else 50
        confidence = max(0, min(100, confidence))
    except (ValueError, TypeError):
        confidence = 50

    def _to_float(v, default=None):
        if v is None:
            return default
        try:
            return round(float(v), 2)
        except (ValueError, TypeError):
            return default

    close = ctx["close"]
    target = _to_float(result.get("target_price"))
    stop = _to_float(result.get("stop_loss"))
    if target is None:
        target = round(close * 1.05, 2) if action == "hold" else round(close * 0.97, 2)
    if stop is None:
        stop = round(ctx["support"] * 0.98, 2)

    reduce_pct = result.get("reduce_pct")
    try:
        reduce_pct = int(reduce_pct) if reduce_pct is not None else 0
        reduce_pct = max(0, min(100, reduce_pct))
    except (ValueError, TypeError):
        reduce_pct = 0
    if action == "hold":
        reduce_pct = 0
    elif action == "clear":
        reduce_pct = 100

    alts = result.get("alternatives") or []
    clean_alts = []
    for a in alts[:3]:
        if isinstance(a, dict):
            clean_alts.append({
                "symbol": str(a.get("symbol", "")),
                "name": str(a.get("name", "")),
                "reason": str(a.get("reason", "")),
            })

    return {
        "action": action,
        "confidence": confidence,
        "reasoning": result.get("reasoning") or "（模型未返回分析）",
        "reduce_pct": reduce_pct,
        "target_price": target,
        "stop_loss": stop,
        "risk_factors": result.get("risk_factors") or [],
        "catalysts": result.get("catalysts") or [],
        "alternatives": clean_alts,
        "action_advice": result.get("action_advice") or "",
        "upside_pct": round((target - close) / close * 100, 2),
        "downside_pct": round((stop - close) / close * 100, 2),
    }


@router.get("/position-advice")
@limiter.limit("5/hour")
def position_advice(
    request: Request,
    user: CurrentUser = Depends(get_current_user),
):
    """持仓调仓建议：扫描用户全部持仓，逐只调 LLM 给出 hold/reduce/clear + 行业替代

    复用 _build_context 组装个股数据，附加用户持仓信息（成本/盈亏/占比），
    用专门的 _POSITION_SYSTEM_PROMPT 让 LLM 输出调仓建议。

    限流：5/hour（深度分析，单次调用多只持仓 LLM）
    """
    llm_uid = resolve_llm_user_id(user.id)
    if llm_uid is None:
        return {
            "configured": False,
            "error": "未配置 API Key，无法调用 AI 调仓建议。请在「设置」页配置 DeepSeek API Key。",
            "items": [],
        }

    # 1. 读取用户持仓
    from app.db import get_conn
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT symbol, name, volume, can_sell, cost, current_price, pnl, pnl_pct, synced_at "
            "FROM broker_positions WHERE user_id = ? ORDER BY pnl DESC",
            (user.id,),
        ).fetchall()
    finally:
        conn.close()

    if not rows:
        return {
            "configured": True,
            "error": "尚无持仓数据。请先在「持仓」页上传持仓文件或使用同步助手。",
            "items": [],
        }

    positions = [dict(r) for r in rows]
    # 限制单次分析数量，避免 LLM 调用过多
    if len(positions) > 10:
        positions = positions[:10]

    # 2. 并行调 LLM（max_workers=3，避免并发过高触发 rate limit）
    from concurrent.futures import ThreadPoolExecutor, as_completed
    results: list[dict] = []
    errors: list[str] = []

    # 2a. 先取齐行情上下文 —— ctx 是「现价」的唯一真源，必须在算 total_mv 之前决议价格
    ctxs: dict[str, dict] = {}
    ctx_err: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(_build_context, p["symbol"]): p["symbol"] for p in positions}
        for fut in as_completed(futs):
            sym = futs[fut]
            try:
                ctxs[sym] = fut.result()
            except Exception as e:
                ctx_err[sym] = f"数据准备失败: {e}"
    # 2b. 决议现价：券商快照没有新鲜度校验（线上实测停在 1.5 个月前）→ 以当日收盘为真源
    for p in positions:
        _ctx = ctxs.get(p["symbol"])
        if _ctx is None:
            p["price_asof"], p["price_src"] = None, "券商快照(降级)"
            continue
        p["current_price"], p["price_asof"], p["price_src"] = resolve_position_price(p, _ctx)
        # 浮动盈亏也要用决议后的现价重算：否则「现价=当日收盘、盈亏=1.5 个月前」再次自相矛盾
        _cost = p.get("cost")
        if p["current_price"] is not None and _cost:
            p["pnl"] = round((float(p["current_price"]) - float(_cost)) * float(p.get("volume") or 0), 2)
            p["pnl_pct"] = round((float(p["current_price"]) / float(_cost) - 1) * 100, 2)

    # 2c. 计算总市值（用于占比）—— 必须用决议后的现价，否则占比跟着过期价一起错
    total_mv = sum(
        (float(p.get("current_price") or 0)) * (float(p.get("volume") or 0))
        for p in positions
    )

    def _advice_one(pos: dict) -> dict:
        symbol = pos["symbol"]
        if symbol in ctx_err:
            return {"symbol": symbol, "name": pos.get("name"), "error": ctx_err[symbol]}
        ctx = ctxs[symbol]
        # LLM 调用失败时用于降级建议的原因描述（先置空，成功后不使用）
        fallback_reason = None
        try:
            result = chat_json(
                llm_uid,
                system_prompt=_POSITION_SYSTEM_PROMPT,
                user_prompt=_build_position_user_prompt(symbol, ctx, pos, total_mv),
                temperature=0.3,
                caller="持仓评估",
            )
        except LLMError as e:
            fallback_reason = str(e)
        except Exception as e:
            fallback_reason = str(e)

        # LLM 不可用 → 用规则降级建议，保证每只持仓都有操作方向而非 None
        if fallback_reason is not None:
            normalized = _fallback_position_advice(ctx, pos, fallback_reason)
        else:
            normalized = _normalize_position_advice(result, ctx, pos)
        price = pos.get("current_price")
        return {
            "symbol": symbol,
            "name": pos.get("name"),
            "volume": pos.get("volume"),
            "cost": pos.get("cost"),
            "current_price": price if price is not None else ctx.get("close"),
            "price_asof": pos.get("price_asof"),
            "price_src": pos.get("price_src"),
            "pnl": pos.get("pnl"),
            "pnl_pct": pos.get("pnl_pct"),
            "weight_pct": round(
                (float(price or 0) * float(pos.get("volume") or 0) / total_mv * 100)
                if total_mv > 0 else 0, 1
            ),
            "context_snapshot": {
                "close": ctx["close"],
                "trend": ctx["trend"],
                "tech_score": ctx.get("tech_score"),
                "news_score": ctx["news"].get("score"),
                "fund_score": ctx["fundamental"].get("score"),
                "fund_grade": ctx["fundamental"].get("grade"),
                "industry": ctx["fundamental"].get("industry"),
            },
            **normalized,
        }

    with ThreadPoolExecutor(max_workers=3) as ex:
        fut_to_pos = {ex.submit(_advice_one, p): p for p in positions}
        for fut in as_completed(fut_to_pos):
            pos = fut_to_pos[fut]
            try:
                results.append(fut.result())
            except Exception as e:
                errors.append(f"{pos['symbol']}: {e}")

    # 4. 排序：clear 优先，其次 reduce，最后 hold；同 action 按 confidence 降序
    action_order = {"clear": 0, "reduce": 1, "hold": 2}
    results.sort(
        key=lambda x: (
            action_order.get(x.get("action", "hold"), 2),
            -x.get("confidence", 0),
        )
    )

    # 5. 汇总
    action_counts = {"hold": 0, "reduce": 0, "clear": 0}
    for r in results:
        if r.get("action") in action_counts:
            action_counts[r["action"]] += 1

    # 6. 组合级总览：估算"现股票仓位" → "建议股票仓位" → 可释放现金比例
    current_stock = 0.0
    target_stock = 0.0
    for r in results:
        w = float(r.get("weight_pct") or 0)
        current_stock += w
        action = r.get("action")
        if action == "clear":
            tw = 0.0
        elif action == "reduce":
            tw = w * (1.0 - float(r.get("reduce_pct") or 0) / 100.0)
        else:  # hold
            tw = w
        r["target_weight_pct"] = round(tw, 1)
        target_stock += tw
    freed_cash = round(max(0.0, current_stock - target_stock), 1)
    # 说明：freed_cash 是"可被减/清仓释放的现金空间"，target_stock 是建议保留的股票仓位
    portfolio_advice = {
        "current_stock_pct": round(current_stock, 1),
        "target_stock_pct": round(target_stock, 1),
        "freed_cash_pct": freed_cash,
        "summary": (
            f"当前股票仓位约 {round(current_stock, 1)}%，建议调整为约 {round(target_stock, 1)}%；"
            f"通过减仓/清仓可释放约 {freed_cash}% 现金。"
        ),
        "hint": (
            "操作顺序建议：先处理清仓项（亏损/破位最重），再执行减仓（减仓幅度与目标仓位对齐），"
            "释放的现金优先预留 3-5% 用于后续 AI 选股建仓，其余暂持现金等待时机。"
        ),
    }

    return {
        "configured": True,
        "items": results,
        "total": len(results),
        "action_counts": action_counts,
        "portfolio": portfolio_advice,
        "errors": errors,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
