"""券商持仓同步 API - 接收本地脚本上传的同花顺持仓/委托/资金，存 SQLite（per-user 隔离）

数据流：
  本地 Windows (broker_sync/sync.py GUI 小软件, easytrader 读同花顺)
       ↓ POST /api/broker/sync-all (带 X-Sync-Token = 该用户的 sync_token)
              payload: {positions, orders, balance}
  服务器 (本模块) → 按 X-Sync-Token 反查 user → SQLite per-user 表
       ↓ GET /api/broker/positions  (cookie 鉴权, 含 balance 概要)
       ↓ GET /api/broker/orders
       ↓ GET /api/broker/balance
       ↓ GET /api/broker/client (下载小软件 exe, 无需登录)
  前端持仓 tab

表结构：每次 sync 全量替换该用户的持仓/委托（最新的同花顺截图就是真相）。
broker_balance 按 user_id 一行（per-user）。
"""
from __future__ import annotations

import csv
import io
import json
import struct
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Header, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.auth import CurrentUser, get_current_user, resolve_user_by_sync_token
from app.db import get_conn

router = APIRouter(prefix="/api/broker", tags=["broker"])

# 小软件 exe 存放路径：backend/data/stock_sync_client.exe
# 由 broker_sync/build_exe.py 打包后部署到此
CLIENT_EXE_PATH = Path(__file__).resolve().parent.parent / "data" / "stock_sync_client.exe"


# ============================================================
# 数据模型
# ============================================================

class PositionItem(BaseModel):
    symbol: str = Field(..., description="股票代码，如 600519")
    name: str = Field("", description="股票名称")
    volume: int = Field(..., description="总持仓（股）")
    can_sell: int = Field(0, description="可卖（股）")
    cost: float | None = Field(None, description="成本价")
    current_price: float | None = Field(None, description="现价")
    pnl: float | None = Field(None, description="浮动盈亏（元）")
    pnl_pct: float | None = Field(None, description="浮动盈亏比例（%）")


class OrderItem(BaseModel):
    symbol: str = Field(..., description="股票代码")
    name: str = Field("", description="股票名称")
    side: str = Field("unknown", description="买卖方向：buy/sell/unknown")
    price: float | None = Field(None, description="委托价/成交均价")
    volume: int = Field(0, description="委托数量")
    filled_volume: int = Field(0, description="成交数量")
    status: str = Field("", description="委托状态，如 已成/已成/废单")
    time: str = Field("", description="委托/成交时间")
    order_id: str = Field("", description="合同编号")


class BalanceItem(BaseModel):
    total_asset: float | None = Field(None, description="总资产")
    available: float | None = Field(None, description="可用资金")
    frozen: float | None = Field(None, description="冻结资金")
    market_value: float | None = Field(None, description="证券市值")
    pnl_today: float | None = Field(None, description="今日盈亏")


class SyncRequest(BaseModel):
    source: str = Field("ths", description="数据来源，如同花顺")
    positions: list[PositionItem] = Field(default_factory=list)
    orders: list[OrderItem] = Field(default_factory=list, description="今日委托/成交")
    balance: BalanceItem | None = Field(None, description="账户资金")


# ============================================================
# 落库
# ============================================================

def _save_sync(db, user_id: int, payload: SyncRequest, synced_at: str) -> dict:
    """统一的同步落库逻辑：持仓 + 委托 + 资金（全量替换该用户的数据）"""
    # 1. 持仓（全量替换该用户）
    db.execute("DELETE FROM broker_positions WHERE user_id = ?", (user_id,))
    total_pnl = 0.0
    for p in payload.positions:
        pnl = p.pnl or 0.0
        total_pnl += pnl
        db.execute("""
            INSERT INTO broker_positions
                (user_id, symbol, name, volume, can_sell, cost, current_price, pnl, pnl_pct, synced_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            user_id, p.symbol, p.name, p.volume, p.can_sell,
            p.cost, p.current_price, p.pnl, p.pnl_pct, synced_at,
        ))

    # 2. 委托（全量替换该用户）
    db.execute("DELETE FROM broker_orders WHERE user_id = ?", (user_id,))
    for o in payload.orders:
        db.execute("""
            INSERT INTO broker_orders
                (user_id, order_id, symbol, name, side, price, volume, filled_volume, status, time, synced_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            user_id, o.order_id, o.symbol, o.name, o.side, o.price, o.volume,
            o.filled_volume, o.status, o.time, synced_at,
        ))

    # 3. 资金（per-user 一行，upsert）
    bal = payload.balance
    if bal is not None:
        db.execute("""
            INSERT OR REPLACE INTO broker_balance
                (user_id, total_asset, available, frozen, market_value, pnl_today, synced_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            user_id, bal.total_asset, bal.available, bal.frozen,
            bal.market_value, bal.pnl_today, synced_at,
        ))

    # 4. 同步日志（per-user）
    db.execute("""
        INSERT OR REPLACE INTO broker_sync_log (user_id, synced_at, source, position_count, total_pnl, raw_payload)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (
        user_id, synced_at, payload.source, len(payload.positions), round(total_pnl, 2),
        json.dumps(payload.model_dump(), ensure_ascii=False, default=str)[:8000],
    ))

    db.commit()
    return {
        "ok": True,
        "synced_at": synced_at,
        "position_count": len(payload.positions),
        "order_count": len(payload.orders),
        "total_pnl": round(total_pnl, 2),
        "balance": bal.model_dump() if bal else None,
    }


# ============================================================
# 同步端点（小软件专用，X-Sync-Token 鉴权 → 反查 user）
# ============================================================

def _do_sync(payload: SyncRequest, x_sync_token: str) -> dict:
    """通用同步逻辑：按 X-Sync-Token 反查用户后落库。"""
    user = resolve_user_by_sync_token(x_sync_token)  # 未匹配抛 401
    # 毫秒精度：broker_sync_log 主键含 synced_at，秒级同秒多次同步会互相覆盖
    synced_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")
    db = get_conn()
    try:
        return _save_sync(db, user.id, payload, synced_at)
    finally:
        db.close()


@router.post("/sync")
def sync_positions(
    payload: SyncRequest,
    x_sync_token: str = Header(default="", alias="X-Sync-Token"),
):
    """接收本地脚本上传的持仓/委托/资金快照（全量替换该用户数据）

    兼容旧版 client（只传 positions），也支持新版 client（传 positions + orders + balance）。
    """
    return _do_sync(payload, x_sync_token)


@router.post("/sync-all", summary="小软件专用：一次同步持仓/委托/资金")
def sync_all(
    payload: SyncRequest,
    x_sync_token: str = Header(default="", alias="X-Sync-Token"),
):
    """GUI 小软件专用端点（语义与 /sync 一致，便于客户端区分）"""
    return _do_sync(payload, x_sync_token)


# ============================================================
# 网页 CSV 上传（家人友好：同花顺导出 CSV → 网页上传，需登录）
# ============================================================

def _normalize_csv_row(raw: dict) -> PositionItem:
    """同 sync.py 的 normalize_position，把同花顺 CSV 字段映射为 PositionItem"""
    def _get(*keys) -> Any:
        for k in keys:
            if k in raw and raw[k] not in (None, "", "--"):
                return raw[k]
        return None

    def _to_float(v) -> float | None:
        if v is None:
            return None
        try:
            return float(str(v).replace(",", "").replace("%", "").strip())
        except (ValueError, TypeError):
            return None

    def _to_int(v) -> int:
        if v is None:
            return 0
        try:
            return int(float(str(v).replace(",", "").strip()))
        except (ValueError, TypeError):
            return 0

    symbol = str(_get("证券代码", "股票代码", "code", "symbol") or "").strip()
    if symbol.startswith(("sh", "sz", "SH", "SZ")):
        symbol = symbol[2:]

    return PositionItem(
        symbol=symbol,
        name=str(_get("证券名称", "股票名称", "name") or "").strip(),
        volume=_to_int(_get("股票余额", "持仓量", "volume", "总持仓")),
        can_sell=_to_int(_get("可用余额", "可卖量", "can_sell", "可用")),
        cost=_to_float(_get("成本价", "cost")),
        current_price=_to_float(_get("当前价", "最新价", "current_price", "现价")),
        pnl=_to_float(_get("浮动盈亏", "盈亏", "pnl")),
        pnl_pct=_to_float(_get("盈亏比例(%)", "盈亏比例", "pnl_pct", "盈亏(%)")),
    )


def _parse_csv_bytes(content: bytes) -> list[PositionItem]:
    """解析同花顺导出的 CSV（gbk/utf-8 自动检测，tab/逗号分隔符自动检测）"""
    text = None
    for encoding in ("utf-8-sig", "utf-8", "gbk"):
        try:
            text = content.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("无法解码 CSV（尝试 gbk/utf-8 均失败）")

    delimiter = "\t" if "\t" in text[:2000] else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    items = []
    for row in reader:
        try:
            p = _normalize_csv_row(row)
            if p.symbol:
                items.append(p)
        except Exception:
            continue
    return items


# ============================================================
# 钱龙经典版 .xls 二进制 TLV 解析器
# 钱龙导出的 .xls 是自有二进制格式（非标准 Excel BIFF），格式：
#   记录: type(1B) + 0x00(1B) + length(u16) + payload(length bytes)
#     type=0x04 字符串: payload = row(u16) + field(u16) + 3 zero bytes + vlen(1B) + vdata(vlen, GBK)
#     type=0x03 浮点  : payload = row(u16) + field(u16) + 3 zero bytes + double(8B)
#     type=0x09       : 文件/表头标记（length 通常为 4）
#     type=0x0a       : 文件结束标记（length=0）
# 持仓查询文件含两张表（用空行分隔）：
#   资金表 row0=表头/row1=数据: 序号/币种/资金余额/可用资金/总资产/总市值/股票总盈亏
#   持仓表 row3=表头/row4+=数据: 序号/证券代码/证券名称/当前数量/可卖数量/最新价/最新市值/
#                                成本价/成本金额/参考盈亏/盈亏比例(%)/买入冻结/卖出冻结/
#                                在途买入/在途卖出/股东代码/交易市场
# ============================================================

def _qianlong_to_float(v: Any) -> float | None:
    if v is None:
        return None
    try:
        return float(str(v).replace(",", "").replace("%", "").strip())
    except (ValueError, TypeError):
        return None


def _qianlong_to_int(v: Any) -> int:
    if v is None:
        return 0
    try:
        return int(float(str(v).replace(",", "").strip()))
    except (ValueError, TypeError):
        return 0


def _parse_qianlong_xls(content: bytes) -> tuple[list[PositionItem], BalanceItem | None]:
    """解析钱龙经典版导出的 .xls（自有二进制 TLV 格式）

    返回 (positions, balance)。balance 可能为 None（文件中无资金行时）。
    """
    n = len(content)
    cells: dict[int, dict[int, str]] = {}
    offset = 0
    while offset + 4 <= n:
        rtype = content[offset]
        # content[offset+1] 固定为 0x00
        length = struct.unpack("<H", content[offset + 2 : offset + 4])[0]
        if length == 0:
            # type=0x09 (表头标记) 或 type=0x0a (文件结束) 都可能 length=0
            # 也可能是记录间的零填充，统一跳过 4 字节
            offset += 4
            continue
        if offset + 4 + length > n:
            break
        payload = content[offset + 4 : offset + 4 + length]
        offset += 4 + length
        if rtype != 0x04 or len(payload) < 4:
            # 只关心字符串记录；浮点记录（0x03）实际未在样本中观察到，
            # 数值字段都以字符串形式存储（如 "14.870"），无需处理
            continue
        row = struct.unpack("<H", payload[0:2])[0]
        field = struct.unpack("<H", payload[2:4])[0]
        rest = payload[4:]
        # rest = 3 zero bytes + vlen(1B) + vdata(vlen, GBK)
        if len(rest) < 4:
            continue
        vlen = rest[3]
        if vlen == 0 or 4 + vlen > len(rest):
            cells.setdefault(row, {})[field] = ""
            continue
        try:
            val = rest[4 : 4 + vlen].decode("gbk")
        except UnicodeDecodeError:
            continue
        cells.setdefault(row, {})[field] = val

    # 识别表头行
    positions: list[PositionItem] = []
    balance: BalanceItem | None = None

    def _col(header: dict[int, str], data: dict[int, str], name: str) -> str | None:
        for k, v in header.items():
            if v == name:
                return data.get(k)
        return None

    for row_idx, fields in cells.items():
        # 资金表头（含 "资金余额"），下一行是数据
        if "资金余额" in fields.values():
            data = cells.get(row_idx + 1, {})
            if data:
                balance = BalanceItem(
                    total_asset=_qianlong_to_float(_col(fields, data, "总资产")),
                    available=_qianlong_to_float(_col(fields, data, "可用资金")),
                    frozen=None,  # 钱龙资金表无冻结字段
                    market_value=_qianlong_to_float(_col(fields, data, "总市值")),
                    pnl_today=_qianlong_to_float(_col(fields, data, "股票总盈亏")),
                )
            continue
        # 持仓表头（含 "证券代码"），后续行是数据直到空行
        if "证券代码" in fields.values():
            for dr_idx in range(row_idx + 1, row_idx + 200):
                data = cells.get(dr_idx)
                if not data:
                    break
                symbol = str(_col(fields, data, "证券代码") or "").strip()
                if not symbol or not symbol[0].isdigit():
                    break  # 不是数据行（可能是分隔行/汇总行）
                positions.append(
                    PositionItem(
                        symbol=symbol,
                        name=str(_col(fields, data, "证券名称") or "").strip(),
                        volume=_qianlong_to_int(_col(fields, data, "当前数量")),
                        can_sell=_qianlong_to_int(_col(fields, data, "可卖数量")),
                        cost=_qianlong_to_float(_col(fields, data, "成本价")),
                        current_price=_qianlong_to_float(_col(fields, data, "最新价")),
                        pnl=_qianlong_to_float(_col(fields, data, "参考盈亏")),
                        pnl_pct=_qianlong_to_float(_col(fields, data, "盈亏比例(%)")),
                    )
                )
            break  # 只取第一个持仓表

    return positions, balance


def _parse_xlsx_bytes(content: bytes) -> tuple[list[PositionItem], BalanceItem | None]:
    """解析标准 .xlsx（钱龙也支持导出 xlsx，是标准 OOXML）。

    把每个 sheet 的行转成 dict（首行为表头），用 _normalize_csv_row 映射。
    若某行看起来像资金表头（含"资金余额"），单独提取 balance。
    """
    try:
        from openpyxl import load_workbook
    except ImportError:
        raise ValueError("服务器未装 openpyxl，无法解析 .xlsx")

    wb = load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    positions: list[PositionItem] = []
    balance: BalanceItem | None = None

    for ws in wb.worksheets:
        rows_iter = ws.iter_rows(values_only=True)
        try:
            header_row = next(rows_iter)
        except StopIteration:
            continue
        if not header_row:
            continue
        header = [str(h).strip() if h is not None else "" for h in header_row]
        is_balance_sheet = "资金余额" in header
        is_position_sheet = "证券代码" in header or "股票代码" in header
        for raw_row in rows_iter:
            if not raw_row or all(v is None for v in raw_row):
                continue
            row_dict = {header[i]: ("" if i >= len(raw_row) or raw_row[i] is None else str(raw_row[i]))
                        for i in range(len(header))}
            if is_balance_sheet and ("总资产" in row_dict or "可用资金" in row_dict):
                def _f(name):
                    v = row_dict.get(name)
                    return _qianlong_to_float(v)
                balance = BalanceItem(
                    total_asset=_f("总资产"),
                    available=_f("可用资金"),
                    frozen=_f("冻结资金"),
                    market_value=_f("总市值") or _f("证券市值"),
                    pnl_today=_f("股票总盈亏") or _f("今日盈亏"),
                )
                continue
            if is_position_sheet:
                try:
                    p = _normalize_csv_row(row_dict)
                    if p.symbol:
                        positions.append(p)
                except Exception:
                    continue

    return positions, balance


@router.post("/upload-csv")
async def upload_csv(
    file: UploadFile = File(...),
    user: CurrentUser = Depends(get_current_user),
):
    """网页上传持仓文件（全量替换该用户持仓，需登录）

    支持格式：
      - .csv: 同花顺导出（gbk/utf-8 自动检测）
      - .xls: 钱龙经典版导出（自有二进制 TLV 格式，含资金+持仓两张表）
      - .xlsx: 钱龙或其他软件导出的标准 Excel

    家人操作流程：
      - 同花顺: 持仓页 → 右键 → 导出数据 → CSV → 上传
      - 钱龙  : 持仓查询 → 导出 .xls/.xlsx → 上传
    """
    fname = (file.filename or "").lower()
    content = await file.read()
    if len(content) > 2 * 1024 * 1024:
        raise HTTPException(400, "文件过大（>2MB），请确认导出的是持仓数据")

    # 按扩展名 + 文件头 magic 分发解析器
    items: list[PositionItem]
    balance: BalanceItem | None = None
    source = "csv_upload"

    is_qianlong_binary = (
        len(content) >= 4
        and content[0] in (0x09, 0x04, 0x03)
        and content[1] == 0x00
    )
    is_xlsx_zip = len(content) >= 4 and content[:4] == b"PK\x03\x04"

    try:
        if fname.endswith(".xls") and is_qianlong_binary:
            items, balance = _parse_qianlong_xls(content)
            source = "qianlong_xls"
        elif fname.endswith(".xlsx") or is_xlsx_zip:
            items, balance = _parse_xlsx_bytes(content)
            source = "xlsx_upload"
        elif fname.endswith(".csv") or not (is_qianlong_binary or is_xlsx_zip):
            items = _parse_csv_bytes(content)
            balance = None
        else:
            raise HTTPException(400, "不支持的文件格式（请上传 .csv/.xls/.xlsx）")
    except ValueError as e:
        raise HTTPException(400, str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, f"解析失败：{e}")

    if not items:
        raise HTTPException(400, "文件中未解析出任何持仓（请确认导出的是持仓数据，而非自选股/行情）")

    # 毫秒精度：broker_sync_log 主键含 synced_at，秒级同秒多次同步会互相覆盖
    synced_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")
    db = get_conn()
    try:
        # 全量替换该用户持仓
        db.execute("DELETE FROM broker_positions WHERE user_id = ?", (user.id,))
        # balance: 有则 upsert，无则清空（避免新持仓配旧资金错位展示）
        if balance is None:
            db.execute("DELETE FROM broker_balance WHERE user_id = ?", (user.id,))
        total_pnl = 0.0
        for p in items:
            pnl = p.pnl or 0.0
            total_pnl += pnl
            db.execute("""
                INSERT INTO broker_positions
                    (user_id, symbol, name, volume, can_sell, cost, current_price, pnl, pnl_pct, synced_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                user.id, p.symbol, p.name, p.volume, p.can_sell,
                p.cost, p.current_price, p.pnl, p.pnl_pct, synced_at,
            ))

        if balance is not None:
            db.execute("""
                INSERT OR REPLACE INTO broker_balance
                    (user_id, total_asset, available, frozen, market_value, pnl_today, synced_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                user.id, balance.total_asset, balance.available, balance.frozen,
                balance.market_value, balance.pnl_today, synced_at,
            ))

        db.execute("""
            INSERT OR REPLACE INTO broker_sync_log (user_id, synced_at, source, position_count, total_pnl, raw_payload)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (
            user.id, synced_at, source, len(items), round(total_pnl, 2),
            json.dumps({"filename": file.filename, "count": len(items),
                        "balance": balance.model_dump() if balance else None})[:8000],
        ))

        db.commit()
        return {
            "ok": True,
            "synced_at": synced_at,
            "count": len(items),
            "total_pnl": round(total_pnl, 2),
            "filename": file.filename,
            "source": source,
            "balance": balance.model_dump() if balance else None,
        }
    finally:
        db.close()


# ============================================================
# 读取端点（cookie 鉴权，per-user）
# ============================================================

@router.get("/positions")
def get_positions(user: CurrentUser = Depends(get_current_user)):
    """返回当前用户最新持仓快照（含资金概要，便于前端一次拉取展示）"""
    db = get_conn()
    try:
        rows = db.execute("""
            SELECT symbol, name, volume, can_sell, cost, current_price, pnl, pnl_pct, synced_at
            FROM broker_positions
            WHERE user_id = ?
            ORDER BY (pnl_pct IS NULL), pnl_pct DESC
        """, (user.id,)).fetchall()

        # 资金概要（可能为空）
        bal_row = db.execute("""
            SELECT total_asset, available, frozen, market_value, pnl_today, synced_at
            FROM broker_balance WHERE user_id = ?
        """, (user.id,)).fetchone()
        balance = dict(bal_row) if bal_row else None

        if not rows:
            return {
                "items": [], "total": 0, "synced_at": None,
                "total_pnl": 0.0, "total_market_value": 0.0,
                "total_cost": 0.0, "total_pnl_pct": 0.0,
                "balance": balance,
            }

        synced_at = rows[0]["synced_at"]
        items = [dict(r) for r in rows]

        total_pnl = sum((r["pnl"] or 0.0) for r in rows)
        total_mv = sum((r["current_price"] or 0.0) * r["volume"] for r in rows)
        total_cost = sum((r["cost"] or 0.0) * r["volume"] for r in rows)

        return {
            "items": items,
            "total": len(items),
            "synced_at": synced_at,
            "total_pnl": round(total_pnl, 2),
            "total_market_value": round(total_mv, 2),
            "total_cost": round(total_cost, 2),
            "total_pnl_pct": round(total_pnl / total_cost * 100, 2) if total_cost else 0.0,
            "balance": balance,
        }
    finally:
        db.close()


@router.get("/orders")
def get_orders(limit: int = Query(200, ge=1, le=1000), user: CurrentUser = Depends(get_current_user)):
    """返回当前用户今日委托/成交流水（按时间倒序）"""
    db = get_conn()
    try:
        rows = db.execute("""
            SELECT order_id, symbol, name, side, price, volume, filled_volume, status, time, synced_at
            FROM broker_orders
            WHERE user_id = ?
            ORDER BY synced_at DESC, time DESC
            LIMIT ?
        """, (user.id, limit)).fetchall()
        items = [dict(r) for r in rows]
        return {
            "items": items,
            "total": len(items),
            "synced_at": items[0]["synced_at"] if items else None,
        }
    finally:
        db.close()


@router.get("/balance")
def get_balance(user: CurrentUser = Depends(get_current_user)):
    """返回当前用户最新资金概要"""
    db = get_conn()
    try:
        row = db.execute("""
            SELECT total_asset, available, frozen, market_value, pnl_today, synced_at
            FROM broker_balance WHERE user_id = ?
        """, (user.id,)).fetchone()
        return dict(row) if row else {"total_asset": None, "available": None,
                                       "frozen": None, "market_value": None,
                                       "pnl_today": None, "synced_at": None}
    finally:
        db.close()


@router.get("/client")
def download_client():
    """下载同花顺持仓同步小软件（exe，无需登录）

    小软件由 broker_sync/build_exe.py 打包，部署到 backend/data/stock_sync_client.exe。
    家人在网站上点"下载同步助手"即可下载，双击运行无需安装 Python。
    """
    if not CLIENT_EXE_PATH.exists():
        raise HTTPException(
            404,
            "小软件尚未部署。请先在 Windows 上运行 broker_sync/build_exe.py 打包，"
            "并将生成的 stock_sync_client.exe 复制到 backend/data/ 目录。"
        )
    return FileResponse(
        path=str(CLIENT_EXE_PATH),
        media_type="application/octet-stream",
        filename="同花顺持仓同步.exe",
    )


@router.get("/client-info")
def client_info():
    """返回小软件的元信息（前端用来显示下载按钮状态）"""
    exists = CLIENT_EXE_PATH.exists()
    size_mb = round(CLIENT_EXE_PATH.stat().st_size / 1024 / 1024, 1) if exists else None
    mtime = datetime.fromtimestamp(CLIENT_EXE_PATH.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S") if exists else None
    return {
        "available": exists,
        "size_mb": size_mb,
        "updated_at": mtime,
        "filename": "同花顺持仓同步.exe",
        "download_url": "/api/broker/client",
    }


@router.get("/sync-log")
def get_sync_log(limit: int = Query(20, ge=1, le=100), user: CurrentUser = Depends(get_current_user)):
    """返回当前用户最近的同步记录"""
    db = get_conn()
    try:
        rows = db.execute("""
            SELECT synced_at, source, position_count, total_pnl
            FROM broker_sync_log
            WHERE user_id = ?
            ORDER BY synced_at DESC
            LIMIT ?
        """, (user.id, limit)).fetchall()
        return {"items": [dict(r) for r in rows]}
    finally:
        db.close()


@router.delete("/positions")
def clear_positions(user: CurrentUser = Depends(get_current_user)):
    """手动清空当前用户持仓（需登录）"""
    db = get_conn()
    try:
        db.execute("DELETE FROM broker_positions WHERE user_id = ?", (user.id,))
        db.commit()
        return {"ok": True, "cleared_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    finally:
        db.close()
