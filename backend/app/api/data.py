"""数据相关 API"""
from __future__ import annotations

import pandas as pd
from fastapi import APIRouter, Query

from app.data.akshare_loader import get_stock_daily, search_stocks

router = APIRouter(prefix="/api", tags=["data"])


@router.get("/stocks")
def list_stocks(keyword: str = Query("", description="按代码或名称搜索")):
    df = search_stocks(keyword)
    if df.empty:
        return {"items": [], "total": 0}
    items = df.head(50).to_dict(orient="records")
    return {"items": items, "total": len(df)}


@router.get("/stock/{symbol}/kline")
def get_kline(
    symbol: str,
    start: str = Query(..., description="起始日期 YYYY-MM-DD"),
    end: str = Query(..., description="结束日期 YYYY-MM-DD"),
):
    try:
        df = get_stock_daily(symbol, start, end)
    except Exception as e:
        return {"items": [], "count": 0, "error": f"行情获取失败: {e}"}
    if df.empty:
        return {"items": [], "count": 0}
    return {"items": df.to_dict(orient="records"), "count": len(df)}
