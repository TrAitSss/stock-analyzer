# -*- coding: utf-8 -*-
"""一次性回补 2026-11-24 全市场日线（幂等，可重跑，只写 date='2026-11-24'）。

背景：2026-11-24 17:00 东财快照失败 → 降级新浪 → 全市场 spot 读超时 30s，
       stock_daily_history 当日 0 行 → 扫描 partial → arena 无净值 → overlay 无行。

数据源：新浪单股日线（akshare stock_zh_a_daily，不复权）。
        口径已与库内 11-23 逐字段核对：amount/close/open/high/low 完全一致。
字段换算：
    volume  股 → 手   (/100, 保留 2 位)
    turnover 比例 → 百分数 (×100, 保留 2 位)
    pct_chg = (close / 前一交易日收盘 - 1) × 100，保留 3 位
              （与库内既有行同法：600000 11-23 = 10.75/10.87-1 = -1.104）

失败回退：新浪失败 → 腾讯 fqkline（只有 OHLCV，amount/turnover 留空并记入失败清单）。

运行：
    cd /www/wwwroot/stock-analyzer-backend
    .venv/bin/python scripts/bf_1124_once.py --dry-run 50
    nohup .venv/bin/python scripts/bf_1124_once.py > /tmp/bf_1124.out 2>&1 &
进度：tail -f /tmp/bf_1124.log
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

TARGET = '2026-11-24'
PREV = '2026-11-23'
DB = 'app/watchlist.db'
LOGPATH = '/tmp/bf_1124.log'

_lock = threading.Lock()
_logf = None


def log(*a):
    global _logf
    msg = time.strftime('%H:%M:%S') + ' ' + ' '.join(str(x) for x in a)
    with _lock:
        if _logf is None:
            _logf = open(LOGPATH, 'a', buffering=1, encoding='utf-8')
        _logf.write(msg + '\n')
        _logf.flush()
    print(msg, flush=True)


def sina_prefix(sym: str) -> str:
    if sym.startswith('920') or sym[0] in '48':
        return 'bj' + sym
    if sym[0] in '69':
        return 'sh' + sym
    return 'sz' + sym


def tx_prefix(sym: str) -> str:
    if sym.startswith('920') or sym[0] in '48':
        return 'bj' + sym
    if sym[0] in '69':
        return 'sh' + sym
    return 'sz' + sym


def fetch_sina(sym):
    """返回 dict 或 None。amount/turnover 齐全。"""
    import akshare as ak
    df = ak.stock_zh_a_daily(symbol=sina_prefix(sym),
                             start_date='20261120', end_date='20261125', adjust='')
    if df is None or df.empty:
        return None
    rows = []
    for _, r in df.iterrows():
        rows.append({
            'date': str(r['date'])[:10], 'src': 'sina',
            'open': float(r['open']), 'high': float(r['high']),
            'low': float(r['low']), 'close': float(r['close']),
            'volume': float(r['volume']),
            'amount': float(r['amount']) if r.get('amount') == r.get('amount') else None,
            'turnover': float(r['turnover']) if r.get('turnover') == r.get('turnover') else None,
        })
    return rows


def fetch_tx(sym):
    """腾讯兜底：只有 OHLCV（手）。"""
    import requests
    p = tx_prefix(sym)
    u = ('http://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param='
         f'{p},day,2026-11-20,2026-11-25,10,')
    r = requests.get(u, timeout=12)
    d = r.json().get('data', {}).get(p)
    k = (d.get('qfqday') or d.get('day')) if d else None
    if not k:
        return None
    return [{'date': x[0], 'src': 'tx', 'open': float(x[1]), 'close': float(x[2]),
             'high': float(x[3]), 'low': float(x[4]), 'volume': float(x[5]),
             'amount': None, 'turnover': None} for x in k]


def to_db_row(sym, rows, prev_close):
    """取 TARGET 当日行，换算成库口径。"""
    hit = [x for x in rows if x['date'] == TARGET]
    if not hit:
        return None, 'no_target_bar'
    r = hit[-1]
    vol = r['volume']
    # 新浪 volume 是股，腾讯已是手
    vol_hand = vol / 100.0 if r.get('src') == 'sina' else vol
    pct = None
    if prev_close:
        pct = round((r['close'] / prev_close - 1.0) * 100.0, 3)
    return {
        'symbol': sym, 'date': TARGET,
        'open': round(r['open'], 3), 'high': round(r['high'], 3),
        'low': round(r['low'], 3), 'close': round(r['close'], 3),
        'volume': round(vol_hand, 2),
        'amount': round(r['amount'], 2) if r.get('amount') is not None else None,
        'turnover': round(r['turnover'] * 100.0, 2) if r.get('turnover') is not None else None,
        'pct_chg': pct,
    }, None


def one(sym, prev_close, retries=3):
    last = None
    for i in range(retries):
        try:
            rows = fetch_sina(sym)
            if rows:
                row, err = to_db_row(sym, rows, prev_close)
                if row:
                    return row, None
                return None, err
            last = 'sina_empty'
        except Exception as e:
            last = type(e).__name__ + ':' + str(e)[:60]
        time.sleep(0.6 + 0.4 * i)
    try:
        rows = fetch_tx(sym)
        if rows:
            row, err = to_db_row(sym, rows, prev_close)
            if row:
                return row, 'tx_fallback'
    except Exception as e:
        last = (last or '') + '|tx:' + type(e).__name__
    return None, last or 'unknown'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry-run', type=int, default=0, help='只处理 N 只并打印，不写库')
    ap.add_argument('--threads', type=int, default=8)
    ap.add_argument('--limit', type=int, default=0)
    args = ap.parse_args()

    conn = sqlite3.connect(DB, timeout=60)
    conn.execute('PRAGMA busy_timeout=60000')
    conn.row_factory = sqlite3.Row

    prev = {r['symbol']: r['close'] for r in conn.execute(
        'SELECT symbol, close FROM stock_daily_history WHERE date=?', (PREV,))}
    done = {r['symbol'] for r in conn.execute(
        'SELECT symbol FROM stock_daily_history WHERE date=?', (TARGET,))}

    todo = [s for s in prev if s not in done]
    if args.limit:
        todo = todo[:args.limit]
    if args.dry_run:
        todo = todo[:args.dry_run]

    log(f'=== 开始 目标={TARGET} 基准池={len(prev)} 已有={len(done)} 待补={len(todo)} '
        f'线程={args.threads} dry_run={args.dry_run} ===')

    from concurrent.futures import ThreadPoolExecutor
    t0 = time.time()
    ok = fallback = 0
    fails = []
    batch = []
    n = 0

    with ThreadPoolExecutor(args.threads) as ex:
        futs = {ex.submit(one, s, prev[s]): s for s in todo}
        for fut in futs:
            sym = futs[fut]
            try:
                row, err = fut.result()
            except Exception as e:
                row, err = None, type(e).__name__
            n += 1
            if row:
                if err == 'tx_fallback':
                    fallback += 1
                ok += 1
                if args.dry_run:
                    print(f'DRY {row}', flush=True)
                else:
                    batch.append((
                        row['symbol'], row['date'], row['open'], row['high'], row['low'],
                        row['close'], row['volume'], row['amount'], row['turnover'],
                        row['pct_chg']))
                    if len(batch) >= 200:
                        _flush(conn, batch)
                        batch = []
            else:
                fails.append((sym, err))
            if n % 200 == 0:
                el = time.time() - t0
                log(f'进度 {n}/{len(todo)} ok={ok} tx={fallback} 失败={len(fails)} '
                    f'用时{el:.0f}s 预计剩余{el / n * (len(todo) - n):.0f}s')
    if batch and not args.dry_run:
        _flush(conn, batch)

    el = time.time() - t0
    cnt = conn.execute('SELECT COUNT(*) FROM stock_daily_history WHERE date=?', (TARGET,)).fetchone()[0]
    log(f'=== 完成 ok={ok} 腾讯兜底={fallback} 失败={len(fails)} 用时{el:.0f}s 库内{TARGET}={cnt} 行 ===')
    if fails:
        log('失败样本(前 20): ' + str(fails[:20]))
        with open('/tmp/bf_1124_fails.txt', 'w', encoding='utf-8') as f:
            for s, e in fails:
                f.write(f'{s}\t{e}\n')
    conn.close()


def _flush(conn, batch):
    conn.executemany(
        'INSERT OR REPLACE INTO stock_daily_history '
        '(symbol, date, open, high, low, close, volume, amount, turnover, pct_chg) '
        'VALUES (?,?,?,?,?,?,?,?,?,?)', batch)
    conn.commit()


if __name__ == '__main__':
    main()
