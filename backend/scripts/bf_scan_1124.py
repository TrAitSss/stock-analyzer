# -*- coding: utf-8 -*-
"""补跑 2026-11-24 的扫描流水线（行情已由 bf_1124_once.py 补齐）。

为什么要单独写：
    run_daily_scan() 内部第一步是 _refresh_universe()，它会拉实时快照并按
    _today() 打日期。凌晨运行时快照是上一交易日收盘价 → 会伪造出一根假 bar
    （market_scanner 2026-09-21 注释记载的 09-20 事故同型）。
    本脚本把「抓取」这一步换成空操作，只用库里已补齐的 11-24 数据重算截面。

写入：factor_scores / scan_results / scan_status（date=2026-11-24），
      可选 --deep 再跑 LLM 精析 + 经验蒸馏 + 收市日报。

运行：
    cd /www/wwwroot/stock-analyzer-backend
    .venv/bin/python scripts/bf_scan_1124.py --deep
"""
import argparse
import os
import sys

sys.path.insert(0, '/www/wwwroot/stock-analyzer-backend')
os.chdir('/www/wwwroot/stock-analyzer-backend')

TARGET = '2026-11-24'
MIN_ROWS = 5000  # 低于此数说明行情没补齐，直接拒绝


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--deep', action='store_true', help='追加 LLM 精析 + 蒸馏 + 收市日报')
    args = ap.parse_args()

    from app.db import get_conn
    conn = get_conn()
    try:
        n = conn.execute(
            "SELECT COUNT(*) FROM stock_daily_history WHERE date=?", (TARGET,)).fetchone()[0]
    finally:
        conn.close()
    if n < MIN_ROWS:
        print(f'ABORT: {TARGET} 行情仅 {n} 行（阈值 {MIN_ROWS}），请先补数据', flush=True)
        return 1
    print(f'行情校验通过: {TARGET} = {n} 行', flush=True)

    import app.services.market_scanner as ms

    # —— 仅本进程生效的三处替身 ——
    ms._today = lambda: TARGET              # 让扫描按 11-24 落库
    ms._refresh_universe = lambda: ([], 0)  # 禁止用实时快照伪造 bar
    ms._backfill_history = lambda universe=None: 0  # 数据已补齐，不再联网回填

    r1 = ms.run_daily_scan(force=True)
    print('scan:', {k: r1.get(k) for k in
                    ('date', 'universe', 'scanned', 'backfilled', 'errors')}, flush=True)
    if r1.get('skipped'):
        print('ABORT: run_daily_scan 跳过 ->', r1.get('reason'), flush=True)
        return 2

    try:
        ic = ms.update_factor_ic()
        print('ic:', {k: ic.get(k) for k in ('computed', 'dates')}, flush=True)
    except Exception as e:
        print('WARN ic 失败（不影响截面）:', type(e).__name__, str(e)[:200], flush=True)

    if not args.deep:
        return 0

    for name, fn in (
        ('deep', lambda: ms.run_scan_deep(date=TARGET)),
        ('distill', lambda: ms.distill_insights()),
        ('report', lambda: ms.generate_daily_report(date=TARGET)),
    ):
        try:
            r = fn()
            print(f'{name}:', str(r)[:300], flush=True)
        except Exception as e:
            print(f'WARN {name} 失败:', type(e).__name__, str(e)[:200], flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
