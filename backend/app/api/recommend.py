"""智能推荐 API - 综合技术面+新闻情绪+基本面的多维度预测"""
from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta

import pandas as pd
from fastapi import APIRouter, Depends, Query, Request

from app.auth import CurrentUser, get_current_user, get_current_user_optional
from app.core.limiter import limiter
from app.data.akshare_loader import get_stock_daily
from app.services.learning import get_effective_weights, record_prediction
from app.strategies.ma_cross import MACrossStrategy
from app.strategies.macd import MACDStrategy
from app.strategies.kdj import KDJStrategy

logger = logging.getLogger("app.api.recommend")

router = APIRouter(prefix="/api", tags=["recommend"])


@router.get("/recommend")
def recommend(
    symbol: str = Query(..., description="股票代码，如 000001"),
    user: CurrentUser | None = Depends(get_current_user_optional),
):
    """获取个股综合买卖建议——技术面 + 新闻面 + 基本面（权重由学习系统自适应）"""
    # 防御：前端误传对象（[object Object]）/空串/非代码字符时给友好提示，避免无意义 404 文案
    symbol = (symbol or "").strip()
    if not symbol or not symbol.isdigit() or len(symbol) > 6:
        return {"error": "股票代码格式不正确，请输入 6 位数字代码（如 000001）", "code": 400}

    end = datetime.now().strftime("%Y-%m-%d")
    start = (datetime.now() - timedelta(days=180)).strftime("%Y-%m-%d")

    df = get_stock_daily(symbol, start, end)
    if df.empty or len(df) < 30:
        return {"error": f"无法获取 {symbol} 的数据，请检查股票代码", "code": 404}

    latest = df.iloc[-1]
    prev = df.iloc[-2] if len(df) > 1 else latest
    close = float(latest["close"])
    prev_close = float(prev["close"])
    pct = (close - prev_close) / prev_close * 100

    # === 0. 市场环境判断（用于策略适用性标注）===
    ma5 = float(df["close"].rolling(5).mean().iloc[-1])
    ma20 = float(df["close"].rolling(20).mean().iloc[-1])
    ma60 = df["close"].rolling(60).mean().iloc[-1] if len(df) >= 60 else None
    trend_up = close > ma5 > ma20
    trend_down = close < ma5 < ma20
    if trend_up:
        market_regime = "trend_up"
        trend_text = "上升趋势 📈"
    elif trend_down:
        market_regime = "trend_down"
        trend_text = "下降趋势 📉"
    else:
        market_regime = "range"
        trend_text = "震荡整理 ➡️"

    # === 1. 技术面信号 ===
    tech_result = _analyze_technical(df, market_regime)
    signals = tech_result["signals"]
    vote_buy = tech_result["vote_buy"]
    vote_sell = tech_result["vote_sell"]
    vote_hold = tech_result["vote_hold"]
    tech_score = tech_result["tech_score"]

    # === 2. 新闻情绪 + 3. 基本面（并行获取，两者无依赖）===
    with ThreadPoolExecutor(max_workers=2) as executor:
        news_future = executor.submit(_fetch_news_sentiment, symbol)
        fund_future = executor.submit(_fetch_fundamental_score, symbol)
        news_result = news_future.result()
        fund_result = fund_future.result()

    # === 4. 综合评分 ===
    # 权重由学习系统按历史命中率自适应校准（无记录时回退默认 4/3/3）
    weights = get_effective_weights()

    # 如果新闻或基本面获取失败，调整权重
    if news_result["score"] is None:
        weights["tech"] += weights["news"]
        weights["news"] = 0
    if fund_result["score"] is None:
        weights["tech"] += weights["fund"]
        weights["fund"] = 0

    combined_score = (
        tech_score * weights["tech"] +
        (news_result["score"] or 50) * weights["news"] +
        (fund_result["score"] or 50) * weights["fund"]
    )

    # === 5. 综合建议 ===
    if combined_score >= 65:
        verdict = "BUY"
        verdict_text = "技术面偏多，可考虑小仓位"
        verdict_color = "green"
    elif combined_score >= 45:
        verdict = "HOLD"
        verdict_text = "多空交织，建议观望"
        verdict_color = "yellow"
    else:
        verdict = "SELL"
        verdict_text = "技术面偏弱，注意风险"
        verdict_color = "red"

    confidence = abs(combined_score - 50) / 50  # 0~1，离50越远越确信

    # === 仓位建议（Hermes：强信号最多1/2仓位）===
    if verdict == "BUY":
        position_advice = "可考虑小仓位介入，不超过50%仓位"
    elif verdict == "HOLD":
        position_advice = "维持现仓位，暂不加仓"
    else:
        position_advice = "注意风险，建议清仓或轻仓"

    # === 6. 关键价位 ===
    recent_60 = df.tail(60)
    support = float(recent_60["low"].min())
    resistance = float(recent_60["high"].max())
    dist_support = (close - support) / support * 100
    dist_resistance = (resistance - close) / close * 100

    # === 8. 雷达图数据 ===
    radar = [
        {"name": "技术面", "value": round(tech_score)},
        {"name": "新闻面", "value": round(news_result["score"] or 50)},
        {"name": "基本面", "value": round(fund_result["score"] or 50)},
        {"name": "趋势", "value": round(_trend_score(trend_up, trend_down, vote_buy, vote_sell))},
        {"name": "估值", "value": round(fund_result["pe_score"] or 50)},
        {"name": "动量", "value": round(_momentum_score(pct, df))},
    ]

    # === 9. 大白话总结 ===
    summary = _build_summary(
        verdict, verdict_text, close, pct, trend_text,
        vote_buy, vote_sell, vote_hold,
        support, resistance, dist_support, dist_resistance,
        tech_score, news_result, fund_result, combined_score,
        position_advice,
    )

    # === 10. 自我学习：综合结论 + 三个维度各落一条预测记录 ===
    uid = user.id if user else None
    combined_dir = {"BUY": "UP", "SELL": "DOWN"}.get(verdict, "HOLD")
    record_prediction(uid, symbol, "combined", combined_dir,
                      score=combined_score, confidence=round(confidence, 2), entry_close=close)
    record_prediction(uid, symbol, "tech",
                      "UP" if tech_score > 50 else "DOWN",
                      score=tech_score, entry_close=close)
    news_val = news_result["score"]
    if news_val is not None:
        record_prediction(uid, symbol, "news",
                          "UP" if news_val > 50 else "DOWN",
                          score=news_val, entry_close=close)
    fund_val = fund_result["score"]
    if fund_val is not None:
        record_prediction(uid, symbol, "fund",
                          "UP" if fund_val > 50 else "DOWN",
                          score=fund_val, entry_close=close)

    return {
        "symbol": symbol,
        "date": latest["date"],
        "close": round(close, 2),
        "pct_change": round(pct, 2),
        "verdict": verdict,
        "verdict_text": verdict_text,
        "verdict_color": verdict_color,
        "position_advice": position_advice,
        "market_regime": market_regime,
        "confidence": round(confidence, 2),
        "combined_score": round(combined_score, 1),
        "trend": trend_text,
        "summary": summary,
        "signals": signals,
        "votes": {"buy": vote_buy, "sell": vote_sell, "hold": vote_hold},
        "news_sentiment": news_result,
        "fundamental": fund_result,
        "radar": radar,
        "levels": {
            "support": round(support, 2),
            "resistance": round(resistance, 2),
            "dist_support_pct": round(dist_support, 1),
            "dist_resistance_pct": round(dist_resistance, 1),
        },
        "ma": {
            "ma5": round(float(ma5), 2) if pd.notna(ma5) else None,
            "ma20": round(float(ma20), 2) if pd.notna(ma20) else None,
            "ma60": round(float(ma60), 2) if ma60 and pd.notna(ma60) else None,
        },
        "disclaimer": "以上建议基于技术信号、新闻情绪和基本面综合分析，不保证准确，投资有风险，请结合自身判断操作。",
    }


def _analyze_technical(df: pd.DataFrame, market_regime: str = "range") -> dict:
    """技术面分析：3个策略投票 + 技术评分 + 策略适用性标注"""
    signals = []
    vote_buy = 0
    vote_sell = 0
    vote_hold = 0

    for strat_cls in [MACrossStrategy, MACDStrategy, KDJStrategy]:
        strat_name = getattr(strat_cls, "name", "")
        try:
            strat = strat_cls()
            sdf = strat.generate_signals(df)
            last_signal = int(sdf.iloc[-1].get("signal", 0))
            last_pos = float(sdf.iloc[-1].get("position", 0))

            if last_pos > 0.5:
                vote_buy += 1
                action = "看多"
            elif last_signal == -1:
                vote_sell += 1
                action = "看空"
            else:
                vote_hold += 1
                action = "中性"

            try:
                detail = _strategy_detail(strat.name, sdf.iloc[-1])
            except Exception:
                detail = "信号正常"
            signals.append({
                "name": strat.display_name,
                "action": action,
                "detail": detail,
                "applicability": _strategy_applicability(strat.name, market_regime),
            })
        except Exception:
            vote_hold += 1
            signals.append({
                "name": strat_cls.display_name,
                "action": "中性",
                "detail": "数据不足",
                "applicability": _strategy_applicability(strat_name, market_regime),
            })

    # 技术评分：3买=100, 2买1中=75, 2买1卖=65, 3中=50, 2卖1买=35, 2卖1中=25, 3卖=0
    # 显式映射（buy, sell, hold）组合，避免 hold 被忽略
    _TECH_SCORE_TABLE = {
        (3, 0): 100,
        (2, 0): 75,
        (2, 1): 65,
        (1, 0): 60,
        (1, 1): 50,
        (0, 0): 50,
        (0, 1): 40,
        (1, 2): 35,
        (0, 2): 25,
        (0, 3): 0,
    }
    _key = (vote_buy, vote_sell)
    tech_score = _TECH_SCORE_TABLE.get(_key, 50)
    tech_score = max(0, min(100, tech_score))

    return {
        "signals": signals,
        "vote_buy": vote_buy,
        "vote_sell": vote_sell,
        "vote_hold": vote_hold,
        "tech_score": round(tech_score, 1),
    }


def _strategy_applicability(strat_name: str, market_regime: str) -> str:
    """根据市场环境标注策略适用性

    趋势型策略（双均线/MACD）在震荡市易产生假信号；
    震荡型指标（KDJ）在趋势市可能钝化失真。
    """
    is_trend = market_regime in ("trend_up", "trend_down")
    if strat_name in ("ma_cross", "macd"):
        return "趋势市适用" if is_trend else "震荡市慎用（易假信号）"
    if strat_name == "kdj":
        return "趋势市可能钝化" if is_trend else "震荡市适用"
    return ""


def _fetch_news_sentiment(symbol: str) -> dict:
    """获取新闻情绪（调用 news 模块）"""
    try:
        from app.api.news import _fetch_news, _analyze_sentiment, _score_to_label
        df = _fetch_news(symbol, 20)
        if df.empty:
            return {"score": None, "label": "无数据", "detail": "暂无新闻", "summary": "", "stats": {}}

        scores = []
        news_list = []
        for _, row in df.iterrows():
            title = str(row.get("新闻标题", ""))
            content = str(row.get("新闻内容", ""))[:500]
            full_text = title + " " + content
            result = _analyze_sentiment(full_text)
            title_result = _analyze_sentiment(title)
            combined = result["score"] * 0.6 + title_result["score"] * 0.4
            scores.append(combined)
            news_list.append({
                "title": title,
                "source": str(row.get("文章来源", "")),
                "time": str(row.get("发布时间", "")),
                "sentiment": round(combined, 3),
                "label": _score_to_label(combined),
            })

        if scores:
            weights = [max(0.3, 1 - i * 0.05) for i in range(len(scores))]
            avg = sum(s * w for s, w in zip(scores, weights)) / sum(weights)
        else:
            avg = 0.0

        # 映射到 0-100
        score_100 = (avg + 1) / 2 * 100

        pos_count = sum(1 for s in scores if s > 0.1)
        neg_count = sum(1 for s in scores if s < -0.1)

        return {
            "score": round(score_100, 1),
            "raw_score": round(avg, 3),
            "label": _score_to_label(avg),
            "stats": {"positive": pos_count, "negative": neg_count, "total": len(scores)},
            "news": news_list[:5],  # 只返回前5条给推荐页
        }
    except Exception as e:
        return {"score": None, "label": "获取失败", "detail": str(e), "summary": "", "stats": {}}


def _fetch_fundamental_score(symbol: str) -> dict:
    """获取基本面评分（调用 fundamental 模块）"""
    try:
        from app.api.fundamental import _fetch_financial_indicator, _fetch_financial_abstract, _fetch_spot_pe_pb, _fetch_industry, _compute_score, _safe_float
        data = {
            "roe": None, "revenue_growth": None, "profit_growth": None,
            "debt_ratio": None, "pe": None, "pb": None,
            "gross_margin": None, "net_margin": None,
        }

        try:
            df_ind = _fetch_financial_indicator(symbol)
            if not df_ind.empty:
                recent = df_ind.head(4)
                roe = pd.to_numeric(recent.get("净资产收益率(%)"), errors="coerce").dropna()
                if not roe.empty:
                    data["roe"] = round(float(roe.iloc[0]), 2)
                rev_g = pd.to_numeric(recent.get("主营业务收入增长率(%)"), errors="coerce").dropna()
                if not rev_g.empty:
                    data["revenue_growth"] = round(float(rev_g.iloc[0]), 2)
                profit_g = pd.to_numeric(recent.get("净利润增长率(%)"), errors="coerce").dropna()
                if not profit_g.empty:
                    data["profit_growth"] = round(float(profit_g.iloc[0]), 2)
                debt = pd.to_numeric(recent.get("资产负债率(%)"), errors="coerce").dropna()
                if not debt.empty:
                    data["debt_ratio"] = round(float(debt.iloc[0]), 2)
                gm = pd.to_numeric(recent.get("销售毛利率(%)"), errors="coerce").dropna()
                if not gm.empty:
                    data["gross_margin"] = round(float(gm.iloc[0]), 2)
        except Exception:
            pass

        spot_name = ""
        try:
            spot = _fetch_spot_pe_pb(symbol)
            if spot:
                data["pe"] = spot.get("pe")
                data["pb"] = spot.get("pb")
                spot_name = spot.get("name", "")
        except Exception:
            pass

        industry = ""
        try:
            industry = _fetch_industry(symbol, spot_name)
        except Exception:
            pass

        score, grade, parts = _compute_score(data, industry)

        # PE 单独评分（用于雷达图）
        pe = data.get("pe")
        if pe is not None and pe > 0:
            if pe < 15:
                pe_score = 90
            elif pe < 25:
                pe_score = 70
            elif pe < 40:
                pe_score = 45
            else:
                pe_score = 20
        else:
            pe_score = None

        return {
            "score": score,
            "grade": grade,
            "detail": "；".join(parts) if parts else "数据有限",
            "industry": industry,
            "roe": data.get("roe"),
            "revenue_growth": data.get("revenue_growth"),
            "profit_growth": data.get("profit_growth"),
            "debt_ratio": data.get("debt_ratio"),
            "pe": data.get("pe"),
            "pb": data.get("pb"),
            "gross_margin": data.get("gross_margin"),
            "pe_score": pe_score,
        }
    except Exception as e:
        return {"score": None, "grade": "N/A", "detail": str(e), "pe_score": None}


def _trend_score(up: bool, down: bool, buy: int, sell: int) -> float:
    """趋势评分 0-100"""
    if up:
        base = 75
    elif down:
        base = 25
    else:
        base = 50
    return max(0, min(100, base + (buy - sell) * 8))


def _momentum_score(pct: float, df: pd.DataFrame) -> float:
    """动量评分 0-100"""
    base = 50 + pct * 5
    # 近5日动量
    if len(df) >= 6:
        pct5 = (float(df["close"].iloc[-1]) - float(df["close"].iloc[-6])) / float(df["close"].iloc[-6]) * 100
        base += pct5 * 1.5
    return max(0, min(100, base))


def _strategy_detail(name: str, row: pd.Series) -> str:
    """生成策略细节描述"""
    if name == "ma_cross":
        ms = row.get("ma_short")
        ml = row.get("ma_long")
        if pd.notna(ms) and pd.notna(ml):
            if ms > ml:
                return f"短期均线({ms:.2f})在长期均线({ml:.2f})上方，多头排列"
            else:
                return f"短期均线({ms:.2f})在长期均线({ml:.2f})下方，空头排列"
    elif name == "macd":
        dif = row.get("dif")
        dea = row.get("dea")
        if pd.notna(dif) and pd.notna(dea):
            if dif > dea:
                return f"DIF({dif:.3f}) > DEA({dea:.3f})，金叉状态"
            else:
                return f"DIF({dif:.3f}) < DEA({dea:.3f})，死叉状态"
    elif name == "kdj":
        k = row.get("k")
        d = row.get("d")
        j = row.get("j")
        if pd.notna(k) and pd.notna(d):
            j_str = f"{j:.1f}" if pd.notna(j) else "N/A"
            if k > d:
                return f"K({k:.1f}) > D({d:.1f})，J={j_str}，偏多"
            else:
                return f"K({k:.1f}) < D({d:.1f})，J={j_str}，偏空"
    return "信号正常"


def _build_summary(verdict, verdict_text, close, pct, trend,
                   buy, sell, hold, support, resistance,
                   dist_s, dist_r, tech_score, news_result, fund_result, combined,
                   position_advice=""):
    """生成大白话总结"""
    parts = []

    # 综合判断
    parts.append(f"📊 综合评分 {combined:.0f}/100 → {verdict_text}。")
    if position_advice:
        parts.append(f"💰 仓位建议：{position_advice}。")
    parts.append(f"技术面{tech_score:.0f}分（{buy}多/{sell}空/{hold}中），"
                  f"新闻面{news_result['score'] or 'N/A'}分（{news_result.get('label', 'N/A')}），"
                  f"基本面{fund_result['score'] or 'N/A'}分（{fund_result.get('grade', 'N/A')}级）。")

    # 趋势
    parts.append(f"当前趋势{trend}。")

    # 技术面细节
    if verdict == "BUY":
        if dist_s < 5:
            parts.append(f"⚠️ 当前价距支撑位({support:.2f})仅{dist_s:.1f}%，追高需谨慎。")
        else:
            parts.append(f"当前价距支撑位{dist_s:.1f}%，距阻力位{dist_r:.1f}%，有一定上涨空间。")
    elif verdict == "SELL":
        if dist_r < 5:
            parts.append(f"当前价接近阻力位({resistance:.2f})，上涨空间有限。")
        parts.append("技术面偏弱，注意风险。")

    # 新闻面
    if news_result.get("score") is not None:
        nstats = news_result.get("stats", {})
        if nstats.get("positive", 0) > nstats.get("negative", 0):
            parts.append(f"📰 新闻面偏暖（{nstats['positive']}正/{nstats['negative']}负），市场情绪积极。")
        elif nstats.get("negative", 0) > nstats.get("positive", 0):
            parts.append(f"📰 新闻面偏冷（{nstats['negative']}负/{nstats['positive']}正），需关注负面消息。")

    # 基本面
    if fund_result.get("score") is not None:
        grade = fund_result.get("grade", "C")
        if grade in ("A", "B"):
            parts.append(f"💼 基本面{grade}级，公司质地较好。")
        elif grade in ("D", "E"):
            parts.append(f"⚠️ 基本面{grade}级，公司质地偏弱。")

    # 今日表现
    if pct > 3:
        parts.append(f"📈 今日大涨{pct:.1f}%，注意是否过热。")
    elif pct < -3:
        parts.append(f"📉 今日大跌{pct:.1f}%，注意风险。")

    return " ".join(parts)


# ============================================================
# 候选池筛选与多维评分（供 market_research 每日 AI 审股复用）
# 两阶段筛选：① 快速技术面筛选（并行拉日线）② Top N 补充新闻+基本面评分
# 注：独立「选股」端点已下线（与「今日」页重复），仅保留共享实现
# ============================================================


def _screen_one(symbol: str) -> dict | None:
    """第一阶段：快速技术面筛选。拉日线 + 技术分析，返回评分摘要或 None（不通过）。

    只做本地技术分析（不触网），快；通过条件：tech_score≥55 或 vote_buy≥2。
    """
    end = datetime.now().strftime("%Y-%m-%d")
    start = (datetime.now() - timedelta(days=180)).strftime("%Y-%m-%d")
    try:
        df = get_stock_daily(symbol, start, end)
        if df.empty or len(df) < 30:
            return None
    except Exception:
        return None

    latest = df.iloc[-1]
    prev = df.iloc[-2] if len(df) > 1 else latest
    close = float(latest["close"])
    prev_close = float(prev["close"])
    pct = (close - prev_close) / prev_close * 100 if prev_close else 0.0

    ma5 = float(df["close"].rolling(5).mean().iloc[-1])
    ma20 = float(df["close"].rolling(20).mean().iloc[-1])
    if close > ma5 > ma20:
        trend, regime = "上升趋势", "trend_up"
    elif close < ma5 < ma20:
        trend, regime = "下降趋势", "trend_down"
    else:
        trend, regime = "震荡整理", "range"

    tech = _analyze_technical(df, regime)
    # 通过门槛：偏多倾向
    if tech["tech_score"] < 55 and tech["vote_buy"] < 2:
        return None

    momentum = _momentum_score(pct, df)
    # 支撑/阻力：近 60 日最低/最高（用于买入指引）
    recent_60 = df.tail(60)
    support = float(recent_60["low"].min())
    resistance = float(recent_60["high"].max())
    return {
        "symbol": symbol,
        "close": round(close, 2),
        "pct_change": round(pct, 2),
        "trend": trend,
        "regime": regime,
        "tech_score": tech["tech_score"],
        "vote_buy": tech["vote_buy"],
        "vote_sell": tech["vote_sell"],
        "vote_hold": tech["vote_hold"],
        "signals": tech["signals"],
        "momentum": round(momentum, 1),
        "screen_score": round(tech["tech_score"] * 0.7 + momentum * 0.3, 1),
        "support": round(support, 2),
        "resistance": round(resistance, 2),
    }


def _build_pick_reasons(cand: dict, news: dict, fund: dict) -> list[str]:
    """为候选股生成 2-5 条简短入选理由（技术/趋势/新闻/基本面/信息差）"""
    reasons: list[str] = []
    if cand["vote_buy"] >= 2:
        reasons.append(f"技术面{cand['vote_buy']}多{cand['vote_sell']}空，多头共识")
    elif cand["tech_score"] >= 65:
        reasons.append(f"技术面偏多（{cand['tech_score']}分）")
    if cand["regime"] == "trend_up":
        reasons.append("均线多头排列，上升趋势")
    if cand["pct_change"] > 0:
        reasons.append(f"今日+{cand['pct_change']}%，量价配合")

    if news.get("score") is not None:
        if news["score"] >= 60:
            reasons.append(f"新闻面偏暖（{news.get('label', '偏多')}）")
        elif news["score"] <= 40:
            reasons.append(f"新闻面偏冷（{news.get('label', '偏空')}）")

    if fund.get("grade") in ("A", "B"):
        pe_str = f"，PE={fund.get('pe')}" if fund.get("pe") else ""
        reasons.append(f"基本面{fund['grade']}级{pe_str}")
    elif fund.get("roe") and fund["roe"] >= 15:
        reasons.append(f"ROE={fund['roe']}%")

    srcs = cand.get("sources", [])
    if "lhb" in srcs:
        nb = cand.get("lhb_net_buy")
        if nb is not None and nb > 0:
            reasons.append(f"龙虎榜净买入{nb / 1e8:.2f}亿")
        else:
            reasons.append("近期上龙虎榜")
    if "northbound" in srcs:
        reasons.append("北向资金流入")

    return reasons[:5]


def _enrich_one(cand: dict) -> dict:
    """第二阶段：补充新闻面+基本面，计算综合评分与 verdict，生成理由"""
    symbol = cand["symbol"]
    with ThreadPoolExecutor(max_workers=2) as ex:
        f_news = ex.submit(_fetch_news_sentiment, symbol)
        f_fund = ex.submit(_fetch_fundamental_score, symbol)
        news = f_news.result()
        fund = f_fund.result()

    weights = get_effective_weights()
    if news.get("score") is None:
        weights["tech"] += weights["news"]
        weights["news"] = 0
    if fund.get("score") is None:
        weights["tech"] += weights["fund"]
        weights["fund"] = 0
    combined = (
        cand["tech_score"] * weights["tech"]
        + (news.get("score") or 50) * weights["news"]
        + (fund.get("score") or 50) * weights["fund"]
    )

    cand["news_score"] = news.get("score")
    cand["news_label"] = news.get("label")
    cand["fund_score"] = fund.get("score")
    cand["fund_grade"] = fund.get("grade")
    cand["fund_industry"] = fund.get("industry")
    cand["pe"] = fund.get("pe")
    cand["combined_score"] = round(combined, 1)
    if combined >= 65:
        cand["verdict"] = "BUY"
    elif combined >= 45:
        cand["verdict"] = "HOLD"
    else:
        cand["verdict"] = "SELL"
    cand["reasons"] = _build_pick_reasons(cand, news, fund)
    # 买入指引：仅对 BUY 候选给出明确的"买什么价格区间 + 建议仓位 + 目标/止损"
    if cand["verdict"] == "BUY":
        cand["buy_guidance"] = _build_buy_guidance(cand)
    return cand


def _build_buy_guidance(cand: dict) -> dict:
    """为 BUY 候选生成买入指引：价格区间 / 建议仓位 / 目标价 / 止损价。

    规则（稳健优先，可解释）：
    - 买入区间：支撑位~现价×1.02（回踩支撑买更安全，追高不超 2%）
    - 建议仓位：按综合评分分档，单只上限 20%（鸡蛋不放在一个篮子）
    - 目标价：近 60 日阻力位；止损：近 60 日支撑位（跌破认错）
    """
    close = float(cand.get("close") or 0)
    support = float(cand.get("support") or close * 0.95)
    resistance = float(cand.get("resistance") or close * 1.08)
    score = float(cand.get("combined_score") or 0)

    buy_low = round(max(support, close * 0.97), 2)
    buy_high = round(close * 1.02, 2)
    if buy_low > buy_high:  # 支撑高于现价时退化为现价附近
        buy_low = round(close * 0.99, 2)

    if score >= 85:
        position_pct = 20
    elif score >= 75:
        position_pct = 15
    else:
        position_pct = 10

    # 目标价：阻力位与 +12% 空间取较低者（避免 60 日极端高点失真）
    target = round(min(resistance, close * 1.12), 2)
    # 止损：支撑位下方与 -8% 取较高者（避免 60 日极端低点导致止损过宽失真）
    stop = round(max(support * 0.98, close * 0.92), 2)
    if stop >= close:  # 极端情形兜底：止损必须低于现价
        stop = round(close * 0.92, 2)

    return {
        "price_low": buy_low,
        "price_high": buy_high,
        "position_pct": position_pct,
        "target_price": target,
        "stop_loss": stop,
        "note": f"建议在 ¥{buy_low}~¥{buy_high} 分批买入，单只仓位不超过 {position_pct}%；"
                f"目标看 ¥{target}，跌破 ¥{stop} 止损离场",
    }


# ============================================================
# 自选预警（功能 C）
# 扫描当前用户的自选股，逐只做技术面分析，标注 BUY 信号和触发条件
# 复用 _analyze_technical / _momentum_score，但不走 _screen_one 门槛（全量返回）
# ============================================================

def _alert_one(symbol: str) -> dict | None:
    """扫描单只自选股的技术信号（全量返回，不过门槛）。

    与 _screen_one 区别：所有股票都返回（用于让用户看到自选股全景），
    额外计算 alert + alert_reasons 标注触发预警的条件。
    """
    end = datetime.now().strftime("%Y-%m-%d")
    start = (datetime.now() - timedelta(days=180)).strftime("%Y-%m-%d")
    try:
        df = get_stock_daily(symbol, start, end)
        if df.empty or len(df) < 30:
            return None
    except Exception:
        return None

    latest = df.iloc[-1]
    prev = df.iloc[-2] if len(df) > 1 else latest
    close = float(latest["close"])
    prev_close = float(prev["close"])
    pct = (close - prev_close) / prev_close * 100 if prev_close else 0.0

    ma5 = float(df["close"].rolling(5).mean().iloc[-1])
    ma20 = float(df["close"].rolling(20).mean().iloc[-1])
    ma60 = df["close"].rolling(60).mean().iloc[-1] if len(df) >= 60 else None
    if close > ma5 > ma20:
        trend, regime = "上升趋势", "trend_up"
    elif close < ma5 < ma20:
        trend, regime = "下降趋势", "trend_down"
    else:
        trend, regime = "震荡整理", "range"

    tech = _analyze_technical(df, regime)
    momentum = _momentum_score(pct, df)

    # 预警触发条件（任一即 alert=True）
    alert_reasons: list[str] = []
    if tech["vote_buy"] >= 2:
        alert_reasons.append(f"技术面 {tech['vote_buy']} 多共识")
    # 检查近 3 日是否出现 5/20 均线金叉
    if len(df) >= 23:
        ma_short = df["close"].rolling(5).mean()
        ma_long = df["close"].rolling(20).mean()
        for i in range(-3, 0):
            idx = len(df) + i
            if idx < 1:
                continue
            prev_diff = ma_short.iloc[idx - 1] - ma_long.iloc[idx - 1]
            curr_diff = ma_short.iloc[idx] - ma_long.iloc[idx]
            if pd.notna(prev_diff) and pd.notna(curr_diff) and prev_diff <= 0 < curr_diff:
                alert_reasons.append("5/20 均线近 3 日金叉")
                break
    # 放量上涨（今日成交量 > 5日均量 1.5 倍 且 涨幅 > 0）
    if "volume" in df.columns and len(df) >= 6:
        vol_today = float(df["volume"].iloc[-1])
        vol_avg5 = float(df["volume"].tail(6).head(5).mean())
        if vol_avg5 > 0 and vol_today > vol_avg5 * 1.5 and pct > 0:
            alert_reasons.append(f"放量上涨（量比 {vol_today/vol_avg5:.1f}）")
    # 突破 20 日新高
    if len(df) >= 21:
        high_20 = float(df["high"].tail(21).head(20).max())
        if close > high_20:
            alert_reasons.append("突破 20 日新高")

    # 综合评分（简化：技术面 70% + 动量 30%）
    combined = tech["tech_score"] * 0.7 + momentum * 0.3
    if combined >= 65:
        verdict = "BUY"
    elif combined >= 45:
        verdict = "HOLD"
    else:
        verdict = "SELL"

    alert = len(alert_reasons) > 0 or verdict == "BUY"

    # 关键价位（20 日窗口）
    recent_20 = df.tail(20)
    support = float(recent_20["low"].min())
    resistance = float(recent_20["high"].max())

    return {
        "symbol": symbol,
        "close": round(close, 2),
        "pct_change": round(pct, 2),
        "trend": trend,
        "regime": regime,
        "tech_score": tech["tech_score"],
        "vote_buy": tech["vote_buy"],
        "vote_sell": tech["vote_sell"],
        "vote_hold": tech["vote_hold"],
        "signals": tech["signals"],
        "momentum": round(momentum, 1),
        "combined_score": round(combined, 1),
        "verdict": verdict,
        "alert": alert,
        "alert_reasons": alert_reasons,
        "support": round(support, 2),
        "resistance": round(resistance, 2),
        "ma5": round(ma5, 2),
        "ma20": round(ma20, 2),
        "ma60": round(float(ma60), 2) if ma60 is not None and pd.notna(ma60) else None,
    }


@router.get("/recommend/watchlist-alert")
@limiter.limit("20/hour")
def watchlist_alert(
    request: Request,
    user: CurrentUser = Depends(get_current_user),
):
    """自选预警：扫描当前用户自选股，逐只做技术面分析，标注 BUY 信号股

    复用 _analyze_technical 的三策略投票，并额外检测：
    - 5/20 均线近 3 日金叉
    - 放量上涨（量比 > 1.5）
    - 突破 20 日新高

    返回所有自选股的技术面快照（按 alert 优先 + combined_score 降序），
    前端高亮 alert=True 的项。
    """
    from app.db import get_conn
    db = get_conn()
    try:
        rows = db.execute(
            "SELECT symbol, name FROM watchlist WHERE user_id = ? ORDER BY added_at DESC",
            (user.id,),
        ).fetchall()
    finally:
        db.close()

    if not rows:
        return {
            "items": [],
            "total": 0,
            "buy_count": 0,
            "alert_count": 0,
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

    items = [dict(r) for r in rows]
    results: list[dict] = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        fut_to_item = {ex.submit(_alert_one, it["symbol"]): it for it in items}
        for fut in as_completed(fut_to_item):
            it = fut_to_item[fut]
            try:
                res = fut.result()
            except Exception:
                res = None
            if not res:
                continue
            res["name"] = it["name"]
            results.append(res)

    # 排序：alert 优先，其次 BUY/HOLD/SELL，再按 combined_score 降序
    verdict_order = {"BUY": 0, "HOLD": 1, "SELL": 2}
    results.sort(
        key=lambda x: (
            0 if x.get("alert") else 1,
            verdict_order.get(x.get("verdict", "HOLD"), 1),
            -x.get("combined_score", 0),
        )
    )

    buy_count = sum(1 for r in results if r.get("verdict") == "BUY")
    alert_count = sum(1 for r in results if r.get("alert"))

    return {
        "items": results,
        "total": len(results),
        "buy_count": buy_count,
        "alert_count": alert_count,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
