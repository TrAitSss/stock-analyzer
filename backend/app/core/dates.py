"""统一日期/时间助手（2026-10-01 收敛自 market_research/learning/market_scanner/recommend_track 四份拷贝）

服务器在海外，系统时区可能是 UTC——一律用显式北京时间（UTC+8，无夏令时），
避免"今天"随系统时区漂移 8 小时（market_research 原注释记载的坑）。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

_BJT = timezone(timedelta(hours=8))


def beijing_now() -> datetime:
    """返回北京时间（naive datetime，供 strftime/窗口判断使用）。"""
    return datetime.now(_BJT).replace(tzinfo=None)


def today() -> str:
    return beijing_now().strftime("%Y-%m-%d")


def now_ts() -> str:
    return beijing_now().strftime("%Y-%m-%d %H:%M:%S")
