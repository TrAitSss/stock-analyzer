# -*- coding: utf-8 -*-
"""股林大会选手选股总览（只读 arena 导出的静态数据，不碰引擎与 arena.db）。

数据源：ARENA_SITE_DATA（生产 /www/wwwroot/arena/site/data）
  latest.json          选手净值/收益/排名
  players.json         当前持仓与现金
  decisions/<date>.json 当日目标权重与成交

只读文件而非直连 arena.db：避免跨服务耦合与加锁风险；导出失败时前端提示无数据，
不影响 arena 自己结算。
"""
import json
import logging
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query

from app.auth import CurrentUser, get_current_user
from app.core.config import ARENA_SITE_DATA
from app.db import get_conn
from app.services.market_research import today as beijing_today
from app.services.player_view import views_for

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/arena", tags=["arena"])

SENTINEL_W = 0.0005  # 目标权重 ≤ 此值视为清仓指令（哨兵仓用 0.0001）
REAL_POS_W = 0.005   # 持仓市值占净值 < 0.5% 视为哨兵残余（10 只 1 手合计约 1.6%）


def _read(rel: str):
    p = Path(ARENA_SITE_DATA) / rel
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        log.warning("[arena] 读取 %s 失败: %s", rel, type(e).__name__)
        return None


@router.get("/picks")
def get_picks(user: CurrentUser = Depends(get_current_user)):
    """选手今日选股总览：按票聚合，谁选了、合计多少仓。"""
    latest = _read("latest.json")
    if not latest:
        raise HTTPException(404, "股林大会数据尚未生成")
    date = latest.get("date")
    dec = _read(f"decisions/{date}.json") or {}
    snap_doc = _read("players.json") or {}
    snap_map = {p["id"]: p for p in (snap_doc.get("players") or [])}
    dec_map = {d["player_id"]: d for d in (dec.get("decisions") or [])}

    stocks: dict = {}
    for pid, d in dec_map.items():
        for t in (d.get("targets") or []):
            try:
                w = float(t.get("weight") or 0)
            except (TypeError, ValueError):
                continue
            if w <= SENTINEL_W:
                continue
            s = stocks.setdefault(t["symbol"], {
                "symbol": t["symbol"], "name": t.get("name") or "",
                "holders": [], "total_weight": 0.0})
            s["holders"].append(pid)
            s["total_weight"] += w

    out = sorted(stocks.values(), key=lambda x: (-len(x["holders"]), -x["total_weight"]))
    for s in out:
        s["total_weight"] = round(s["total_weight"], 4)
        s["conviction"] = len(s["holders"])

    players = []
    for p in (latest.get("players") or []):
        pid = p.get("id")
        snap = snap_map.get(pid) or {}
        d = dec_map.get(pid) or {}
        tg = [t for t in (d.get("targets") or [])
              if float(t.get("weight") or 0) > SENTINEL_W]
        # 哨兵仓（清仓残余，权重 0.0001）不算持仓：否则「目标 0 只 · 持仓 10 只」自相矛盾
        # 注意：positions.weight 是「市值/净值」（每只约 0.16%），不是目标权重 0.0001
        positions = snap.get("positions") or []
        real_pos = [x for x in positions
                    if float(x.get("weight") or 0) >= REAL_POS_W]
        players.append({
            "id": pid, "name": p.get("name"), "color": p.get("color"),
            "kind": p.get("kind"), "rank": p.get("rank"),
            "nav": p.get("nav"), "pnl_pct": p.get("pnl_pct"),
            "day_ret": p.get("day_ret"),
            "comment": d.get("comment") or p.get("comment") or "",
            "cash": snap.get("cash"),
            "n_positions": len(real_pos),
            "n_sentinel": len(positions) - len(real_pos),
            "n_targets": len(tg),
            "trades": d.get("trades") or [],
        })

    return {"date": date, "players": players, "stocks": out,
            "bench": latest.get("bench"), "index": latest.get("index")}


@router.get("/view")
def get_view(symbol: str = Query(..., min_length=1, max_length=12),
             user: CurrentUser = Depends(get_current_user)):
    """单票选手视角（诊股页用）：按选手规则判断这只票会不会被买。"""
    digits = "".join(ch for ch in symbol if ch.isdigit())
    sym = digits[-6:] if len(digits) >= 6 else symbol.strip()
    date = beijing_today()
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT verdict FROM market_research_daily WHERE date=? AND symbol=?",
            (date, sym)).fetchone()
        res = views_for(conn, date, [{
            "symbol": sym, "verdict": row["verdict"] if row else None}])
    finally:
        conn.close()
    v = (res.get("items") or {}).get(sym) or {}
    return {
        "date": date, "symbol": sym,
        "rank": v.get("rank"), "score": v.get("score"),
        "in_top10": bool(v.get("in_top10")),
        "players": {k: v.get(k) for k in
                    ("gatekeeper", "factorv2", "factor", "picker")},
        "gate": res.get("gate") or {},
    }
