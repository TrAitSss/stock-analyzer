"""风险仪表盘 API - 大盘环境判断 + 市场风险预警"""
from __future__ import annotations

import time
from datetime import datetime, timedelta

import akshare as ak
import pandas as pd
from fastapi import APIRouter, Query

router = APIRouter(prefix="/api", tags=["risk"])


def _fetch_index(symbol: str = "sh000001", days: int = 250) -> pd.DataFrame:
    """获取指数日线数据"""
    last_err = None
    for attempt in range(3):
        try:
            df = ak.stock_zh_index_daily(symbol=symbol)
            if df is not None and not df.empty:
                return df.tail(days).reset_index(drop=True)
        except Exception as e:
            last_err = e
            time.sleep(1)
    if last_err:
        raise last_err
    return pd.DataFrame()


@router.get("/risk/dashboard")
def get_risk_dashboard():
    """市场风险仪表盘：大盘趋势 + 波动率 + 均线位置 + 综合风险等级"""
    try:
        df = _fetch_index("sh000001", 250)
    except Exception as e:
        return {"error": f"获取指数数据失败: {e}"}

    if df.empty or len(df) < 60:
        return {"error": "指数数据不足"}

    latest = df.iloc[-1]
    close = float(latest["close"])
    date = str(latest["date"])

    # === 1. 均线系统 ===
    ma5 = float(df["close"].rolling(5).mean().iloc[-1])
    ma20 = float(df["close"].rolling(20).mean().iloc[-1])
    ma60 = float(df["close"].rolling(60).mean().iloc[-1])
    ma120 = float(df["close"].rolling(120).mean().iloc[-1]) if len(df) >= 120 else None
    ma250 = float(df["close"].rolling(250).mean().iloc[-1]) if len(df) >= 250 else None

    # === 2. 趋势判断 ===
    above_ma5 = close > ma5
    above_ma20 = close > ma20
    above_ma60 = close > ma60
    above_ma120 = close > ma120 if ma120 else None
    above_ma250 = close > ma250 if ma250 else None

    bull_count = sum(1 for x in [above_ma5, above_ma20, above_ma60, above_ma120, above_ma250] if x)

    if above_ma5 and above_ma20 and above_ma60:
        trend = "多头排列 📈"
        trend_score = 2
    elif not above_ma5 and not above_ma20 and not above_ma60:
        trend = "空头排列 📉"
        trend_score = -2
    else:
        trend = "震荡整理 ➡️"
        trend_score = 0

    # === 3. 波动率（近20日年化）===
    returns = df["close"].pct_change().dropna().tail(20)
    volatility = float(returns.std() * (252 ** 0.5) * 100) if not returns.empty else 0

    # === 4. 近期涨跌幅 ===
    pct_5d = ((close - float(df["close"].iloc[-6])) / float(df["close"].iloc[-6]) * 100) if len(df) >= 6 else 0
    pct_20d = ((close - float(df["close"].iloc[-21])) / float(df["close"].iloc[-21]) * 100) if len(df) >= 21 else 0
    pct_60d = ((close - float(df["close"].iloc[-61])) / float(df["close"].iloc[-61]) * 100) if len(df) >= 61 else 0

    # === 4.5 近60日回撤（距60日高点，Hermes 三级预警 -15/-20/-25%）===
    recent_60 = df.tail(60)
    high_60 = float(recent_60["high"].max())
    drawdown_pct = (close - high_60) / high_60 * 100  # 负值
    drawdown_abs = abs(drawdown_pct)
    if drawdown_abs >= 25:
        drawdown_level = "red"
        drawdown_warn = f"⚠️ 距60日高点回撤 {drawdown_abs:.1f}%，超过 -25% 红色预警线"
    elif drawdown_abs >= 20:
        drawdown_level = "orange"
        drawdown_warn = f"⚠️ 距60日高点回撤 {drawdown_abs:.1f}%，超过 -20% 橙色预警线"
    elif drawdown_abs >= 15:
        drawdown_level = "yellow"
        drawdown_warn = f"⚠️ 距60日高点回撤 {drawdown_abs:.1f}%，超过 -15% 黄色预警线"
    else:
        drawdown_level = "green"
        drawdown_warn = f"距60日高点回撤 {drawdown_abs:.1f}%，未触发预警"

    # === 5. 市场温度计 ===
    # 5日/20日均线偏离
    dist_ma5 = (close - ma5) / ma5 * 100
    dist_ma20 = (close - ma20) / ma20 * 100
    dist_ma60 = (close - ma60) / ma60 * 100

    # === 6. 综合风险等级 ===
    risk_score = 50  # 基础分

    # 趋势贡献
    risk_score += trend_score * 10

    # 波动率贡献
    if volatility > 30:
        risk_score -= 15
    elif volatility > 20:
        risk_score -= 8
    elif volatility < 10:
        risk_score += 5

    # 短期涨跌幅（5日跌幅过大=风险高）
    if pct_5d < -5:
        risk_score -= 10
    elif pct_5d > 5:
        risk_score += 5

    # 均线位置
    if bull_count >= 4:
        risk_score += 10
    elif bull_count <= 1:
        risk_score -= 10

    risk_score = max(0, min(100, risk_score))

    if risk_score >= 70:
        risk_level = "LOW"
        risk_text = "低风险"
        risk_color = "green"
        action = "市场情绪偏暖，可以正常操作，但不宜追高"
    elif risk_score >= 50:
        risk_level = "MEDIUM"
        risk_text = "中等风险"
        risk_color = "yellow"
        action = "市场震荡，控制仓位，等待信号明确"
    elif risk_score >= 30:
        risk_level = "HIGH"
        risk_text = "高风险"
        risk_color = "orange"
        action = "市场偏弱，轻仓操作，注意止损"
    else:
        risk_level = "EXTREME"
        risk_text = "极高风险"
        risk_color = "red"
        action = "市场风险极大，建议空仓观望"

    # === 7. 指标详情 ===
    indicators = []
    indicators.append({"name": "均线趋势", "value": trend, "good": trend_score > 0})
    indicators.append({"name": "20日年化波动率", "value": f"{volatility:.1f}%", "good": volatility < 20})
    indicators.append({"name": "5日涨跌", "value": f"{pct_5d:+.1f}%", "good": pct_5d > -3})
    indicators.append({"name": "20日涨跌", "value": f"{pct_20d:+.1f}%", "good": pct_20d > -5})
    indicators.append({"name": "60日涨跌", "value": f"{pct_60d:+.1f}%", "good": pct_60d > -10})
    indicators.append({"name": "均线多头数", "value": f"{bull_count}/5", "good": bull_count >= 3})
    indicators.append({"name": "距MA20", "value": f"{dist_ma20:+.1f}%", "good": abs(dist_ma20) < 5})
    indicators.append({"name": "距MA60", "value": f"{dist_ma60:+.1f}%", "good": dist_ma60 > -5})
    indicators.append({"name": "距60日高点回撤", "value": f"{drawdown_abs:.1f}%", "good": drawdown_abs < 15})

    return {
        "date": date,
        "index": "上证指数",
        "close": round(close, 2),
        "ma": {
            "ma5": round(ma5, 2),
            "ma20": round(ma20, 2),
            "ma60": round(ma60, 2),
            "ma120": round(ma120, 2) if ma120 else None,
            "ma250": round(ma250, 2) if ma250 else None,
        },
        "trend": trend,
        "volatility": round(volatility, 2),
        "pct_change": {
            "5d": round(pct_5d, 2),
            "20d": round(pct_20d, 2),
            "60d": round(pct_60d, 2),
        },
        "dist_ma": {
            "ma5": round(dist_ma5, 2),
            "ma20": round(dist_ma20, 2),
            "ma60": round(dist_ma60, 2),
        },
        "risk_score": risk_score,
        "risk_level": risk_level,
        "risk_text": risk_text,
        "risk_color": risk_color,
        "action": action,
        "drawdown": {
            "pct": round(drawdown_abs, 2),
            "level": drawdown_level,
            "warning": drawdown_warn,
            "high_60": round(high_60, 2),
        },
        "indicators": indicators,
        "summary": _build_summary(close, trend, volatility, pct_5d, pct_20d, risk_text, action, drawdown_abs, drawdown_warn),
    }


def _build_summary(close, trend, vol, pct5, pct20, risk_text, action, drawdown_abs=0, drawdown_warn="") -> str:
    parts = []
    parts.append(f"🌡️ 大盘当前{trend}，上证指数收于{close:.0f}点。")
    parts.append(f"20日年化波动率{vol:.1f}%，近5日{'涨' if pct5 >= 0 else '跌'}{abs(pct5):.1f}%，近20日{'涨' if pct20 >= 0 else '跌'}{abs(pct20):.1f}%。")
    if drawdown_warn:
        parts.append(drawdown_warn + "。")
    parts.append(f"综合评估：{risk_text}。{action}。")
    return " ".join(parts)
