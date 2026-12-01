import { useEffect, useState } from 'react';

/**
 * 学习 tab —— 自我学习系统经验看板
 *
 * 后端端点：
 *   GET  /api/learning/stats   经验数据（累计预测/命中率/权重/趋势）
 *   POST /api/learning/verify  手动触发事后验证回填 + 权重自适应
 *
 * 系统行为：每次诊股/AI研判自动落库 → 5 个交易日后
 * 后台自动对照真实涨跌回填命中率 → 按命中率自适应调整评分权重。
 */
const SOURCE_NAMES = {
  ml: '机器学习',
  combined: '综合诊断',
  tech: '技术面',
  news: '新闻面',
  fund: '基本面',
  ai: 'AI 研判',
  pick: '每日选股',
  scan: '全市场扫描',
};

const SCAN_STATUS_NAMES = {
  running: '扫描中',
  scanned: '因子截面完成',
  deep: 'AI 精析中',
  done: '今日完成',
  partial: '部分失败',
};

const REGIME_NAMES = {
  trend_up: '上涨市',
  range: '震荡市',
  trend_down: '下跌市',
};

function fmtRate(r) {
  if (r === null || r === undefined) return '—';
  return (r * 100).toFixed(1) + '%';
}

function fmtPct(v, digits = 1) {
  if (v === null || v === undefined) return '—';
  return (v >= 0 ? '+' : '') + v.toFixed(digits) + '%';
}

function Bar({ value, max = 100 }) {
  const pct = Math.max(0, Math.min(100, (value / max) * 100));
  return (
    <div className="h-1.5 bg-[#ece5d3] rounded-sm overflow-hidden">
      <div className="h-full bg-tea transition-all duration-500" style={{ width: pct + '%' }} />
    </div>
  );
}

export default function LearningPage({ onPick }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [msg, setMsg] = useState('');
  const [busy, setBusy] = useState(''); // verify | ''

  const load = async () => {
    setLoading(true);
    setMsg('');
    try {
      const r = await fetch('/api/learning/stats');
      // 接口故障时必须显式报错（2026-09-01 审查修复：原实现把 {detail} 当有效
      // 数据渲染，整页"静默清零"，用户无法区分"没数据"和"接口挂了"）
      if (!r.ok) {
        let m = `加载失败 (${r.status})`;
        try {
          const e = await r.json();
          m = (e && (e.error || e.detail)) || m;
        } catch { /* 非 JSON */ }
        setMsg(m);
        return;
      }
      const d = await r.json();
      if (d.error) setMsg('加载失败: ' + d.error);
      else setData(d);
    } catch (e) {
      setMsg('加载失败: ' + e.message);
    }
    setLoading(false);
  };

  useEffect(() => { load(); }, []);

  const runVerify = async () => {
    if (busy) return;
    setBusy('verify');
    setMsg('');
    try {
      const r = await fetch('/api/learning/verify', { method: 'POST' });
      const d = await r.json();
      if (d.ok) {
        setMsg(`✓ 验证完成：本次回填 ${d.verify.verified} 条，跳过 ${d.verify.skipped} 条，权重已校准`);
        load();
      } else setMsg('✗ ' + (d.detail || '验证失败'));
    } catch (e) {
      setMsg('✗ ' + e.message);
    }
    setBusy('');
  };

  const total = data?.total || { records: 0, verified: 0, hits: 0, hit_rate: null };
  const weights = data?.weights || {};
  const bySource = data?.by_source || {};
  const sources = Object.keys(bySource).length
    ? Object.keys(bySource)
    : Object.keys(SOURCE_NAMES);

  // 学习引擎 2.0：全市场扫描 / 因子 IC / 基准超额 / 经验洞察 / Top榜 / 收市日报
  const scan = data?.scan_status || null;
  const factorIc = data?.factor_ic || [];
  const insights = data?.insights || [];
  const benchmark = data?.benchmark || null;
  const top10 = data?.scan_top10 || [];
  const report = data?.daily_report || null;

  const DIR_CLS = { UP: 'bg-sig-up', DOWN: 'bg-sig-down', HOLD: 'bg-sig-flat' };
  const DIR_TXT = { UP: '买入', DOWN: '回避', HOLD: '观望' };

  const sourceRows = sources.map((s) => {
    const it = bySource[s] || { count: 0, verified: 0, hits: 0, rate: null };
    return {
      key: s,
      name: SOURCE_NAMES[s] || s,
      count: it.count || 0,
      verified: it.verified || 0,
      hits: it.hits || 0,
      rate: it.rate ?? null,
    };
  }).sort((a, b) => b.verified - a.verified);

  const trend = data?.trend_30d || [];
  const maxTrendCount = Math.max(1, ...trend.map((t) => t.count));

  return (
    <div className="space-y-6">
      {/* 顶栏：标题 + 手动触发 */}
      <div className="flex items-start justify-between flex-wrap gap-3">
        <div>
          <h2 className="headline text-2xl text-ink">经验积累</h2>
          <p className="text-sm text-graphite mt-1 max-w-xl">
            每次诊断自动记录结论，5 个交易日后对照真实涨跌回填命中率，并按命中率自动校准
            技术面 / 新闻面 / 基本面权重。样本越多，越接近你的市场。
          </p>
        </div>
        <div className="flex gap-2">
          <button className="btn-ghost text-sm" onClick={runVerify} disabled={!!busy}>
            {busy === 'verify' ? '验证中…' : '立即验证'}
          </button>
          <button className="btn-ghost text-sm" onClick={load} disabled={loading}>
            刷新
          </button>
        </div>
      </div>

      {msg && <div className="text-sm text-graphite border border-rule px-3 py-2">{msg}</div>}
      {loading && !data && <div className="text-sm text-ash font-mono">加载中…</div>}

      {/* 总览数字：编辑风数字带（hairline 上下包夹，无卡片） */}
      <div className="ink-rise border-y border-rule">
        <div className="grid grid-cols-2 md:grid-cols-4 divide-y divide-rule md:divide-y-0 md:divide-x">
          <div className="py-5 md:pr-6">
            <div className="text-xs text-ash font-mono uppercase tracking-wide">总体命中率</div>
            <div className={`headline text-4xl mt-1 ${total.hit_rate !== null && total.hit_rate >= 0.5 ? 'text-sig-up' : total.hit_rate !== null ? 'text-ink' : 'text-ash'}`}>
              {fmtRate(total.hit_rate)}
            </div>
            <div className="text-xs text-ash mt-1.5 font-mono">
              {total.hits} 命中 / {total.verified} 已验证
            </div>
          </div>
          {[
            ['累计预测', total.records, '诊股 · AI 研判 · 全市场扫描'],
            ['已验证', total.verified, '5 个交易日后自动回填'],
            ['预测命中', total.hits, '方向判断正确次数'],
          ].map(([label, val, note]) => (
            <div key={label} className="py-5 md:px-6">
              <div className="text-xs text-ash font-mono uppercase tracking-wide">{label}</div>
              <div className="headline text-3xl text-ink mt-1 tabular-nums">{val}</div>
              <div className="text-xs text-ash mt-1.5">{note}</div>
            </div>
          ))}
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* 各信号源命中率 */}
        <div className="panel p-5 ink-rise" style={{ animationDelay: '60ms' }}>
          <h3 className="text-sm font-serif font-semibold text-ink mb-4">各信号源命中率</h3>
          {sourceRows.length === 0 ? (
            <div className="text-sm text-ash">还没有预测记录，先去诊股吧</div>
          ) : (
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left text-xs text-ash font-mono uppercase tracking-wide border-b border-rule">
                  <th className="py-2 pr-3">信号源</th>
                  <th className="py-2 pr-3 text-right">已验证</th>
                  <th className="py-2 pr-3 text-right">命中</th>
                  <th className="py-2 pr-3 text-right">命中率</th>
                  <th className="py-2 w-1/3">分布</th>
                </tr>
              </thead>
              <tbody>
                {sourceRows.map((r) => (
                  <tr key={r.key} className="border-b border-rule/50 last:border-0 hover:bg-[#f3eddd]/60 transition-colors">
                    <td className="py-2 pr-3 text-graphite">{r.name}</td>
                    <td className="py-2 pr-3 text-right font-mono">{r.verified}</td>
                    <td className="py-2 pr-3 text-right font-mono">{r.hits}</td>
                    <td className={`py-2 pr-3 text-right font-mono ${r.rate !== null && r.rate >= 0.5 ? 'text-sig-up' : ''}`}>
                      {fmtRate(r.rate)}
                    </td>
                    <td className="py-2">
                      <Bar value={r.rate !== null ? r.rate * 100 : 0} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <p className="text-xs text-ash mt-3">
            命中率 = 方向判断正确次数 ÷ 已验证次数；综合诊断 {`>`}50 分记上涨、{`<`}50 记下跌。
          </p>
        </div>

        <div className="space-y-6">
          {/* 当前生效权重 */}
          <div className="panel p-5">
            <h3 className="text-sm font-serif font-semibold text-ink mb-1">当前评分权重</h3>
            <p className="text-xs text-ash mb-4">
              按「市场状态 × 历史命中率」动态校准：上涨市偏技术、震荡市偏新闻、
              下跌市偏基本面；经验越积累越贴合你的市场
            </p>
            <div className="space-y-3">
              {[['tech', '技术面'], ['news', '新闻面'], ['fund', '基本面']].map(([k, name]) => (
                <div key={k}>
                  <div className="flex justify-between text-sm mb-1">
                    <span className="text-graphite">{name}</span>
                    <span className="font-mono">{Math.round((weights[k] || 0) * 100)}%</span>
                  </div>
                  <Bar value={(weights[k] || 0) * 100} />
                </div>
              ))}
            </div>
          </div>

          {/* 最常预测的股票 */}
          <div className="panel p-5">
            <h3 className="text-sm font-serif font-semibold text-ink mb-3">最常预测的标的</h3>
            {!data?.top_symbols?.length ? (
              <div className="text-sm text-ash">暂无数据</div>
            ) : (
              <ul className="text-sm divide-y divide-rule/50">
                {data.top_symbols.slice(0, 6).map((s) => (
                  <li key={s.symbol} className="py-2 flex justify-between items-center">
                    <span
                      className="font-mono text-graphite underline decoration-dotted underline-offset-4 hover:text-tea cursor-pointer"
                      onClick={() => onPick && onPick(s.symbol)}
                      title="去诊股"
                    >{s.symbol}</span>
                    <span className="text-xs text-ash">
                      {s.count} 次预测{s.hits ? ` · 命中 ${s.hits}` : ''}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      </div>

      {/* 近 30 天预测趋势 */}
      <div className="panel p-5 ink-rise" style={{ animationDelay: '120ms' }}>
        <h3 className="text-sm font-serif font-semibold text-ink mb-4">近 30 天每日预测（已验证）</h3>
        {trend.length === 0 ? (
          <div className="border border-dashed border-rule rounded-sm px-4 py-6 text-center">
            <div className="text-sm text-graphite">等待第一批预测验证完成</div>
            <div className="text-xs text-ash mt-1.5">每笔预测需 5 个交易日后对照真实涨跌出结果</div>
          </div>
        ) : (
          <div className="flex items-end gap-1 h-28">
            {trend.map((t) => (
              <div key={t.date} className="flex-1 flex flex-col justify-end items-center group relative">
                <div
                  className={`w-full rounded-sm transition-all duration-200 group-hover:opacity-100 ${t.rate !== null && t.rate >= 0.5 ? 'bg-[#b8341f]/70 group-hover:bg-[#b8341f]' : 'bg-[#0e5e54]/50 group-hover:bg-[#0e5e54]'}`}
                  style={{ height: Math.max(3, (t.count / maxTrendCount) * 88) + 'px' }}
                />
                <div className="absolute bottom-full mb-1 hidden group-hover:block bg-ink text-paper text-[10px] px-1.5 py-0.5 rounded-sm whitespace-nowrap z-10">
                  {t.date} · {t.count} 条 · 命中 {fmtRate(t.rate)}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* ===== 学习引擎 2.0：全市场扫描 + 因子有效性 + 经验洞察 ===== */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* 全市场扫描状态 + 因子有效性（IC） */}
        <div className="panel p-5 ink-rise" style={{ animationDelay: '180ms' }}>
          <div className="flex items-start justify-between gap-3 mb-1">
            <h3 className="text-sm font-serif font-semibold text-ink">全市场扫描</h3>
            {scan && (
              <span className={`text-xs font-mono px-2 py-0.5 rounded-sm flex items-center gap-1.5 ${scan.status === 'partial' ? 'text-[#b8341f] bg-[#b8341f]/10' : 'text-tea bg-tea/10'}`}>
                {(scan.status === 'running' || scan.status === 'deep') && (
                  <span className="w-1.5 h-1.5 rounded-full bg-current animate-pulse" aria-hidden="true" />
                )}
                {SCAN_STATUS_NAMES[scan.status] || scan.status}
              </span>
            )}
          </div>
          <p className="text-xs text-ash mb-4 max-w-md">
            每交易日 17:00 自动扫描全市场（约 5500 只），30 个量价因子打分排名，Top50 交给 AI 精析
          </p>
          {!scan ? (
            <div className="border border-dashed border-rule rounded-sm px-4 py-6 text-center mb-4">
              <div className="text-sm text-graphite">还没有扫描记录</div>
              <div className="text-xs text-ash mt-1.5">下一个交易日 17:00 自动开始</div>
            </div>
          ) : (
            <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4">
              <div>
                <div className="text-xs text-ash font-mono uppercase tracking-wide">扫描日期</div>
                <div className="font-mono text-ink mt-1">{scan.date || '—'}</div>
              </div>
              <div>
                <div className="text-xs text-ash font-mono uppercase tracking-wide">全市场覆盖</div>
                <div className="font-mono text-ink mt-1">{scan.universe ?? '—'}</div>
              </div>
              <div>
                <div className="text-xs text-ash font-mono uppercase tracking-wide">因子评分</div>
                <div className="font-mono text-ink mt-1">{scan.scanned ?? '—'}</div>
              </div>
              <div>
                <div className="text-xs text-ash font-mono uppercase tracking-wide">市场状态</div>
                <div className="font-mono text-ink mt-1">{REGIME_NAMES[scan.regime] || '—'}</div>
              </div>
            </div>
          )}

          {scan && top10.length > 0 && (
            <div className="mb-4">
              <h4 className="text-xs font-mono uppercase tracking-wide text-ash mb-2">今日 Top 榜（因子排名 + AI 精析）</h4>
              <div className="overflow-x-auto">
                <table className="w-full text-sm">
                  <tbody>
                    {top10.map((t) => (
                      <tr key={t.symbol} className="border-b border-rule/50 last:border-0 hover:bg-[#f3eddd]/60 transition-colors">
                        <td className="py-1.5 pr-2 text-ash font-mono w-8">{t.rank}</td>
                        <td className="py-1.5 pr-3">
                          <span
                            className="text-ink font-medium underline decoration-dotted underline-offset-4 hover:text-tea cursor-pointer"
                            onClick={() => onPick && onPick(t.symbol)}
                            title="去诊股"
                          >{t.symbol}</span>
                          {t.name && <span className="ml-2 text-graphite">{t.name}</span>}
                        </td>
                        <td className="py-1.5 pr-3 text-right font-mono text-graphite">{t.score?.toFixed(1)}</td>
                        <td className="py-1.5 pr-3 text-right">
                          {t.direction ? (
                            <span className={`${DIR_CLS[t.direction] || 'bg-sig-flat'} text-paper text-[10px] font-mono px-1.5 py-0.5 rounded-sm`}>
                              {DIR_TXT[t.direction] || t.direction}
                            </span>
                          ) : (
                            <span className="text-ash text-xs">待精析</span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          <h4 className="text-xs font-mono uppercase tracking-wide text-ash border-t border-rule pt-4 mb-3">
            因子有效性（近 20 个统计日 IC / ICIR）
          </h4>
          {factorIc.length === 0 ? (
            <div className="border border-dashed border-rule rounded-sm px-4 py-6 text-center">
              <div className="text-sm text-graphite">IC 统计还在积累中</div>
              <div className="text-xs text-ash mt-1.5">
                因子有效性由每日 17:00 扫描自动统计，约 1-2 周后开始排名并淘汰失效因子
              </div>
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="text-left text-xs text-ash font-mono uppercase tracking-wide border-b border-rule">
                    <th className="py-2 pr-3">因子</th>
                    <th className="py-2 pr-3 text-right">IC 均值</th>
                    <th className="py-2 pr-3 text-right">ICIR</th>
                    <th className="py-2 pr-3 text-right">样本</th>
                    <th className="py-2 pr-3 text-right">有效</th>
                  </tr>
                </thead>
                <tbody>
                  {factorIc.slice(0, 8).map((f) => (
                    <tr key={f.factor} className="border-b border-rule/50 last:border-0 hover:bg-[#f3eddd]/60 transition-colors">
                      <td className="py-2 pr-3 text-graphite" title={f.desc}>{f.factor}</td>
                      <td className="py-2 pr-3 text-right font-mono">{f.ic_mean}</td>
                      <td className={`py-2 pr-3 text-right font-mono ${f.icir > 0 ? 'text-sig-up' : f.icir < 0 ? 'text-sig-down' : ''}`}>
                        {f.icir ?? '—'}
                      </td>
                      <td className="py-2 pr-3 text-right font-mono">{f.samples}</td>
                      <td className="py-2 pr-3 text-right">
                        {f.effective === null || f.effective === undefined
                          ? '—'
                          : f.effective
                            ? <span className="text-sig-up">✓</span>
                            : <span className="text-ash">×（拟淘汰）</span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>

        {/* 经验洞察 + 基准超额 */}
        <div className="panel p-5 ink-rise" style={{ animationDelay: '240ms' }}>
          <h3 className="text-sm font-serif font-semibold text-ink mb-1">经验洞察</h3>
          <p className="text-xs text-ash mb-4">
            每晚把近期预测验证结果蒸馏成结构化经验（分市场状态），诊股时自动注入 AI 参考
          </p>
          {insights.length === 0 ? (
            <div className="border border-dashed border-rule rounded-sm px-4 py-6 text-center mb-4">
              <div className="text-sm text-graphite">还没有经验洞察</div>
              <div className="text-xs text-ash mt-1.5">
                需要先积累几天已验证的预测（约 5 个交易日），系统才开始蒸馏规律
              </div>
            </div>
          ) : (
            <ul className="space-y-3 mb-4">
              {insights.map((it, i) => (
                <li key={i} className="border border-rule/60 rounded-sm px-3 py-2.5 hover:border-tea/40 transition-colors">
                  <div className="flex items-center gap-2 mb-1.5">
                    <span className="text-[10px] font-mono px-1.5 py-0.5 rounded-sm bg-tea/10 text-tea">
                      {REGIME_NAMES[it.regime] || it.regime || '通用'}
                    </span>
                    <div className="flex-1">
                      <Bar value={(it.confidence || 0) * 100} />
                    </div>
                    <span className="text-[10px] text-ash font-mono whitespace-nowrap">
                      置信度 {Math.round((it.confidence || 0) * 100)}%
                    </span>
                  </div>
                  <div className="text-sm text-ink leading-relaxed">{it.pattern}</div>
                  {it.evidence && <div className="text-xs text-ash mt-1.5 leading-relaxed">依据：{it.evidence}</div>}
                </li>
              ))}
            </ul>
          )}

          <div className="border-t border-rule pt-4">
            <h4 className="text-xs font-mono uppercase tracking-wide text-ash mb-2">相对基准（沪深300）超额收益</h4>
            {!benchmark || benchmark.avg_excess_pct === null || benchmark.avg_excess_pct === undefined ? (
              <div className="text-sm text-ash">
                等待第一批预测验证——评估看相对沪深300的超额，不看绝对涨跌
              </div>
            ) : (
              <div className="flex items-baseline gap-2">
                <span className={`headline text-2xl ${benchmark.avg_excess_pct >= 0 ? 'text-sig-up' : 'text-sig-down'}`}>
                  {fmtPct(benchmark.avg_excess_pct, 2)}
                </span>
                <span className="text-xs text-ash">平均超额 / {benchmark.samples} 个已验证样本</span>
              </div>
            )}
          </div>
        </div>
      </div>

      {/* 收市日报：每日流水线末尾自动生成 */}
      <div className="panel p-5 ink-rise" style={{ animationDelay: '300ms' }}>
        <div className="flex items-start justify-between gap-3 mb-1">
          <h3 className="text-sm font-serif font-semibold text-ink">收市日报</h3>
          {report && (
            <span className="text-xs font-mono px-2 py-0.5 rounded-sm text-tea bg-tea/10">{report.date}</span>
          )}
        </div>
        <p className="text-xs text-ash mb-4 max-w-md">
          每个交易日收市后自动生成：当日全市场扫描结果、AI 精析方向、新蒸馏的经验与验证进度
        </p>
        {!report ? (
          <div className="border border-dashed border-rule rounded-sm px-4 py-6 text-center">
            <div className="text-sm text-graphite">第一份日报将在收市后自动生成</div>
            <div className="text-xs text-ash mt-1.5">每交易日 17:00 流水线跑完即出，无需任何操作</div>
          </div>
        ) : (
          <>
            <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4">
              <div>
                <div className="text-xs text-ash font-mono uppercase tracking-wide">市场状态</div>
                <div className="font-mono text-ink mt-1">{REGIME_NAMES[report.regime] || '—'}</div>
              </div>
              <div>
                <div className="text-xs text-ash font-mono uppercase tracking-wide">全市场覆盖</div>
                <div className="font-mono text-ink mt-1">{report.universe ?? '—'}</div>
              </div>
              <div>
                <div className="text-xs text-ash font-mono uppercase tracking-wide">AI 精析</div>
                <div className="font-mono text-ink mt-1">{report.deep_done ?? '—'} 只</div>
              </div>
              <div>
                <div className="text-xs text-ash font-mono uppercase tracking-wide">今日验证</div>
                <div className="font-mono text-ink mt-1">
                  {report.verify?.verified_today ?? 0} 条
                  {(report.verify?.hits_today ?? 0) > 0 && (
                    <span className="ml-1.5 text-sig-up">命中 {report.verify.hits_today}</span>
                  )}
                </div>
              </div>
            </div>
            <div className="border-t border-rule pt-3 space-y-1.5">
              {(report.top10 || []).slice(0, 3).map((t) => (
                <div key={t.symbol} className="flex items-center gap-2 text-sm">
                  <span className="text-ash font-mono text-xs w-6">{t.rank}</span>
                  <span className="text-ink font-medium">{t.symbol}</span>
                  {t.name && <span className="text-graphite">{t.name}</span>}
                  <span className="ml-auto flex items-center gap-2">
                    <span className="font-mono text-xs text-ash">{t.score?.toFixed(1)}</span>
                    {t.direction && (
                      <span className={`${DIR_CLS[t.direction] || 'bg-sig-flat'} text-paper text-[10px] font-mono px-1.5 py-0.5 rounded-sm`}>
                        {DIR_TXT[t.direction] || t.direction}
                      </span>
                    )}
                  </span>
                </div>
              ))}
              <div className="flex items-center gap-2 text-sm pt-1 text-ash">
                <span>新蒸馏经验 { (report.insights || []).length} 条</span>
                <span className="text-rule">·</span>
                <span>待验证 {report.verify?.pending ?? '—'} 条</span>
              </div>
            </div>
          </>
        )}
      </div>

    </div>
  );
}
