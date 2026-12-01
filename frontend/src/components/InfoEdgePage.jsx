import { useState } from 'react';

const API_BASE = '';

// 金额转亿元
function fmtYi(value) {
  if (value === null || value === undefined) return '—';
  return (value / 1e8).toFixed(2);
}

// 百分比
function fmtPct(value, digits = 2) {
  if (value === null || value === undefined) return '—';
  return `${value > 0 ? '+' : ''}${value.toFixed(digits)}%`;
}

// 涨跌色
function pctClass(value) {
  if (value === null || value === undefined) return 'text-ash';
  if (value > 0) return 'sig-up';
  if (value < 0) return 'sig-down';
  return 'text-graphite';
}

// 净额色（正红负绿）
function netClass(value) {
  if (value === null || value === undefined || value === 0) return 'text-graphite';
  return value > 0 ? 'sig-up' : 'sig-down';
}

export default function InfoEdgePage({ onPick }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  const fetchDashboard = async () => {
    setLoading(true);
    setError('');
    try {
      const res = await fetch(`${API_BASE}/api/info-edge/dashboard`);
      const d = await res.json();
      if (d.error) {
        setError(d.error);
      } else {
        setData(d);
      }
    } catch (e) {
      setError('请求失败: ' + e.message);
    }
    setLoading(false);
  };

  return (
    <section className="max-w-6xl">
      <div className="flex items-baseline justify-between mb-4 border-b border-rule pb-2">
        <div>
          <h2 className="headline text-2xl text-ink">信息差看板</h2>
          <p className="text-xs text-ash mt-1 font-mono">龙虎榜 · 北向资金 · 限售解禁 · 板块资金流</p>
        </div>
        <button onClick={fetchDashboard} disabled={loading} className="btn-primary text-sm">
          {loading ? '采集中' : data ? '刷新' : '采集'}
        </button>
      </div>

      {error && <div className="panel p-4 text-sig-up mb-4 text-sm">{error}</div>}

      {loading && (
        <div className="panel p-12 text-center">
          <div className="text-sig-flat font-serif">正在采集信息差数据...</div>
          <div className="text-xs text-ash mt-2 font-mono">东财接口可能限流，请耐心等待</div>
        </div>
      )}

      {data && !loading && (
        <div className="space-y-5 ink-rise">
          {data.errors && data.errors.length > 0 && (
            <div className="panel p-3 border-l-4 border-l-signal-flat text-xs text-graphite">
              <span className="font-mono">部分数据源异常：</span>
              {data.errors.map((e, i) => <div key={i} className="font-mono">{e}</div>)}
            </div>
          )}

          {/* 1. 北向资金汇总 */}
          <NorthboundSection data={data.northbound} />

          {/* 2. 龙虎榜净买额 Top */}
          <LhbSection data={data.lhb_top} onPick={onPick} />

          {/* 3. 限售解禁大额 Top */}
          <RestrictedSection data={data.restricted_top} onPick={onPick} />

          {/* 4. 板块资金流 Top */}
          <SectorFlowSection data={data.sector_flow} />
        </div>
      )}

      {!data && !loading && !error && (
        <div className="panel p-16 text-center">
          <p className="headline text-2xl text-graphite mb-2">信息差看板</p>
          <p className="text-sm text-ash">龙虎榜机构席位 · 北向外资动向 · 限售解禁清单 · 板块资金热力</p>
          <p className="text-xs text-ash mt-3 font-mono">点击「采集」获取当日信息差数据</p>
        </div>
      )}
    </section>
  );
}

// ============ 北向资金 ============
function NorthboundSection({ data }) {
  const { summary = [], history = [] } = data || {};
  const north = summary.filter(s => s.direction === '北向');

  return (
    <div className="panel p-5">
      <div className="flex items-baseline justify-between mb-3">
        <h3 className="font-serif font-semibold text-ink">北向资金</h3>
        <span className="text-xs text-ash font-mono">外资动向 · 沪股通+深股通</span>
      </div>

      {north.length === 0 ? (
        <p className="text-sm text-ash">暂无数据</p>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          {north.map((s, i) => (
            <div key={i} className="border border-rule p-3">
              <div className="flex items-baseline justify-between mb-2">
                <span className="font-serif font-semibold text-ink">{s.board}</span>
                <span className="text-xs text-ash font-mono">{s.date}</span>
              </div>
              <div className="grid grid-cols-3 gap-2 text-sm">
                <div>
                  <div className="text-xs text-ash">净买额(亿)</div>
                  <div className={`font-mono font-semibold ${netClass(s.net_buy)}`}>
                    {fmtYi(s.net_buy)}
                  </div>
                </div>
                <div>
                  <div className="text-xs text-ash">上涨数</div>
                  <div className="font-mono sig-up font-semibold">{s.up_count ?? '—'}</div>
                </div>
                <div>
                  <div className="text-xs text-ash">下跌数</div>
                  <div className="font-mono sig-down font-semibold">{s.down_count ?? '—'}</div>
                </div>
              </div>
              {s.related_index && (
                <div className="mt-2 text-xs text-graphite font-mono">
                  {s.related_index} {fmtPct(s.index_pct)}
                </div>
              )}
            </div>
          ))}
        </div>
      )}

      {/* 历史趋势提示 */}
      {history.length > 0 && (
        <div className="mt-3 pt-3 border-t border-rule/50">
          <div className="text-xs text-ash mb-2 font-mono">近{history.length}日领涨股（外资偏好）</div>
          <div className="flex flex-wrap gap-2">
            {history.slice(0, 10).map((h, i) => (
              <span key={i} className="text-xs font-mono px-2 py-1 border border-rule text-graphite">
                {h.date?.slice(5)} <span className="text-ink font-semibold">{h.leading_stock || '—'}</span>
              </span>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

// ============ 龙虎榜 ============
function LhbSection({ data, onPick }) {
  return (
    <div className="panel p-5">
      <div className="flex items-baseline justify-between mb-3">
        <h3 className="font-serif font-semibold text-ink">龙虎榜 · 净买额 Top</h3>
        <span className="text-xs text-ash font-mono">机构/游资席位异动</span>
      </div>

      {!data || data.length === 0 ? (
        <p className="text-sm text-ash">暂无数据</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm font-mono">
            <thead>
              <tr className="text-ash border-b border-rule text-xs">
                <th className="text-left py-2 px-2 font-normal">代码</th>
                <th className="text-left py-2 px-2 font-normal">名称</th>
                <th className="text-left py-2 px-2 font-normal">上榜日</th>
                <th className="text-left py-2 px-2 font-normal">解读</th>
                <th className="text-right py-2 px-2 font-normal">净买额(亿)</th>
                <th className="text-right py-2 px-2 font-normal">上榜日涨幅</th>
                <th className="text-right py-2 px-2 font-normal">后1日</th>
                <th className="text-right py-2 px-2 font-normal">后5日</th>
              </tr>
            </thead>
            <tbody>
              {data.map((r, i) => (
                <tr key={i} className="border-b border-rule/40 hover:bg-paper/60">
                  <td className="py-1.5 px-2">
                    {onPick ? (
                      <button
                        onClick={() => onPick(r.code)}
                        className="text-ink hover:text-tea underline-offset-2 hover:underline"
                      >
                        {r.code}
                      </button>
                    ) : r.code}
                  </td>
                  <td className="py-1.5 px-2 text-ink font-sans">{r.name}</td>
                  <td className="py-1.5 px-2 text-ash">{r.date}</td>
                  <td className="py-1.5 px-2 text-graphite text-xs font-sans">{r.interpretation}</td>
                  <td className={`py-1.5 px-2 text-right font-semibold ${netClass(r.net_buy)}`}>
                    {fmtYi(r.net_buy)}
                  </td>
                  <td className={`py-1.5 px-2 text-right ${pctClass(r.pct_change)}`}>
                    {fmtPct(r.pct_change)}
                  </td>
                  <td className={`py-1.5 px-2 text-right ${pctClass(r.after_1d)}`}>
                    {r.after_1d !== null ? fmtPct(r.after_1d) : '—'}
                  </td>
                  <td className={`py-1.5 px-2 text-right ${pctClass(r.after_5d)}`}>
                    {r.after_5d !== null ? fmtPct(r.after_5d) : '—'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

// ============ 限售解禁 ============
function RestrictedSection({ data, onPick }) {
  return (
    <div className="panel p-5">
      <div className="flex items-baseline justify-between mb-3">
        <h3 className="font-serif font-semibold text-ink">限售解禁 · 大额 Top</h3>
        <span className="text-xs text-ash font-mono">未来3个月 · 按市值降序</span>
      </div>

      {!data || data.length === 0 ? (
        <p className="text-sm text-ash">暂无数据</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm font-mono">
            <thead>
              <tr className="text-ash border-b border-rule text-xs">
                <th className="text-left py-2 px-2 font-normal">代码</th>
                <th className="text-left py-2 px-2 font-normal">名称</th>
                <th className="text-left py-2 px-2 font-normal">解禁日</th>
                <th className="text-left py-2 px-2 font-normal">类型</th>
                <th className="text-right py-2 px-2 font-normal">解禁市值(亿)</th>
                <th className="text-right py-2 px-2 font-normal">占流通比</th>
              </tr>
            </thead>
            <tbody>
              {data.map((r, i) => (
                <tr key={i} className="border-b border-rule/40 hover:bg-paper/60">
                  <td className="py-1.5 px-2">
                    {onPick ? (
                      <button
                        onClick={() => onPick(r.code)}
                        className="text-ink hover:text-tea underline-offset-2 hover:underline"
                      >
                        {r.code}
                      </button>
                    ) : r.code}
                  </td>
                  <td className="py-1.5 px-2 text-ink font-sans">{r.name}</td>
                  <td className="py-1.5 px-2 text-ash">{r.release_date}</td>
                  <td className="py-1.5 px-2 text-graphite text-xs font-sans">{r.share_type}</td>
                  <td className={`py-1.5 px-2 text-right font-semibold ${r.actual_value > 5e8 ? 'sig-up' : 'text-ink'}`}>
                    {fmtYi(r.actual_value)}
                  </td>
                  <td className={`py-1.5 px-2 text-right ${r.ratio_to_float > 0.1 ? 'sig-up' : 'text-graphite'}`}>
                    {r.ratio_to_float !== null ? `${(r.ratio_to_float * 100).toFixed(2)}%` : '—'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <div className="mt-2 text-xs text-ash font-mono">
        红色标记：解禁市值 &gt; 5亿 或 占流通市值比 &gt; 10%（抛压预警）
      </div>
    </div>
  );
}

// ============ 板块资金流 ============
function SectorFlowSection({ data }) {
  return (
    <div className="panel p-5">
      <div className="flex items-baseline justify-between mb-3">
        <h3 className="font-serif font-semibold text-ink">板块资金流 · 概念 Top</h3>
        <span className="text-xs text-ash font-mono">主力净流入降序</span>
      </div>

      {!data || data.length === 0 ? (
        <p className="text-sm text-ash">暂无数据（可能被限流，稍后重试）</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm font-mono">
            <thead>
              <tr className="text-ash border-b border-rule text-xs">
                <th className="text-left py-2 px-2 font-normal">板块</th>
                <th className="text-right py-2 px-2 font-normal">涨跌幅</th>
                <th className="text-right py-2 px-2 font-normal">主力净流入(亿)</th>
                <th className="text-right py-2 px-2 font-normal">超大单(亿)</th>
                <th className="text-right py-2 px-2 font-normal">大单(亿)</th>
                <th className="text-left py-2 px-2 font-normal">主力净流入最大股</th>
              </tr>
            </thead>
            <tbody>
              {data.map((r, i) => (
                <tr key={i} className="border-b border-rule/40 hover:bg-paper/60">
                  <td className="py-1.5 px-2 text-ink font-sans font-semibold">{r.name}</td>
                  <td className={`py-1.5 px-2 text-right ${pctClass(r.pct_change)}`}>
                    {fmtPct(r.pct_change)}
                  </td>
                  <td className={`py-1.5 px-2 text-right font-semibold ${netClass(r.main_net)}`}>
                    {fmtYi(r.main_net)}
                  </td>
                  <td className={`py-1.5 px-2 text-right ${netClass(r.super_large_net)}`}>
                    {fmtYi(r.super_large_net)}
                  </td>
                  <td className={`py-1.5 px-2 text-right ${netClass(r.large_net)}`}>
                    {fmtYi(r.large_net)}
                  </td>
                  <td className="py-1.5 px-2 text-graphite font-sans">{r.top_stock}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
