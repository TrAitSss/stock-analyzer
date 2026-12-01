"""自选股管理 API - per-user 隔离（SQLite）"""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query

from app.auth import CurrentUser, get_current_user
from app.data.akshare_loader import search_stocks
from app.db import get_conn

router = APIRouter(prefix="/api", tags=["watchlist"])


@router.get("/watchlist")
def list_watchlist(user: CurrentUser = Depends(get_current_user)):
    """获取当前用户的自选股列表"""
    db = get_conn()
    try:
        rows = db.execute(
            "SELECT symbol, name, added_at FROM watchlist WHERE user_id = ? ORDER BY added_at DESC",
            (user.id,),
        ).fetchall()
        return {
            "items": [dict(r) for r in rows],
            "total": len(rows),
        }
    finally:
        db.close()


@router.post("/watchlist")
def add_watchlist(
    symbol: str = Query(..., description="股票代码"),
    name: str = Query("", description="股票名称"),
    user: CurrentUser = Depends(get_current_user),
):
    """添加自选股到当前用户列表"""
    if not name:
        # 通过代码自动查名称
        df = search_stocks(symbol)
        if not df.empty:
            row = df[df["code"] == symbol]
            if not row.empty:
                name = str(row.iloc[0]["name"])
    if not name:
        name = symbol

    db = get_conn()
    try:
        db.execute(
            "INSERT INTO watchlist (user_id, symbol, name, added_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(user_id, symbol) DO UPDATE SET name=excluded.name",
            (user.id, symbol, name, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )
        db.commit()
        return {"status": "ok", "symbol": symbol, "name": name}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()


@router.delete("/watchlist/{symbol}")
def remove_watchlist(symbol: str, user: CurrentUser = Depends(get_current_user)):
    """从当前用户列表删除自选股"""
    db = get_conn()
    try:
        db.execute(
            "DELETE FROM watchlist WHERE user_id = ? AND symbol = ?",
            (user.id, symbol),
        )
        db.commit()
        return {"status": "ok", "symbol": symbol}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        db.close()
