import { useState, useEffect } from 'react';

const VERDICT_CLS = {
  BUY: 'bg-sig-up',
  HOLD: 'bg-sig-flat',
  SELL: 'bg-sig-down',
};
const VERDICT_TEXT = {
  BUY: '看多',
  HOLD: '中性',
  SELL: '看空',
};

export default function WatchlistPage({ onPick, active }) {
  const [items, setItems] = useState(null);
  const [adding, setAdding] = useState(false);
  const [newSymbol, setNewSymbol] = useState('');
  const [error, setError] = useState('');
  const [snapshot, setSnapshot] = useState({}); // {symbol: {close, pct_change, name}}

  // 自选预警状态
  const [alertData, setAlertData] = useState(null);
  const [alertLoading, setAlertLoading] = useState(false);
  const [alertError, setAlertError] = useState('');

  const load = async () => {
    try {
      const r = await fetch('/api/watchlist');
      const d = await r.json();
      setItems(d.items || []);
      // 拉每只股票的当日快照（用 /api/recommend 但只取首段太重，改用 kline 末点）
      d.items?.forEach(async (it) => {
        try {
          // 本地日期拼接（避免 toISOString 的 UTC 在东八区凌晨少一天）
          const fmt = (dt) => `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, '0')}-${String(dt.getDate()).padStart(2, '0')}`;
          const now = new Date();
          const start = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 7);
          const s = fmt(start);
          const e = fmt(now);
          const kr = await fetch(`/api/stock/${it.symbol}/kline?start=${s}&end=${e}`);
          const kd = await kr.json();
          if (kd.items && kd.items.length >= 2) {
            const last = kd.items[kd.items.length - 1];
            const prev = kd.items[kd.items.length - 2];
            const pct = prev.close ? (last.close - prev.close) / prev.close * 100 : 0;
            setSnapshot(prev => ({
              ...prev,
              [it.symbol]: {
                close: last.close,
                pct_change: pct,
                high: last.high,
                low: last.low,
              },
            }));
          }
        } catch (e) { /* 单股失败不影响整体 */ }
      });
    } catch (e) {
      setError('加载自选股失败: ' + e.message);
    }
  };

  useEffect(() => { load(); }, []);

  // tab 激活时刷新（今日页/选股页/诊股页新收藏后切回本页能看到 —— 2026-09-01 实用性审查修复）
  useEffect(() => {
    if (active) load();
  }, [active]);

  const add = async () => {
    const sym = newSymbol.trim();
    if (!sym) return;
    setAdding(true);
    setError('');
    try {
      const r = await fetch(`/api/watchlist?symbol=${encodeURIComponent(sym)}`, { method: 'POST' });
      const d = await r.json();
      if (d.status === 'ok') {
        setNewSymbol('');
        load();
      } else {
        setError(d.detail || '添加失败');
      }
    } catch (e) {
      setError('添加失败: ' + e.message);
    }
    setAdding(false);
  };

  const remove = async (sym) => {
    try {
      await fetch(`/api/watchlist/${encodeURIComponent(sym)}`, { method: 'DELETE' });
      load();
    } catch (e) {
      setError('删除失败: ' + e.message);
    }
  };

  const runAlert = async () => {
    setAlertLoading(true);
    setAlertError('');
    setAlertData(null);
    try {
      const r = await fetch('/api/recommend/watchlist-alert');
      const d = await r.json();
      if (d.error) {
        setAlertError(d.error);
      } else if (d && Array.isArray(d.items)) {
        setAlertData(d);
      } else {
        setAlertError('扫描结果格式异常');
      }
    } catch (e) {
      setAlertError('扫描失败: ' + e.message);
    }
    setAlertLoading(false);
  };

  const verdictCls = (v) => VERDICT_CLS[v] || 'bg-sig-flat';
  const verdictText = (v) => VERDICT_TEXT[v] || '中性';

  return (
    <section className="max-w-5xl">
      <div className="flex items-baseline justify-between mb-4 border-b border-rule pb-2">
        <h2 className="headline text-2xl text-ink">自选股</h2>
        <div className="flex items-center gap-3">
          <p className="text-xs text-ash font-mono">
            {items ? items.length + ' 只' : '加载中'}
          </p>
          <button onClick={load} className="btn-ghost text-xs" title="刷新列表">
            刷新
          </button>
        </div>
      </div>

      {/* 添加栏 + 预警按钮 */}
      <div className="flex gap-2 mb-6 flex-wrap">
        <input
          value={newSymbol}
          onChange={e => setNewSymbol(e.target.value)}
          onKeyDown={e => e.key === 'Enter' && add()}
          placeholder="输入代码添加，如 000001 / 600519"
          className="flex-1 min-w-[200px] font-mono text-sm"
          disabled={adding}
        />
        <button onClick={add} disabled={adding || !newSymbol.trim()} className="btn-primary text-sm">
          {adding ? '添加中' : '加入'}
        </button>
        <button
          onClick={runAlert}
          disabled={alertLoading || !items || items.length === 0}
          className="btn-ghost text-sm border border-tea text-tea"
          title="扫描自选股的技术信号，标注 BUY 预警"
        >
          {alertLoading ? '扫描中…' : '自选预警'}
        </button>
      </div>

      {error && <div className="text-sig-up text-sm mb-4">{error}</div>}

      {/* 自选预警结果面板 */}
      {(alertLoading || alertError || alertData) && (
        <div className="panel p-5 mb-6 ink-rise">
          <div className="flex items-baseline justify-between flex-wrap gap-2 mb-3">
            <h3 className="headline text-xl text-ink">自选预警</h3>
            {alertData && (
              <div className="flex items-center gap-3 text-xs font-mono text-graphite">
                <span>共 {alertData.total} 只</span>
                {alertData.alert_count > 0 && (
                  <span className="text-sig-up font-semibold">
                    预警 {alertData.alert_count} 只
                  </span>
                )}
                {alertData.buy_count > 0 && (
                  <span className="text-sig-up">看多 {alertData.buy_count} 只</span>
                )}
                <span className="text-ash">{alertData.generated_at?.slice(11) || ''}</span>
              </div>
            )}
          </div>

          <p className="text-xs text-ash mb-3 leading-relaxed">
            扫描全部自选股的技术面（三策略投票 + 均线金叉 + 放量突破 + 20日新高），
            <span className="text-tea">标黄项为触发预警</span>，按预警优先排序。
          </p>

          {alertLoading && (
            <div className="text-center py-6 text-ash font-mono text-sm">
              正在扫描 {items?.length || 0} 只自选股的技术信号…
              <div className="text-xs mt-1">并行拉取日线 + 三策略分析，约 10-30 秒</div>
            </div>
          )}

          {alertError && (
            <div className="text-sig-up text-sm py-4 text-center">{alertError}</div>
          )}

          {alertData && alertData.items.length === 0 && (
            <div className="text-center py-4 text-ash text-sm">
              自选股均无有效数据（可能数据源未覆盖）
            </div>
          )}

          {alertData && alertData.items.length > 0 && (
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b border-rule text-ash text-xs">
                    <th className="text-left py-2 px-3 font-normal">代码 / 名称</th>
                    <th className="text-right py-2 px-3 font-normal">现价 / 涨跌</th>
                    <th className="text-right py-2 px-3 font-normal">综合分</th>
                    <th className="text-center py-2 px-3 font-normal">信号</th>
                    <th className="text-left py-2 px-3 font-normal">预警触发</th>
                    <th className="text-right py-2 px-3 font-normal">关键价位</th>
                    <th className="py-2 px-3"></th>
                  </tr>
                </thead>
                <tbody>
                  {alertData.items.map((it) => (
                    <tr
                      key={it.symbol}
                      className={`border-b border-rule/40 hover:bg-paper/60 ${
                        it.alert ? 'bg-sig-up/5' : ''
                      }`}
                    >
                      <td className="py-2.5 px-3">
                        <div className="font-serif font-semibold text-ink">{it.name}</div>
                        <div className="font-mono text-xs text-ash">{it.symbol}</div>
                      </td>
                      <td className="py-2.5 px-3 text-right font-mono">
                        <div className="text-ink">¥{it.close}</div>
                        <div className={`text-xs ${it.pct_change >= 0 ? 'sig-up' : 'sig-down'}`}>
                          {it.pct_change >= 0 ? '+' : ''}{it.pct_change}%
                        </div>
                      </td>
                      <td className="py-2.5 px-3 text-right font-mono text-ink font-semibold">
                        {it.combined_score}
                      </td>
                      <td className="py-2.5 px-3 text-center">
                        <span className={`inline-block px-2 py-0.5 text-xs font-mono ${verdictCls(it.verdict)} text-ink`}>
                          {verdictText(it.verdict)}
                        </span>
                        <div className="text-xs text-ash mt-0.5">
                          {it.vote_buy}多/{it.vote_sell}空/{it.vote_hold}中
                        </div>
                      </td>
                      <td className="py-2.5 px-3">
                        {it.alert_reasons?.length > 0 ? (
                          <div className="flex flex-wrap gap-1">
                            {it.alert_reasons.map((r, i) => (
                              <span
                                key={i}
                                className="text-xs text-tea border border-tea/40 px-1.5 py-0.5 bg-paper"
                              >
                                {r}
                              </span>
                            ))}
                          </div>
                        ) : (
                          <span className="text-xs text-ash">—</span>
                        )}
                      </td>
                      <td className="py-2.5 px-3 text-right font-mono text-xs text-graphite">
                        <div>支撑 ¥{it.support}</div>
                        <div>阻力 ¥{it.resistance}</div>
                      </td>
                      <td className="py-2.5 px-3 text-right">
                        <button
                          onClick={() => onPick?.(it.symbol)}
                          className="text-tea hover:underline text-xs"
                        >
                          诊股
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <div className="text-xs text-ash mt-2 font-mono text-right">
                仅供参考，不构成投资建议
              </div>
            </div>
          )}
        </div>
      )}

      {/* 列表 */}
      {!items && (
        <div className="panel p-12 text-center text-ash">加载中...</div>
      )}

      {items && items.length === 0 && (
        <div className="panel p-16 text-center">
          <p className="headline text-2xl text-graphite mb-2">尚无自选</p>
          <p className="text-sm text-ash">在上方输入框输入股票代码，添加你关注的标的</p>
        </div>
      )}

      {items && items.length > 0 && (
        <div className="panel">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-rule text-ash text-xs">
                <th className="text-left py-3 px-4 font-normal">代码 / 名称</th>
                <th className="text-right py-3 px-4 font-normal">现价</th>
                <th className="text-right py-3 px-4 font-normal">涨跌</th>
                <th className="text-right py-3 px-4 font-normal">最高 / 最低</th>
                <th className="text-right py-3 px-4 font-normal">添加时间</th>
                <th className="py-3 px-4"></th>
              </tr>
            </thead>
            <tbody>
              {items.map(it => {
                const snap = snapshot[it.symbol];
                return (
                  <tr key={it.symbol} className="border-b border-rule/40 hover:bg-paper/60">
                    <td className="py-3 px-4">
                      <button
                        onClick={() => onPick && onPick(it.symbol)}
                        className="text-left"
                        title="去诊股"
                      >
                        <div className="font-serif font-semibold text-ink">{it.name}</div>
                        <div className="font-mono text-xs text-ash">{it.symbol}</div>
                      </button>
                    </td>
                    <td className="py-3 px-4 text-right font-mono text-ink">
                      {snap ? '¥' + (snap.close?.toFixed(2) || '—') : '—'}
                    </td>
                    <td className={'py-3 px-4 text-right font-mono font-semibold ' + (
                      !snap ? 'text-ash' :
                      snap.pct_change > 0 ? 'sig-up' :
                      snap.pct_change < 0 ? 'sig-down' : 'sig-flat'
                    )}>
                      {snap ? (snap.pct_change > 0 ? '+' : '') + snap.pct_change.toFixed(2) + '%' : '—'}
                    </td>
                    <td className="py-3 px-4 text-right font-mono text-xs text-graphite">
                      {snap ? (snap.high?.toFixed(2) || '—') + ' / ' + (snap.low?.toFixed(2) || '—') : '—'}
                    </td>
                    <td className="py-3 px-4 text-right font-mono text-xs text-ash">
                      {it.added_at?.slice(0, 10) || '—'}
                    </td>
                    <td className="py-3 px-4 text-right">
                      <button
                        onClick={() => remove(it.symbol)}
                        className="text-ash hover:text-sig-up text-xs transition-colors"
                        title="移除"
                      >
                        移除
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      <p className="text-xs text-ash mt-3 font-mono">
        提示：添加后，自选股会在「诊股」页输入代码时自动联想。点击"自选预警"扫描 BUY 信号。
      </p>
    </section>
  );
}
