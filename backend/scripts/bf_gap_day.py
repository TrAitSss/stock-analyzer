# -*- coding: utf-8 -*-
"""按日期补全单个交易日的全市场日线（幂等，只写目标日）。

背景（2026-11-27）：11-25 的 spot 快照没取全 —— 5577 只里只写入 5096 行，
其中北交所 920 段 334/357 全部缺失（该段占缺失总数的 63%）。
抽查确认新浪有 11-25 的 bar，属于抓取不完整，不是停牌。

数据源与口径沿用 2026-11-25 补 11-24 的实测结论：
    新浪单股日线（不复权）；volume 股→手 (/100)、turnover 比例→% (×100)、
    pct_chg 由前一交易日收盘计算（与库内既有行同法）。
    与东财 fqt=0 逐字段核对过，一致。

运行：
    cd /www/wwwroot/stock-analyzer-backend
    .venv/bin/python scripts/bf_gap_day.py --date 2026-11-25 --dry-run 30
    nohup .venv/bin/python scripts/bf_gap_day.py --date 2026-11-25 > /tmp/bf_gap.out 2>&1 &
"""
import argparse
import os
import socket
import sqlite3
import sys
import threading
import time

socket.setdefaulttimeout(25)
sys.path.insert(0, '/www/wwwroot/stock-analyzer-backend')
os.chdir('/www/wwwroot/stock-analyzer-backend')

DB = 'app/watchlist.db'
_logf = None
_lock = threading.Lock()


def log(*a):
    global _logf
    msg = time.strftime('%H:%M:%S') + ' ' + ' '.join(str(x) for x in a)
    with _lock:
        if _logf is None:
            _logf = open('/tmp/bf_gap_day.log', 'a', buffering=1, encoding='utf-8')
        _logf.write(msg + '\n')
        _logf.flush()
    print(msg, flush=True)


def sina_prefix(sym: str) -> str:
    if sym.startswith('920') or sym[0] in '48':
        return 'bj' + sym
    if sym[0] in '69':
        return 'sh' + sym
    return 'sz' + sym


def fetch_sina(sym, start, end):
    import akshare as ak
    df = ak.stock_zh_a_daily(symbol=sina_prefix(sym),
                             start_date=start, end_date=end, adjust='')
    if df is None or df.empty:
        return None
    df['date'] = df['date'].astype(str)
    return [{ 'date': str(r['date'])[:10],
              'open': float(r['open']), 'high': float(r['high']),
              'low': float(r['low']), 'close': float(r['close']),
              'volume': float(r['volume']),
              'amount': float(r['amount']) if r['amount'] == r['amount'] else None,
              'turnover': float(r['turnover']) if r['turnover'] == r['turnover'] else None,
              } for _, r in df.iterrows()]


def to_row(sym, rows, target, prev_close):
    hit = [x for x in rows if x['date'] == target]
    if not hit:
        return None
    r = hit[-1]
    pct = round((r['close'] / prev_close - 1.0) * 100.0, 3) if prev_close else None
    return (sym, target,
            round(r['open'], 3), round(r['high'], 3),
            round(r['low'], 3), round(r['close'], 3),
            round(r['volume'] / 100.0, 2),
            round(r['amount'], 2) if r['amount'] is not None else None,
            round(r['turnover'] * 100.0, 2) if r['turnover'] is not None else None,
            pct)


def one(sym, target, prev_close, start, end, retries=3):
    last = None
    for i in range(retries):
        try:
            rows = fetch_sina(sym, start, end)
            if rows:
                row = to_row(sym, rows, target, prev_close)
                return (row, None) if row else (None, 'no_target_bar')
            last = 'sina_empty'
        except Exception as e:
            last = type(e).__name__ + ':' + str(e)[:60]
        time.sleep(0.6 + 0.4 * i)
    return None, last or 'unknown'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', required=True)
    ap.add_argument('--dry-run', type=int, default=0)
    ap.add_argument('--threads', type=int, default=8)
    args = ap.parse_args()
    target = args.date

    conn = sqlite3.connect(DB, timeout=60)
    conn.execute('PRAGMA busy_timeout=60000')
    conn.row_factory = sqlite3.Row

    prev = conn.execute(
        "SELECT MAX(date) FROM stock_daily_history WHERE date < ?", (target,)).fetchone()[0]
    if not prev:
        log(f'ABORT: 找不到 {target} 之前的交易日')
        return 1
    prev_close = {r['symbol']: r['close'] for r in conn.execute(
        'SELECT symbol, close FROM stock_daily_history WHERE date=?', (prev,))}
    done = {r['symbol'] for r in conn.execute(
        'SELECT symbol FROM stock_daily_history WHERE date=?', (target,))}

    todo = [s for s in prev_close if s not in done]
    if args.dry_run:
        todo = todo[:args.dry_run]

    start = prev.replace('-', '')
    end = target.replace('-', '')
    log(f'=== 目标={target} 前一日={prev} 前一日股票={len(prev_close)} 已有={len(done)} '
        f'待补={len(todo)} 线程={args.threads} dry={args.dry_run} ===')

    from concurrent.futures import ThreadPoolExecutor
    t0 = time.time()
    ok = 0
    fails = []
    batch = []

    def flush():
        nonlocal batch
        if batch:
            conn.executemany(
                'INSERT OR REPLACE INTO stock_daily_history '
                '(symbol, date, open, high, low, close, volume, amount, turnover, pct_chg) '
                'VALUES (?,?,?,?,?,?,?,?,?,?)', batch)
            conn.commit()
            batch = []

    with ThreadPoolExecutor(args.threads) as ex:
        futs = {ex.submit(one, s, target, prev_close[s], start, end): s for s in todo}
        for n, fut in enumerate(futs, 1):
            sym = futs[fut]
            try:
                row, err = fut.result()
            except Exception as e:
                row, err = None, type(e).__name__
            if row:
                ok += 1
                if args.dry_run:
                    print('DRY', row, flush=True)
                else:
                    batch.append(row)
                    if len(batch) >= 200:
                        flush()
            else:
                fails.append((sym, err))
            if n % 200 == 0:
                el = time.time() - t0
                log(f'进度 {n}/{len(todo)} ok={ok} 失败={len(fails)} '
                    f'用时{el:.0f}s 剩余{el / n * (len(todo) - n):.0f}s')
    flush()

    cnt = conn.execute(
        'SELECT COUNT(*) FROM stock_daily_history WHERE date=?', (target,)).fetchone()[0]
    log(f'=== 完成 ok={ok} 失败={len(fails)} 用时{time.time() - t0:.0f}s 库内{target}={cnt} 行 ===')
    if fails:
        log('失败样本(前 20): ' + str(fails[:20]))
        with open('/tmp/bf_gap_day_fails.txt', 'w', encoding='utf-8') as f:
            for s, e in fails:
                f.write(f'{s}\t{e}\n')
    conn.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
