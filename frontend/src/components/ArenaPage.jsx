import { useEffect, useState } from 'react';

/**
 * 选手 tab —— 股林大会当日选股总览（只读 arena 导出数据）。
 * 后端：GET /api/arena/picks
 * 口径：目标权重 ≤0.05% 视为清仓残余（哨兵仓），不计入选股。
 */

const KIND_LABEL = {
  llm: 'LLM', mechanical: '机械', random: '随机',
  picker: '审股', factorv2: '修士', gatekeeper: '门控',
};

const pct = (x, d = 2) => (x == null ? '--' : `${x > 0 ? '+' : ''}${Number(x).toFixed(d)}%`);
const cls = (x) => (x == null ? 'text-ash' : x >= 0 ? 'sig-up' : 'sig-down');

export default function ArenaPage({ active, onPick }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);

  async function load() {
    setLoading(true);
    setError('');
    try {
      const r = await fetch('/api/arena/picks');
      if (!r.ok) {
        const d = await r.json().catch(() => ({}));
        throw new Error(d.detail || `HTTP ${r.status}`);
      }
      setData(await r.json());
    } catch (e) {
      setError(e.message || '加载失败');
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => { if (active) load(); }, [active]);

  const players = data?.players || [];
  const stocks = data?.stocks || [];
  const byId = {};
  players.forEach(p => { byId[p.id] = p; });

  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between flex-wrap gap-3">
        <div>
          <h2 className="headline text-2xl text-ink">选手选股</h2>
          <p className="text-sm text-graphite mt-1">
            股林大会当日目标持仓，按股票聚合。清仓残余（每只 1 手哨兵仓）已过滤。
            {data?.date && <span className="font-mono text-xs text-ash"> · 赛日 {data.date}</span>}
          </p>
        </div>
        <button className="btn-ghost text-sm" onClick={load} disabled={loading}>
          {loading ? '加载中…' : '刷新'}
        </button>
      </div>

      {error && (
        <div className="text-sm text-sig-up border border-rule px-3 py-2">{error}</div>
      )}

      <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-4 gap-3">
        {players.map(p => (
          <div key={p.id} className="panel p-3">
            <div className="flex items-center gap-2">
              <span className="w-2 h-2 rounded-full flex-shrink-0" style={{ background: p.color }} />
              <span className="font-serif font-semibold text-ink truncate">{p.name}</span>
              <span className="text-[11px] text-ash font-mono border border-rule px-1 flex-shrink-0">
                {KIND_LABEL[p.kind] || p.kind}
              </span>
              <span className="ml-auto text-xs text-ash font-mono flex-shrink-0">#{p.rank}</span>
            </div>
            <div className={`font-mono text-lg mt-1 ${cls(p.pnl_pct)}`}>{pct(p.pnl_pct)}</div>
            <div className="text-xs text-ash font-mono mt-0.5">
              目标 {p.n_targets} 只 · 持仓 {p.n_positions} 只
            </div>
            {p.comment && (
              <div className="text-xs text-graphite mt-1.5 leading-relaxed">{p.comment}</div>
            )}
          </div>
        ))}
      </div>

      <div>
        <h3 className="font-serif font-semibold text-ink mb-2">今日被选中的票</h3>
        <div className="panel overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-xs text-ash font-mono border-b border-rule">
                <th className="text-left p-2.5">股票</th>
                <th className="text-right p-2.5">选手数</th>
                <th className="text-right p-2.5">合计目标</th>
                <th className="text-left p-2.5">谁选的</th>
                <th className="text-right p-2.5">操作</th>
              </tr>
            </thead>
            <tbody>
              {stocks.map(s => (
                <tr key={s.symbol} className="border-b border-rule/60">
                  <td className="p-2.5 whitespace-nowrap">
                    <span className="font-serif text-ink">{s.name || s.symbol}</span>
                    <span className="font-mono text-xs text-ash ml-2">{s.symbol}</span>
                  </td>
                  <td className="p-2.5 text-right font-mono">{s.conviction}</td>
                  <td className="p-2.5 text-right font-mono">{(s.total_weight * 100).toFixed(1)}%</td>
                  <td className="p-2.5">
                    <div className="flex flex-wrap gap-1">
                      {s.holders.map(id => {
                        const p = byId[id] || {};
                        return (
                          <span key={id} className="text-xs font-mono border border-rule px-1.5 py-0.5"
                            style={{ color: p.color }}>
                            {p.name || id}
                          </span>
                        );
                      })}
                    </div>
                  </td>
                  <td className="p-2.5 text-right whitespace-nowrap">
                    <button className="btn-ghost text-xs" onClick={() => onPick?.(s.symbol)}>
                      诊股
                    </button>
                  </td>
                </tr>
              ))}
              {!stocks.length && !loading && (
                <tr>
                  <td colSpan={5} className="p-4 text-center text-ash text-sm">
                    今日没有选手开新仓
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
