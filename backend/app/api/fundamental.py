"""基本面分析 API - 获取 PE/PB/ROE/营收增速等财务指标"""
from __future__ import annotations

import time
import traceback

import akshare as ak
import pandas as pd
from fastapi import APIRouter, Query

router = APIRouter(prefix="/api", tags=["fundamental"])

# 高杠杆行业：负债率高是行业特性（存款/准备金/合约负债计入负债），不按通用阈值扣分
HIGH_LEVERAGE_INDUSTRIES = ("银行", "保险", "证券", "多元金融", "金融")


def _fetch_financial_indicator(symbol: str) -> pd.DataFrame:
    """获取财务分析指标（ROE/增长率/负债率等）"""
    last_err = None
    for attempt in range(3):
        try:
            df = ak.stock_financial_analysis_indicator(symbol=symbol, start_year="2022")
            if df is not None and not df.empty:
                return df
        except Exception as e:
            last_err = e
            time.sleep(1)
    if last_err:
        raise last_err
    return pd.DataFrame()


def _fetch_financial_abstract(symbol: str) -> pd.DataFrame:
    """获取财务摘要（营收/净利润等）"""
    last_err = None
    for attempt in range(3):
        try:
            df = ak.stock_financial_abstract(symbol=symbol)
            if df is not None and not df.empty:
                return df
        except Exception as e:
            last_err = e
            time.sleep(1)
    if last_err:
        raise last_err
    return pd.DataFrame()


def _fetch_spot_pe_pb(symbol: str) -> dict:
    """尝试从实时行情获取 PE/PB（可能失败）"""
    try:
        df = ak.stock_zh_a_spot_em()
        if df is not None and not df.empty:
            row = df[df["代码"] == symbol]
            if not row.empty:
                r = row.iloc[0]
                return {
                    "pe": _safe_float(r.get("市盈率-动态")),
                    "pb": _safe_float(r.get("市净率")),
                    "total_mv": _safe_float(r.get("总市值")),
                    "circ_mv": _safe_float(r.get("流通市值")),
                    "name": str(r.get("名称", "")),
                }
    except Exception:
        pass
    return {}


def _fetch_industry(symbol: str, name: str = "") -> str:
    """获取股票所属行业，含金融业名称兜底

    优先 stock_individual_info_em（不稳）；失败则用股票名称推断金融业
    （名称优先取实时行情，再回退到 stock_info_a_code_name 静态列表）。
    """
    for _ in range(2):
        try:
            df = ak.stock_individual_info_em(symbol=symbol)
            if df is not None and not df.empty:
                row = df[df["item"] == "行业"]
                if not row.empty:
                    val = str(row.iloc[0]["value"]).strip()
                    if val:
                        return val
        except Exception:
            time.sleep(0.5)
    # 兜底1：用传入的名称（来自实时行情）
    ind = _industry_from_name(name)
    if ind:
        return ind
    # 兜底2：用 stock_info_a_code_name 静态列表取名称（稳定）
    try:
        df = ak.stock_info_a_code_name()
        if df is not None and not df.empty:
            row = df[df["code"] == symbol]
            if not row.empty:
                return _industry_from_name(str(row.iloc[0].get("name", "")))
    except Exception:
        pass
    return ""


def _industry_from_name(name: str) -> str:
    """根据股票名称推断金融业子类（当行业接口失效时的兜底）"""
    if not name:
        return ""
    if "银行" in name:
        return "银行"
    if "证券" in name or "券商" in name:
        return "证券"
    if "保险" in name:
        return "保险"
    if "金融" in name:
        return "多元金融"
    return ""


def _safe_float(val) -> float | None:
    try:
        if pd.isna(val):
            return None
        return round(float(val), 2)
    except Exception:
        return None


@router.get("/fundamental")
def get_fundamental(
    symbol: str = Query(..., description="股票代码，如 000001"),
):
    """获取个股基本面数据 + 评分"""
    result = {
        "symbol": symbol,
        "industry": "",
        "roe": None,
        "revenue_growth": None,
        "profit_growth": None,
        "debt_ratio": None,
        "pe": None,
        "pb": None,
        "gross_margin": None,
        "net_margin": None,
        "revenue": None,
        "net_profit": None,
        "score": 0,
        "grade": "C",
        "detail": "",
        "summary": "",
    }

    # === 1. 财务指标 ===
    try:
        df_ind = _fetch_financial_indicator(symbol)
        if not df_ind.empty:
            # 取最近4期
            recent = df_ind.head(4)
            # ROE（净资产收益率）
            roe_vals = pd.to_numeric(recent.get("净资产收益率(%)"), errors="coerce").dropna()
            if not roe_vals.empty:
                result["roe"] = round(float(roe_vals.iloc[0]), 2)

            # 营收增长率
            rev_g = pd.to_numeric(recent.get("主营业务收入增长率(%)"), errors="coerce").dropna()
            if not rev_g.empty:
                result["revenue_growth"] = round(float(rev_g.iloc[0]), 2)

            # 净利润增长率
            profit_g = pd.to_numeric(recent.get("净利润增长率(%)"), errors="coerce").dropna()
            if not profit_g.empty:
                result["profit_growth"] = round(float(profit_g.iloc[0]), 2)

            # 资产负债率
            debt = pd.to_numeric(recent.get("资产负债率(%)"), errors="coerce").dropna()
            if not debt.empty:
                result["debt_ratio"] = round(float(debt.iloc[0]), 2)

            # 毛利率/净利率
            gm = pd.to_numeric(recent.get("销售毛利率(%)"), errors="coerce").dropna()
            if not gm.empty:
                result["gross_margin"] = round(float(gm.iloc[0]), 2)
            nm = pd.to_numeric(recent.get("销售净利率(%)"), errors="coerce").dropna()
            if not nm.empty:
                result["net_margin"] = round(float(nm.iloc[0]), 2)
    except Exception as e:
        result["detail"] = f"财务指标获取失败: {e}。"

    # === 2. 财务摘要（营收/净利润绝对值）===
    try:
        df_abs = _fetch_financial_abstract(symbol)
        if not df_abs.empty:
            # 取归母净利润和营业总收入
            profit_row = df_abs[df_abs["指标"] == "归母净利润"]
            rev_row = df_abs[df_abs["指标"] == "营业总收入"]
            if not profit_row.empty:
                # 第3列开始是日期数据
                vals = profit_row.iloc[0, 2:].dropna()
                if not vals.empty:
                    result["net_profit"] = round(float(vals.iloc[0]) / 1e8, 2)  # 转为亿元
            if not rev_row.empty:
                vals = rev_row.iloc[0, 2:].dropna()
                if not vals.empty:
                    result["revenue"] = round(float(vals.iloc[0]) / 1e8, 2)  # 转为亿元
    except Exception:
        pass

    # === 3. PE/PB（实时行情，可能失败）===
    spot_name = ""
    try:
        spot = _fetch_spot_pe_pb(symbol)
        if spot:
            result["pe"] = spot.get("pe")
            result["pb"] = spot.get("pb")
            result["total_mv"] = spot.get("total_mv")
            result["circ_mv"] = spot.get("circ_mv")
            spot_name = spot.get("name", "")
    except Exception:
        pass

    # === 4. 行业识别（用于按行业调整评分阈值；接口失效时用股票名称兜底）===
    try:
        result["industry"] = _fetch_industry(symbol, spot_name)
    except Exception:
        pass

    # === 5. 评分 ===
    score, grade, detail_parts = _compute_score(result, result.get("industry", ""))
    result["score"] = score
    result["grade"] = grade
    if not result["detail"]:
        result["detail"] = "；".join(detail_parts) if detail_parts else "数据有限"
    else:
        result["detail"] += "；".join(detail_parts)
    result["summary"] = _build_summary(result)

    return result


def _compute_score(data: dict, industry: str = "") -> tuple[int, str, list[str]]:
    """基本面综合评分（0-100），返回 (score, grade, detail_parts)

    industry 用于按行业调整负债率阈值（银行/保险等高杠杆行业不按通用标准扣分）。
    """
    score = 50  # 基础分
    parts = []
    if industry:
        parts.append(f"行业：{industry}")

    # ROE 评分（满分20）
    roe = data.get("roe")
    if roe is not None:
        if roe >= 20:
            score += 20
            parts.append(f"ROE={roe}%（优秀）")
        elif roe >= 15:
            score += 15
            parts.append(f"ROE={roe}%（良好）")
        elif roe >= 10:
            score += 10
            parts.append(f"ROE={roe}%（一般）")
        elif roe >= 5:
            score += 5
            parts.append(f"ROE={roe}%（偏弱）")
        else:
            score -= 5
            parts.append(f"ROE={roe}%（较差）")

    # 营收增速（满分15）
    rev_g = data.get("revenue_growth")
    if rev_g is not None:
        if rev_g >= 20:
            score += 15
            parts.append(f"营收增{rev_g}%（高增长）")
        elif rev_g >= 10:
            score += 10
            parts.append(f"营收增{rev_g}%（稳健）")
        elif rev_g >= 0:
            score += 5
            parts.append(f"营收增{rev_g}%（低速）")
        else:
            score -= 10
            parts.append(f"营收降{abs(rev_g)}%（负增长）")

    # 净利润增速（满分15）
    profit_g = data.get("profit_growth")
    if profit_g is not None:
        if profit_g >= 30:
            score += 15
            parts.append(f"利润增{profit_g}%（高增）")
        elif profit_g >= 15:
            score += 10
            parts.append(f"利润增{profit_g}%（稳增）")
        elif profit_g >= 0:
            score += 5
            parts.append(f"利润增{profit_g}%（微增）")
        else:
            score -= 10
            parts.append(f"利润降{abs(profit_g)}%（下滑）")

    # 资产负债率（满分10，按行业调整阈值）
    debt = data.get("debt_ratio")
    if debt is not None:
        if industry and any(ind in industry for ind in HIGH_LEVERAGE_INDUSTRIES):
            # 高杠杆行业（银行/保险/证券等）：存款/准备金计入负债，高负债为常态
            if debt < 85:
                score += 10
                parts.append(f"负债率{debt}%（{industry}低杠杆，健康）")
            elif debt < 92:
                score += 8
                parts.append(f"负债率{debt}%（{industry}业正常）")
            elif debt < 95:
                score += 5
                parts.append(f"负债率{debt}%（{industry}业略高）")
            else:
                score += 2
                parts.append(f"负债率{debt}%（{industry}业偏高）")
        else:
            if debt < 40:
                score += 10
                parts.append(f"负债率{debt}%（健康）")
            elif debt < 60:
                score += 5
                parts.append(f"负债率{debt}%（适中）")
            else:
                score -= 5
                parts.append(f"负债率{debt}%（偏高）")

    # PE 估值（满分10）
    pe = data.get("pe")
    if pe is not None and pe > 0:
        if pe < 15:
            score += 10
            parts.append(f"PE={pe}（低估）")
        elif pe < 25:
            score += 7
            parts.append(f"PE={pe}（合理）")
        elif pe < 40:
            score += 3
            parts.append(f"PE={pe}（偏高）")
        else:
            score -= 5
            parts.append(f"PE={pe}（高估）")

    score = max(0, min(100, score))

    if score >= 80:
        grade = "A"
    elif score >= 65:
        grade = "B"
    elif score >= 50:
        grade = "C"
    elif score >= 35:
        grade = "D"
    else:
        grade = "E"

    return score, grade, parts


def _build_summary(data: dict) -> str:
    """生成基本面大白话总结"""
    parts = []
    grade = data.get("grade", "C")
    score = data.get("score", 0)

    grade_map = {
        "A": "优秀",
        "B": "良好",
        "C": "一般",
        "D": "偏弱",
        "E": "较差",
    }
    parts.append(f"📊 基本面评级：{grade}（{grade_map.get(grade, '一般')}），综合评分 {score}/100。")

    detail_parts = []
    roe = data.get("roe")
    if roe is not None:
        detail_parts.append(f"ROE {roe}%")
    rev_g = data.get("revenue_growth")
    if rev_g is not None:
        detail_parts.append(f"营收增速 {rev_g}%")
    profit_g = data.get("profit_growth")
    if profit_g is not None:
        detail_parts.append(f"利润增速 {profit_g}%")
    pe = data.get("pe")
    if pe is not None and pe > 0:
        detail_parts.append(f"PE {pe}")

    if detail_parts:
        parts.append("关键指标：" + "、".join(detail_parts) + "。")

    if grade in ("A", "B"):
        parts.append("公司基本面较好，具备长期投资价值。")
    elif grade == "C":
        parts.append("基本面中规中矩，需结合技术面和行业判断。")
    else:
        parts.append("基本面较弱，投资需谨慎。")

    return " ".join(parts)
