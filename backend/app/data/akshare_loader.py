"""A股数据获取模块 - 基于 akshare，带本地 parquet 缓存"""
from __future__ import annotations

import datetime as dt
import socket
from pathlib import Path

import akshare as ak
import pandas as pd

from app.core.config import CACHE_DIR, CACHE_TTL_DAYS

# 2026-10-15 事故根治（ADR-074 续）：akshare 内部的 requests **不设 timeout**——对端异常
# 断开（TCP CLOSE-WAIT 但不发 TLS close_notify）时 recv 永久阻塞 → 审股线程挂死 9h+
# （10-12/10-15 两次实测，kill -9 才能清除；取证：ss 显示挂起进程持有 2 个 CLOSE-WAIT
# 连接、23 线程全 futex_wait、CPU 时间冻结）。socket.setdefaulttimeout 给所有**未显式
# 设超时**的 socket 一个 30s 硬兜底；显式传 timeout 的调用（如 llm.chat 的 60s、
# push 的 urllib 15s）由 requests/urllib 自行 settimeout，不受本默认值影响。
# 本模块是所有 akshare 调用的必经入口（服务进程 / 手动补跑脚本 / verify 回填均 import
# 它），故设在此处即全局生效。超时抛 socket.timeout → _fetch_with_fallback 捕获后
# 走降级链（东财 → 旧缓存），审股不再整体挂死。
socket.setdefaulttimeout(30)

# 2026-10-16 更正（ADR-074 续二）：昨天的 setdefaulttimeout **实测无效**——10-16 09:00
# 审股再次挂死 3 轮（看门狗按设计中止重试，但重试同样挂死），服务进程持有 5 个
# CLOSE-WAIT，而 setdefaulttimeout 代码确认在场。根因：urllib3 在请求路径上**显式管理
# socket 超时**（requests 不传 timeout → urllib3 用自己的 sentinel/None 显式 settimeout），
# 进程默认值被覆盖。10-15 傍晚第 3 次补跑成功是行情源恰好恢复的运气，不是修复生效。
# 真正可靠的根治：在 requests 层 monkey-patch——Session.request 是 requests 一切调用
# （requests.get/post 顶层函数、akshare 内部直调、Session 复用连接）的必经点，
# 只对**未显式传 timeout** 的调用注入 30s，显式传了的（llm.chat 60s 等）原样保留。
import requests as _rq

_rq_orig_request = _rq.Session.request


def _rq_request_with_default_timeout(self, method, url, **kwargs):
    if kwargs.get("timeout") is None:
        kwargs["timeout"] = 30
    return _rq_orig_request(self, method, url, **kwargs)


_rq.Session.request = _rq_request_with_default_timeout


def _cache_path(symbol: str) -> Path:
    return CACHE_DIR / f"{symbol}.parquet"


def _cache_valid(path: Path) -> bool:
    if not path.exists():
        return False
    age = dt.datetime.now() - dt.datetime.fromtimestamp(path.stat().st_mtime)
    return age.days < CACHE_TTL_DAYS


def get_stock_daily(symbol: str, start: str, end: str) -> pd.DataFrame:
    """获取个股日线行情（前复权）。

    Args:
        symbol: 股票代码，如 "000001"（不含交易所前缀）
        start: 起始日期 "YYYY-MM-DD"
        end:   结束日期 "YYYY-MM-DD"

    Returns:
        DataFrame columns: date, open, high, low, close, volume, amount, pct_change

    Note:
        优先用新浪源（ak.stock_zh_a_daily），海外 IP 友好；
        东财源（ak.stock_zh_a_hist）在国内服务器稳定，但海外 IP 会被风控 RST。
        两者列名不同，_normalize 统一处理。
        健壮性：数据源间歇抖动（ConnectionError）时回退旧缓存兜底，避免诊股 500。
    """
    cache_file = _cache_path(symbol)
    df = None
    stale_df = None  # 旧缓存（可能过期/日期不覆盖），拉取失败时兜底用
    if cache_file.exists():
        try:
            stale_df = pd.read_parquet(cache_file)
        except Exception:
            stale_df = None
        if _cache_valid(cache_file) and stale_df is not None and not stale_df.empty:
            cmin, cmax = stale_df["date"].min(), stale_df["date"].max()
            if cmin <= start and cmax >= end and len(stale_df) >= 60:
                df = stale_df
    if df is None:
        try:
            df = _fetch_with_fallback(symbol, start, end)
        except Exception:
            df = pd.DataFrame()  # 双源都失败不再抛异常（见 _fetch_with_fallback）
        if df.empty:
            # 拉取失败 → 回退旧缓存（数据可能非最新，但避免诊股 500）
            if stale_df is not None and not stale_df.empty and len(stale_df) >= 60:
                import sys
                print(f"[akshare] 拉取失败回退旧缓存 ({symbol})", file=sys.stderr)
                df = stale_df
        elif len(df) >= 60:
            # 只有行数足够才写缓存；先写临时文件再原子替换，避免并发进程读到半写文件（审查修复）
            try:
                tmp = Path(str(cache_file) + ".tmp")
                df.to_parquet(tmp, index=False)
                tmp.replace(cache_file)
            except Exception:
                pass  # 缓存写失败不阻塞主流程

    # 日期过滤
    if df is not None and not df.empty:
        df = df[(df["date"] >= start) & (df["date"] <= end)].reset_index(drop=True)
    return df if df is not None else pd.DataFrame()


def _fetch_with_fallback(symbol: str, start: str, end: str) -> pd.DataFrame:
    """优先新浪源（海外友好），失败回退东财源（国内友好）。

    两个数据源的差异：
      - 新浪 stock_zh_a_daily: symbol 需带 sz/sh 前缀，列名英文，无 pct_change（需自算）
      - 东财 stock_zh_a_hist:   symbol 纯数字，列名中文，含 涨跌幅
    """
    start_digit = start.replace("-", "")
    end_digit = end.replace("-", "")

    # --- 尝试 1: 新浪源（海外 IP 友好）---
    try:
        # 2026-10-11 修复：920xxx 属北交所；原实现只有 sh/sz 两分支 → 北交所全部查错市场。
        # 顺序须先 bj（含 92）再 sh（含 9）。
        prefix = "bj" if symbol.startswith(("4", "8", "92")) else ("sh" if symbol.startswith(("6", "9")) else "sz")
        raw = ak.stock_zh_a_daily(
            symbol=f"{prefix}{symbol}",
            adjust="qfq",
            start_date=start_digit,
            end_date=end_digit,
        )
        if raw is not None and not raw.empty:
            return _normalize(raw)
    except Exception as e:
        import sys
        print(f"[akshare] 新浪源失败 ({symbol}): {e}", file=sys.stderr)

    # --- 尝试 2: 东财源（带重试，国内 IP 才通）---
    import time
    for attempt in range(3):
        try:
            raw = ak.stock_zh_a_hist(
                symbol=symbol,
                period="daily",
                adjust="qfq",
                start_date=start_digit,
                end_date=end_digit,
            )
            if raw is not None and not raw.empty:
                return _normalize(raw)
        except Exception:
            time.sleep(1)
    # 双源都失败：返回空（由 get_stock_daily 回退旧缓存或走上层友好错误），不 raise
    return pd.DataFrame()


def _normalize(raw: pd.DataFrame) -> pd.DataFrame:
    """统一列名和类型（兼容东财源中文列名 + 新浪源英文列名）"""
    col_map = {
        # 东财源（中文）
        "日期": "date",
        "开盘": "open",
        "收盘": "close",
        "最高": "high",
        "最低": "low",
        "成交量": "volume",
        "成交额": "amount",
        "涨跌幅": "pct_change",
        # 新浪源（英文，已是无所谓）
        "outstanding_share": "outstanding_share",
        "turnover": "turnover",
    }
    df = raw.rename(columns=col_map)
    keep = [c for c in ["date", "open", "close", "high", "low", "volume", "amount", "pct_change"]
            if c in df.columns]
    df = df[keep].copy()
    # date 统一为字符串（新浪源返回 datetime.date，东财源返回字符串）
    df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
    for c in ["open", "close", "high", "low", "volume", "amount", "pct_change"]:
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    # 新浪源无 pct_change，自己算（今日收盘 vs 昨日收盘）
    if "pct_change" not in df.columns or df["pct_change"].isna().all():
        df["pct_change"] = df["close"].pct_change() * 100
        df["pct_change"] = df["pct_change"].fillna(0.0)
    return df


def search_stocks(keyword: str = "") -> pd.DataFrame:
    """搜索A股股票列表"""
    cache_file = CACHE_DIR / "_stock_list.parquet"
    if not _cache_valid(cache_file):
        try:
            df = ak.stock_info_a_code_name()
            df.to_parquet(cache_file, index=False)
        except Exception:
            if cache_file.exists():
                df = pd.read_parquet(cache_file)
            else:
                return pd.DataFrame(columns=["code", "name"])
    else:
        df = pd.read_parquet(cache_file)

    if keyword:
        # 2026-09-20 修复：str.contains 默认 regex=True 且 keyword 未转义 → 用户在搜索框输入
        # `(`/`[`/`*` 等正则元字符会抛 re.error，而 /api/stocks 与添加自选均无 try → 直接 500。
        # 搜索框语义本就是"字面子串"，故显式 regex=False（同时也避免了 ReDoS 类输入）。
        mask = (df["code"].str.contains(keyword, na=False, regex=False)
                | df["name"].str.contains(keyword, na=False, regex=False))
        df = df[mask]
    return df.reset_index(drop=True)
