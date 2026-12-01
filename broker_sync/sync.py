"""同花顺持仓同步助手 - 本地 Windows 运行

工作流：
  1. 通过 easytrader 连接同花顺下单客户端 (xiadan.exe)
  2. 读取 user.position 持仓 + user.balance 资金 + 今日委托/成交
  3. 转换为标准格式，POST 到服务器 /api/broker/sync-all
  4. 服务器存 SQLite，前端持仓 tab 展示

依赖（本地 Windows，非服务器）：
  pip install easytrader requests python-dotenv
  # easytrader 会自动装 pywinauto；如需验证码识别还需装 tesseract + pytesseract

配置（按优先级）：
  1. 编译期注入（client_config.py，PyInstaller 打包时由 build_exe.py 生成）
  2. broker_sync/.env 文件（开发模式）
  3. 环境变量 BROKER_SERVER_URL / BROKER_SYNC_TOKEN

用法：
  GUI 模式（家人双击即用，默认）：
    sync.exe                       # 双击启动 GUI
    python sync.py                 # GUI 模式

  命令行模式（开发者/定时任务）：
    python sync.py --mode auto --no-gui     # easytrader 自动同步
    python sync.py --mode csv --csv-path positions.csv --no-gui
    python sync.py --mode mock --no-gui     # 假数据测试上传链路
    python sync.py --probe                  # 探测同花顺窗口（不读取/上传）
    python sync.py --mode auto --dry-run    # 读取但不上传

定时：用 Windows 任务计划程序每天 15:30 收盘后运行：
  schtasks /Create /SC DAILY /TN "StockSync" /TR "python e:\\FDE\\stock-analyzer\\broker_sync\\sync.py --no-gui" /ST 15:30
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
import traceback
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

# ============================================================
# 配置：编译期注入优先，fallback 到 .env
# ============================================================
# PyInstaller 打包时由 build_exe.py 生成 client_config.py（同目录）
# 该文件含 SERVER_URL / SYNC_TOKEN / XIADAN_PATH 三个常量
try:
    from client_config import SERVER_URL as _CFG_SERVER_URL
    from client_config import SYNC_TOKEN as _CFG_TOKEN
    from client_config import XIADAN_PATH as _CFG_XIADAN
except ImportError:
    _CFG_SERVER_URL = None
    _CFG_TOKEN = None
    _CFG_XIADAN = None

load_dotenv(Path(__file__).parent / ".env")

SERVER_URL = (
    os.getenv("BROKER_SERVER_URL")
    or _CFG_SERVER_URL
    or os.getenv("SERVER_URL", "http://191.40.37.246:8080")
).rstrip("/")

SYNC_TOKEN = os.getenv("BROKER_SYNC_TOKEN") or _CFG_TOKEN or ""

XIADAN_PATH = (
    os.getenv("XIADAN_PATH")
    or _CFG_XIADAN
    or r"C:\同花顺\xiadan.exe"
)


# ============================================================
# 持仓数据结构
# ============================================================

def normalize_position(raw: dict) -> dict:
    """把 easytrader / CSV 的原始字段映射为后端 PositionItem 格式

    easytrader 同花顺持仓常见字段名（不同版本略有差异）：
      证券代码 / 股票代码 → symbol
      证券名称 / 股票名称 → name
      股票余额 / 持仓量   → volume
      可用余额 / 可卖量   → can_sell
      成本价             → cost
      当前价 / 最新价     → current_price
      浮动盈亏           → pnl
      盈亏比例(%)        → pnl_pct
    """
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
    # 去掉可能的市场前缀（如 sh/sz）
    if symbol.startswith(("sh", "sz", "SH", "SZ")):
        symbol = symbol[2:]

    return {
        "symbol": symbol,
        "name": str(_get("证券名称", "股票名称", "name") or "").strip(),
        "volume": _to_int(_get("股票余额", "持仓量", "volume", "总持仓")),
        "can_sell": _to_int(_get("可用余额", "可卖量", "can_sell", "可用")),
        "cost": _to_float(_get("成本价", "cost")),
        "current_price": _to_float(_get("当前价", "最新价", "current_price", "现价")),
        "pnl": _to_float(_get("浮动盈亏", "盈亏", "pnl")),
        "pnl_pct": _to_float(_get("盈亏比例(%)", "盈亏比例", "pnl_pct", "盈亏(%)")),
    }


def normalize_order(raw: dict) -> dict:
    """把 easytrader 今日委托/成交字段映射为标准 OrderItem

    easytrader 同花顺委托/成交常见字段名：
      委托时间 / 时间 / 成交时间   → time
      证券代码 / 股票代码          → symbol
      证券名称 / 股票名称          → name
      操作 / 买卖方向 / 委托方向    → side（买/卖）
      委托价格 / 申报价 / 成交均价 → price
      委托数量 / 申报量            → volume
      成交数量 / 成交量            → filled_volume
      状态 / 委托状态 / 成交状态   → status
      合同编号 / 委托号 / 成交编号 → order_id
    """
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

    # 买卖方向归一化
    side_raw = str(_get("操作", "买卖方向", "委托方向", "方向", "side") or "").strip()
    if "买" in side_raw:
        side = "buy"
    elif "卖" in side_raw:
        side = "sell"
    else:
        side = side_raw.lower() or "unknown"

    return {
        "symbol": symbol,
        "name": str(_get("证券名称", "股票名称", "name") or "").strip(),
        "side": side,
        "price": _to_float(_get("委托价格", "成交均价", "申报价", "price")),
        "volume": _to_int(_get("委托数量", "申报量", "volume")),
        "filled_volume": _to_int(_get("成交数量", "成交量", "filled_volume")),
        "status": str(_get("状态", "委托状态", "成交状态", "status") or "").strip(),
        "time": str(_get("委托时间", "时间", "成交时间", "time") or "").strip(),
        "order_id": str(_get("合同编号", "委托号", "成交编号", "order_id") or "").strip(),
    }


def normalize_balance(raw: dict | list) -> dict:
    """把 easytrader 资金字段映射为标准 Balance

    easytrader 同花顺资金返回可能是 dict 或 list[dict]：
      总资产 / 资产总值       → total_asset
      可用资金 / 可用余额      → available
      冻结资金 / 冻结金额      → frozen
      股票市值 / 证券市值      → market_value
      今日盈亏 / 浮动盈亏      → pnl_today
    """
    if isinstance(raw, list):
        raw = raw[0] if raw else {}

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

    return {
        "total_asset": _to_float(_get("总资产", "资产总值", "total_asset")),
        "available": _to_float(_get("可用资金", "可用余额", "available")),
        "frozen": _to_float(_get("冻结资金", "冻结金额", "frozen")),
        "market_value": _to_float(_get("股票市值", "证券市值", "market_value")),
        "pnl_today": _to_float(_get("今日盈亏", "浮动盈亏", "pnl_today", "盈亏")),
    }


# ============================================================
# 提取策略 1：easytrader（自动，推荐）
# ============================================================

def _connect_easytrader():
    """连接同花顺下单客户端，返回 user 对象"""
    try:
        import easytrader
    except ImportError:
        raise RuntimeError(
            "未安装 easytrader。\n"
            "请运行: pip install easytrader\n"
            "或改用 --mode csv 手动上传模式"
        )

    if not Path(XIADAN_PATH).exists():
        raise RuntimeError(
            f"同花顺下单客户端未找到: {XIADAN_PATH}\n"
            "请在 broker_sync/.env 设置正确的 XIADAN_PATH"
        )

    user = easytrader.use("universal_client")
    user.connect(XIADAN_PATH)
    time.sleep(2)  # 等待客户端响应
    return user


def extract_via_easytrader() -> dict:
    """通过 easytrader 连接同花顺 xiadan.exe 读取持仓/委托/资金"""
    print(f"[1] 连接同花顺下单客户端: {XIADAN_PATH}")
    user = _connect_easytrader()

    print("[2] 读取持仓 / 委托 / 资金...")
    positions: list[dict] = []
    orders: list[dict] = []
    balance: dict = {}

    # 持仓（必有）
    try:
        raw_positions = user.position or []
        positions = [normalize_position(p) for p in raw_positions]
        positions = [p for p in positions if p["symbol"]]
        print(f"    持仓: {len(positions)} 条")
    except Exception as e:
        print(f"    ⚠ 读取持仓失败: {e}")

    # 今日委托（失败不致命）
    try:
        raw_orders = user.today_entrust or []
        orders = [normalize_order(o) for o in raw_orders]
        orders = [o for o in orders if o["symbol"]]
        print(f"    委托: {len(orders)} 条")
    except Exception as e:
        print(f"    ⚠ 读取委托失败（不致命）: {e}")

    # 资金（失败不致命）
    try:
        raw_balance = user.balance
        balance = normalize_balance(raw_balance)
        print(f"    资金: 总资产 {balance.get('total_asset')}")
    except Exception as e:
        print(f"    ⚠ 读取资金失败（不致命）: {e}")

    return {"positions": positions, "orders": orders, "balance": balance}


# ============================================================
# 提取策略 2：CSV 文件（手动导出，最稳定）
# ============================================================

def extract_from_csv(csv_path: str) -> dict:
    """从同花顺手动导出的 CSV 读取持仓（仅持仓，无委托/资金）

    同花顺导出步骤：持仓页面 → 右键 → 导出数据 → 保存为 CSV
    """
    print(f"[1] 读取 CSV: {csv_path}")
    if not Path(csv_path).exists():
        raise RuntimeError(f"文件不存在: {csv_path}")

    positions: list[dict] = []
    # 同花顺导出通常是 gbk 编码 + tab 或逗号分隔
    for encoding in ("utf-8-sig", "utf-8", "gbk"):
        try:
            with open(csv_path, encoding=encoding) as f:
                sample = f.read(2000)
                delimiter = "\t" if "\t" in sample else ","
                f.seek(0)
                reader = csv.DictReader(f, delimiter=delimiter)
                rows = list(reader)
                if rows:
                    sep_name = "TAB" if delimiter == "\t" else "逗号"
                    print(f"    读取到 {len(rows)} 行（编码={encoding}, 分隔符={sep_name}）")
                    for row in rows:
                        p = normalize_position(row)
                        if p["symbol"]:
                            positions.append(p)
                    break
        except UnicodeDecodeError:
            continue

    if not positions:
        raise RuntimeError("未能从 CSV 解析出持仓，请检查文件格式")

    return {"positions": positions, "orders": [], "balance": {}}


# ============================================================
# 提取策略 3：mock 数据（测试链路）
# ============================================================

def mock_data() -> dict:
    """生成假数据用于测试上传链路"""
    print("[1] 生成 mock 数据")
    return {
        "positions": [
            {"symbol": "600519", "name": "贵州茅台", "volume": 100, "can_sell": 100,
             "cost": 1680.50, "current_price": 1725.30, "pnl": 4480.00, "pnl_pct": 2.66},
            {"symbol": "000001", "name": "平安银行", "volume": 2000, "can_sell": 2000,
             "cost": 11.20, "current_price": 11.25, "pnl": 100.00, "pnl_pct": 0.45},
            {"symbol": "300750", "name": "宁德时代", "volume": 50, "can_sell": 0,
             "cost": 215.00, "current_price": 198.50, "pnl": -825.00, "pnl_pct": -7.67},
        ],
        "orders": [
            {"symbol": "600519", "name": "贵州茅台", "side": "buy", "price": 1680.50,
             "volume": 100, "filled_volume": 100, "status": "已成", "time": "09:35:12", "order_id": "T001"},
            {"symbol": "300750", "name": "宁德时代", "side": "buy", "price": 215.00,
             "volume": 50, "filled_volume": 50, "status": "已成", "time": "10:22:05", "order_id": "T002"},
        ],
        "balance": {
            "total_asset": 234567.89, "available": 89000.00, "frozen": 0.00,
            "market_value": 145567.89, "pnl_today": 3755.00,
        },
    }


# ============================================================
# 探测同花顺窗口
# ============================================================

def probe_ths_windows():
    """列出所有可能是同花顺的窗口，帮助用户确认 XIADAN_PATH"""
    print("=== 探测同花顺窗口 ===\n")
    try:
        from pywinauto import Desktop
        desktop = Desktop(backend="uia")
        windows = desktop.windows()
        ths_windows = []
        for w in windows:
            try:
                title = w.window_text()
                if any(kw in title for kw in ["同花顺", "下单", "委托", "xiadan", "THS"]):
                    ths_windows.append({
                        "title": title,
                        "class": w.class_name(),
                        "process": w.process_id(),
                    })
            except Exception:
                continue

        if not ths_windows:
            print("未找到同花顺相关窗口。请确认：")
            print("  1. 同花顺下单客户端(xiadan.exe)已启动并登录")
            print("  2. 不是行情客户端，必须是【下单/委托】客户端")
            return

        print(f"找到 {len(ths_windows)} 个候选窗口：\n")
        for i, w in enumerate(ths_windows):
            print(f"  [{i}] title={w['title']!r}")
            print(f"      class={w['class']!r}  pid={w['process']}")
        print("\n请确认下单客户端路径，在 .env 设置 XIADAN_PATH")
    except ImportError:
        print("未安装 pywinauto，请运行: pip install pywinauto")
        # 退而求其次：扫描常见路径
        print("\n尝试扫描常见安装路径...")
        candidates = [
            r"C:\同花顺\xiadan.exe",
            r"C:\Program Files\同花顺\xiadan.exe",
            r"C:\Program Files (x86)\同花顺\xiadan.exe",
            r"D:\同花顺\xiadan.exe",
            r"C:\APPS\同花顺软件\同花顺\xiadan.exe",
        ]
        for p in candidates:
            if Path(p).exists():
                print(f"  发现: {p}")
            else:
                print(f"  不存在: {p}")


# ============================================================
# 上传
# ============================================================

def upload(data: dict, dry_run: bool = False) -> dict:
    """POST 持仓/委托/资金到服务器 /api/broker/sync-all"""
    if not SYNC_TOKEN:
        raise RuntimeError("未配置 BROKER_SYNC_TOKEN，请在 broker_sync/.env 设置")

    payload = {
        "source": "ths",
        "positions": data["positions"],
        "orders": data.get("orders", []),
        "balance": data.get("balance") or None,
    }

    if dry_run:
        print(f"\n[DRY-RUN] 不上传，payload 预览：")
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return {"ok": False, "dry_run": True}

    url = f"{SERVER_URL}/api/broker/sync-all"
    if not SYNC_TOKEN:
        raise RuntimeError(
            "未配置同步令牌：请在网页「设置」页复制你的同步令牌，"
            "用 --sync-token 参数重新打包，或设置环境变量 SYNC_TOKEN 后重试"
        )
    print(f"\n[3] 上传到 {url}")
    print(f"    持仓 {len(payload['positions'])} 条 / 委托 {len(payload['orders'])} 条 / 资金 {'有' if payload['balance'] else '无'}")
    try:
        resp = requests.post(
            url,
            json=payload,
            headers={"X-Sync-Token": SYNC_TOKEN},
            timeout=30,
        )
        if resp.status_code == 200:
            try:
                result = resp.json()
            except ValueError:
                raise RuntimeError(f"服务器返回非 JSON（可能被网关拦截）：{resp.text[:300]}")
            print(f"    ✓ 同步成功: 持仓 {result.get('position_count')} 条 / 委托 {result.get('order_count')} 条 / 总盈亏 ¥{result.get('total_pnl')}")
            return result
        else:
            err = f"HTTP {resp.status_code}: {resp.text[:300]}"
            print(f"    ✗ {err}")
            raise RuntimeError(err)
    except requests.RequestException as e:
        print(f"    ✗ 网络错误: {e}")
        raise


# ============================================================
# CLI 主入口
# ============================================================

def cli_main():
    parser = argparse.ArgumentParser(description="同花顺持仓同步到服务器")
    parser.add_argument("--mode", choices=["auto", "csv", "mock"], default="auto",
                        help="auto=easytrader自动 / csv=手动CSV / mock=假数据测试")
    parser.add_argument("--csv-path", default="", help="CSV 模式下的文件路径")
    parser.add_argument("--probe", action="store_true", help="探测同花顺窗口，不读取/上传")
    parser.add_argument("--dry-run", action="store_true", help="读取持仓但不上传")
    parser.add_argument("--no-gui", action="store_true", help="禁用 GUI，纯命令行模式（用于定时任务）")
    args = parser.parse_args()

    if args.probe:
        probe_ths_windows()
        return

    print(f"=== 同花顺持仓同步 (mode={args.mode}) ===")
    print(f"    服务器: {SERVER_URL}")
    print(f"    令牌: {'已配置' if SYNC_TOKEN else '未配置'}")
    print()

    if args.mode == "auto":
        data = extract_via_easytrader()
    elif args.mode == "csv":
        if not args.csv_path:
            print("ERROR: csv 模式需要 --csv-path")
            sys.exit(1)
        data = extract_from_csv(args.csv_path)
    else:
        data = mock_data()

    if not data["positions"] and not data.get("orders") and not data.get("balance"):
        print("\n无数据可上传")
        return

    # 打印摘要
    print(f"\n[2] 持仓摘要:")
    print(f"    {'代码':<8} {'名称':<8} {'持仓':>8} {'成本':>10} {'现价':>10} {'盈亏':>10} {'盈亏%':>8}")
    for p in data["positions"]:
        print(f"    {p['symbol']:<8} {p['name']:<8} {p['volume']:>8} "
              f"{(p['cost'] or 0):>10.2f} {(p['current_price'] or 0):>10.2f} "
              f"{(p['pnl'] or 0):>10.2f} {(p['pnl_pct'] or 0):>8.2f}")

    upload(data, dry_run=args.dry_run)


# ============================================================
# GUI 主入口（家人双击即用）
# ============================================================

def gui_main():
    """tkinter GUI：双击启动 → 自动同步 → 显示结果 → 一键关闭"""
    try:
        import tkinter as tk
        from tkinter import ttk, messagebox
    except ImportError:
        print("未安装 tkinter（Python 自带，请用完整版 Python）")
        print("回退到命令行模式...")
        cli_main()
        return

    root = tk.Tk()
    root.title("同花顺持仓同步助手")
    root.geometry("640x560")
    root.minsize(560, 480)

    # 主题：paper-ink-tea 风格简化版
    BG = "#FAF7F0"        # paper
    FG = "#1F1B16"        # ink
    ACCENT = "#5C7C6E"    # tea
    MUTED = "#8B847A"     # ash
    DANGER = "#B85450"    # sig-up
    SUCCESS = "#5C7C6E"   # tea/sig-down-ish

    root.configure(bg=BG)

    # ---------- 头部 ----------
    header = tk.Frame(root, bg=BG)
    header.pack(fill="x", padx=24, pady=(20, 8))
    tk.Label(
        header, text="同花顺持仓同步", font=("Microsoft YaHei", 18, "bold"),
        bg=BG, fg=FG,
    ).pack(anchor="w")
    tk.Label(
        header,
        text=f"服务器：{SERVER_URL}\n同花顺：{XIADAN_PATH}",
        font=("Microsoft YaHei", 9), bg=BG, fg=MUTED, justify="left",
    ).pack(anchor="w", pady=(2, 0))

    # ---------- 日志区 ----------
    log_frame = tk.Frame(root, bg=BG)
    log_frame.pack(fill="both", expand=True, padx=24, pady=12)

    log_text = tk.Text(
        log_frame, font=("Consolas", 10), bg="#FFFFFF", fg=FG,
        relief="flat", bd=0, wrap="word", state="disabled",
        padx=12, pady=10,
    )
    log_scroll = ttk.Scrollbar(log_frame, command=log_text.yview)
    log_text.configure(yscrollcommand=log_scroll.set)
    log_scroll.pack(side="right", fill="y")
    log_text.pack(side="left", fill="both", expand=True)

    # ---------- 底部按钮 ----------
    btn_frame = tk.Frame(root, bg=BG)
    btn_frame.pack(fill="x", padx=24, pady=(0, 20))

    status_var = tk.StringVar(value="准备就绪")
    tk.Label(
        btn_frame, textvariable=status_var, font=("Microsoft YaHei", 9),
        bg=BG, fg=MUTED,
    ).pack(side="left")

    sync_btn = tk.Button(
        btn_frame, text="立即同步", font=("Microsoft YaHei", 10, "bold"),
        bg=ACCENT, fg="#FFFFFF", activebackground="#4A6359", activeforeground="#FFFFFF",
        relief="flat", bd=0, padx=20, pady=6, cursor="hand2",
    )
    sync_btn.pack(side="right")

    # ---------- 日志输出重定向 ----------
    class TextRedirector:
        def __init__(self, widget):
            self.widget = widget

        def write(self, s):
            if not s:
                return
            self.widget.configure(state="normal")
            self.widget.insert("end", s)
            self.widget.see("end")
            self.widget.configure(state="disabled")
            self.widget.update_idletasks()

        def flush(self):
            pass

    def log(msg, prefix=""):
        redirected.write(f"{prefix}{msg}\n")

    redirected = TextRedirector(log_text)

    # ---------- 同步流程 ----------
    def run_sync():
        sync_btn.configure(state="disabled", text="同步中…")
        status_var.set("正在同步，请稍候…")
        root.update_idletasks()

        # 清空日志
        log_text.configure(state="normal")
        log_text.delete("1.0", "end")
        log_text.configure(state="disabled")

        # 重定向 stdout 到日志框
        old_stdout = sys.stdout
        sys.stdout = redirected
        try:
            # 1. 提取
            log("=" * 50)
            log("步骤 1/3：读取同花顺数据")
            log("=" * 50)
            try:
                data = extract_via_easytrader()
            except Exception as e:
                log(f"\n✗ 读取失败：{e}", prefix="")
                log("\n常见原因：")
                log("  · 同花顺未启动或未登录")
                log("  · xiadan.exe 路径不对（当前：" + XIADAN_PATH + "）")
                log("  · 需要验证码（装 tesseract + pytesseract）")
                log("  · 客户端版本不兼容")
                status_var.set("读取失败")
                sync_btn.configure(state="normal", text="重试")
                return

            # 2. 上传
            log("\n" + "=" * 50)
            log("步骤 2/3：上传到服务器")
            log("=" * 50)
            try:
                result = upload(data, dry_run=False)
            except Exception as e:
                log(f"\n✗ 上传失败：{e}")
                status_var.set("上传失败")
                sync_btn.configure(state="normal", text="重试")
                return

            # 3. 完成
            log("\n" + "=" * 50)
            log("步骤 3/3：同步完成 ✓")
            log("=" * 50)
            log(f"\n持仓：{result.get('position_count', 0)} 条")
            log(f"委托：{result.get('order_count', 0)} 条")
            tp = result.get('total_pnl')
            log(f"总盈亏：¥{tp:.2f}" if isinstance(tp, (int, float)) else f"总盈亏：¥{tp}")

            bal = result.get("balance") or {}
            if bal:
                log(f"\n资金明细：")
                for label, key in [("总资产", "total_asset"), ("可用", "available"), ("市值", "market_value")]:
                    v = bal.get(key)
                    log(f"  {label}：¥{v:.2f}" if isinstance(v, (int, float)) else f"  {label}：¥{v if v is not None else '—'}")

            log(f"\n同步时间：{result.get('synced_at', '')}")
            log("\n现在可以关闭本窗口，前往网站查看持仓。")

            status_var.set("同步成功 ✓")
            sync_btn.configure(state="normal", text="再次同步")

        except Exception as e:
            log(f"\n✗ 未预期错误：{e}")
            log(traceback.format_exc())
            status_var.set("错误")
            sync_btn.configure(state="normal", text="重试")
        finally:
            sys.stdout = old_stdout

    # 启动时自动同步一次
    root.after(300, run_sync)

    root.mainloop()


# ============================================================
# 入口
# ============================================================

if __name__ == "__main__":
    # GUI 模式默认开启；--no-gui 切换到命令行
    if "--no-gui" in sys.argv:
        cli_main()
    else:
        gui_main()
