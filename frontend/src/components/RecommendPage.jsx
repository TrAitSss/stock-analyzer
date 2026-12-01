import { useState, useEffect, useRef } from 'react';
import ReactECharts from 'echarts-for-react';

/* 选手视角（2026-11-18）：股林大会四个机械选手，规则见后端 player_view.py */
const PLAYER_KEYS = [
  ['gatekeeper', '守门员'],
  ['factorv2', '因子修士'],
  ['factor', '因子信徒'],
  ['picker', '审股信徒'],
];

export default function RecommendPage({ initialSymbol }) {
  const [symbol, setSymbol] = useState(String(initialSymbol || '000001'));
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [watched, setWatched] = useState(false);
  const [watchLoading, setWatchLoading] = useState(false);
  // 记一笔建仓（Phase4：诊股页看完结论直接登记，避免折回今日页）
  const [quickMsg, setQuickMsg] = useState(null);

  // 选手视角（2026-11-18）：按股林大会机械选手规则判断这只票会不会被买
  const [pv, setPv] = useState(null);
  useEffect(() => {
    if (!data?.symbol) { setPv(null); return; }
    let stale = false;
    fetch(`/api/arena/view?symbol=${encodeURIComponent(data.symbol)}`)
      .then(r => (r.ok ? r.json() : null))
      .then(d => { if (!stale) setPv(d); })
      .catch(() => { /* 选手视角失败不影响诊股主体 */ });
    return () => { stale = true; };
  }, [data?.symbol]);

  const quickAdd = async () => {
    const sym = String(symbol).trim();
    if (!sym) return;
    const volStr = window.prompt(`登记建仓 ${sym}\n买入股数：`, '100');
    if (volStr == null) return;
    const volume = parseInt(volStr, 10);
    if (!Number.isInteger(volume) || volume <= 0) { setQuickMsg('股数需为正整数'); return; }
    const close = data?.close ?? data?.latest_close;
    const costStr = window.prompt(`成本价（默认 ${close ?? '—'}）：`, close != null ? String(close) : '');
    if (costStr == null) return;
    const cost = costStr.trim() === '' ? null : parseFloat(costStr);
    try {
      const r = await fetch('/api/ai/portfolio/quick-add', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ symbol: sym, volume, cost: (cost != null && isFinite(cost) && cost > 0) ? cost : null }),
      });
      const d = await r.json();
      setQuickMsg(r.ok ? ((d && d.reply) || '✓ 已登记') : ((d && (d.error || d.detail)) || `请求失败 (${r.status})`));
    } catch (e) {
      setQuickMsg('登记失败: ' + e.message);
    }
  };

  // AI 研判状态
  const [aiData, setAiData] = useState(null);
  const [aiLoading, setAiLoading] = useState(false);
  const [aiError, setAiError] = useState('');

  // 指数定投信号（2026-09-16）：沪深300 估值水位五档建议，挂载时读一次（数据每日 17:00 刷新）
  const [dca, setDca] = useState(null);
  const [dcaMsg, setDcaMsg] = useState('');
  useEffect(() => {
    let stale = false;
    fetch('/api/dca/signal')
      .then(r => r.json())
      .then(d => { if (!stale) { setDca(d.signal || null); setDcaMsg(d.reason || ''); } })
      .catch(() => {});
    return () => { stale = true; };
  }, []);

  // 检查当前 symbol 是否已在自选股（debounce 300ms + stale 守卫：
  // 原实现逐键发请求且慢的旧响应会覆盖新 symbol 的收藏状态，2026-09-01 审查修复）
  useEffect(() => {
    if (!symbol) { setWatched(false); return; }
    let stale = false;
    const t = setTimeout(() => {
      fetch('/api/watchlist')
        .then(r => r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`)))
        .then(d => {
          if (!stale) setWatched((d.items || []).some(it => it.symbol === String(symbol).trim()));
        })
        .catch(() => { if (!stale) setWatched(false); });
    }, 300);
    return () => { stale = true; clearTimeout(t); };
  }, [symbol]);

  // 父组件传入新的 initialSymbol 时（持仓/信息差"诊股"跳转），填入并自动诊股
  // 首次挂载 initialSymbol 为 null 时不触发；之后每次跳转都重新分析
  useEffect(() => {
    if (!initialSymbol) return;
    // 防御：跳转参数可能是对象（误传整行记录/鼠标事件对象 MouseEvent）。
    // 对象里提取不到 symbol/code 字段（如 MouseEvent）→ 直接忽略本次跳转，
    // 绝不 String(对象) → "[object Object]" 变成请求参数。
    let sym;
    if (typeof initialSymbol === 'object') {
      sym = initialSymbol.symbol ?? initialSymbol.code;
      if (typeof sym !== 'string' || !sym.trim()) return;
    } else {
      sym = initialSymbol;
    }
    sym = String(sym).trim();
    if (!sym) return;
    setSymbol(sym);
    fetchRecommend(sym);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialSymbol]);

  // 诊股主请求序号（仅 fetchRecommend 使用，防止慢的旧请求覆盖新 symbol 的结果）
  const reqIdRef = useRef(0);
  // AI 研判独立序号：与诊股请求并发时互不覆盖。
  // 原实现共用 reqIdRef，任一请求在途时其他请求一发起就会使在途结果被静默丢弃，
  // 且被丢弃方提前 return 跳过了 setLoading(false)，导致加载状态永久卡死。
  const aiReqRef = useRef(0);

  // 归一化股票代码：全角数字→半角，剔除空格/零宽字符。
  // 修复：中文输入法全角状态输入 ３０１２３６、或复制粘贴带入不可见字符时，
  // /^\d{6}$/ 会误拦合法代码（用户看到"请输入 6 位数字股票代码"但明明输入了 301236）。
  const normalizeSymbol = (raw) =>
    String(raw)
      .replace(/[\s\u200b-\u200f\uFEFF]/g, '')
      .replace(/[０-９]/g, c => String.fromCharCode(c.charCodeAt(0) - 0xFEE0))
      .trim();

  const fetchRecommend = async (sym) => {
    // 防御：onClick={fetchRecommend} 会把 MouseEvent 当 sym 传入（用户点「诊股」按钮
    // 报"收到「[object Object]」"的根因）。对象取 symbol/code 字段，取不到回落输入框，
    // 绝不 String(对象)。
    if (sym && typeof sym === 'object') {
      sym = sym.symbol ?? sym.code;
    }
    const raw = String(sym || symbol);
    // 归一化后再校验，绝不因全角/不可见字符误拦合法代码
    const target = normalizeSymbol(raw);
    // 最终兜底：非 6 位数字代码（含被污染成 "[object Object]" 的对象）一律拦截，
    // 绝不发垃圾请求。错误信息带上实际收到的字符，一眼定位输入问题。
    if (!target || !/^\d{6}$/.test(target)) {
      setError(`股票代码格式不正确：收到「${raw}」（需 6 位数字，如 000001）`);
      setLoading(false);
      return;
    }
    const myId = ++reqIdRef.current;
    // 切换代码：作废在途的 AI 请求，并重置其 loading，避免旧加载状态卡死
    aiReqRef.current++;
    setLoading(true);
    setError('');
    setData(null);
    // 重置 AI 研判（避免上一次结论误导）
    setAiData(null);
    setAiError('');
    setAiLoading(false);
    try {
      const res = await fetch(`/api/recommend?symbol=${target}`);
      if (!res.ok) {
        let msg = `请求失败 (${res.status})`;
        try {
          const e = await res.json();
          msg = (e && (e.detail || e.error)) || msg;
        } catch (_) { /* 非 JSON 响应忽略 */ }
        if (myId === reqIdRef.current) setError(msg);
        return;
      }
      const d = await res.json();
      if (myId !== reqIdRef.current) return; // 已有更新请求，丢弃本次结果
      if (d.error) {
        setError(d.error);
      } else {
        setData(d);
      }
    } catch (e) {
      if (myId !== reqIdRef.current) return;
      setError('请求失败: ' + e.message);
    }
    if (myId === reqIdRef.current) setLoading(false);
  };

  const fetchAiResearch = async () => {
    const myId = ++aiReqRef.current;
    setAiLoading(true);
    setAiError('');
    setAiData(null);
    try {
      const res = await fetch(`/api/ai/research?symbol=${normalizeSymbol(symbol)}`);
      if (!res.ok) {
        // 非 200（401/429/500...）统一解析错误信息，避免误当成功导致研判区空白
        let msg = `请求失败 (${res.status})`;
        try {
          const e = await res.json();
          msg = (e && (e.detail || e.error)) || msg;
        } catch (_) { /* 非 JSON 响应忽略 */ }
        if (myId === aiReqRef.current) {
          if (res.status === 401) setAiError('登录已过期，请重新登录后再使用 AI 研判');
          else setAiError(msg);
        }
        return;
      }
      const d = await res.json();
      if (myId !== aiReqRef.current) return;
      if (d.error) {
        setAiError(d.error);
      } else {
        setAiData(d);
      }
    } catch (e) {
      if (myId === aiReqRef.current) setAiError('AI 请求失败: ' + e.message);
    } finally {
      // 无论成功/失败/被更新请求作废，只要仍是当前请求就结束 loading，防止永久转圈
      if (myId === aiReqRef.current) setAiLoading(false);
    }
  };

  const toggleWatch = async () => {
    const sym = String(symbol).trim();
    if (!sym) return;
    setWatchLoading(true);
    try {
      if (watched) {
        const r = await fetch(`/api/watchlist/${encodeURIComponent(sym)}`, { method: 'DELETE' });
        if (r.ok) setWatched(false); else setError('取消收藏失败，请刷新后重试');
      } else {
        const r = await fetch(`/api/watchlist?symbol=${encodeURIComponent(sym)}`, { method: 'POST' });
        if (r.ok) setWatched(true); else setError('收藏失败，请刷新后重试');
      }
    } catch (e) {
      setError('收藏操作失败: ' + e.message);
    }
    setWatchLoading(false);
  };

  const verdictConfig = {
    BUY: { cls: 'bg-sig-up', text: '建议买入' },
    SELL: { cls: 'bg-sig-down', text: '建议卖出' },
    HOLD: { cls: 'bg-sig-flat', text: '建议观望' },
  };

  const vc = data ? verdictConfig[data.verdict] : null;

  // 雷达图
  const radarOption = data?.radar ? {
    backgroundColor: 'transparent',
    radar: {
      indicator: data.radar.map(r => ({ name: r.name, max: 100 })),
      shape: 'polygon',
      splitNumber: 4,
      axisName: { color: '#4a4640', fontSize: 12 },
      splitLine: { lineStyle: { color: '#d8d1c0' } },
      splitArea: { areaStyle: { color: ['#fbf7ec', '#f5f1e8'] } },
      axisLine: { lineStyle: { color: '#d8d1c0' } },
    },
    series: [{
      type: 'radar',
      data: [{
        value: data.radar.map(r => r.value),
        name: '综合评分',
        areaStyle: { color: 'rgba(14, 94, 84, 0.18)' },
        lineStyle: { color: '#0e5e54', width: 2 },
        itemStyle: { color: '#0e5e54' },
        label: { show: true, color: '#1a1814', fontSize: 11 },
      }],
    }],
  } : null;

  return (
    <section className="max-w-4xl">
      {/* 搜索栏 */}
      <div className="flex gap-2 mb-6">
        <input
          value={symbol}
          onChange={e => setSymbol(e.target.value)}
          onKeyDown={e => e.key === 'Enter' && !loading && fetchRecommend()}
          placeholder="输入股票代码，如 000001（平安银行）、600519（茅台）"
          className="flex-1 font-mono text-base"
        />
        <button onClick={() => fetchRecommend()} disabled={loading} className="btn-primary">
          {loading ? '分析中' : '诊股'}
        </button>
        <button
          onClick={toggleWatch}
          disabled={watchLoading || !String(symbol).trim()}
          className={watched ? 'btn-ghost' : 'btn-primary'}
          title={watched ? '已收藏，点击移除' : '加入自选股'}
        >
          {watchLoading ? '...' : watched ? '已收藏' : '收藏'}
        </button>
        <button
          onClick={quickAdd}
          disabled={!String(symbol).trim()}
          className="btn-ghost text-sm"
          title="登记建仓（写入持仓页手动持仓）"
        >
          记一笔
        </button>
      </div>
      {quickMsg && (
        <div className={`text-sm mb-4 ${quickMsg.startsWith('✓') ? 'text-tea' : 'text-sig-up'}`}>
          {quickMsg}
        </div>
      )}

      {/* 周内位置标签（2026-09-14）：周内效应提示，本地判断星期，统计数字以推送/实证注入为准 */}
      {(() => {
        const wd = new Date().getDay(); // 0=周日..6=周六
        if (wd === 4 || wd === 5) {
          return (
            <div className="panel p-3 mb-4 text-sm border-l-2 border-l-[#b8341f] text-graphite">
              <span className="text-[#b8341f] font-semibold">周内弱势日（{wd === 4 ? '周四' : '周五'}）</span>
              　统计上大盘周四、周五偏弱（近一年胜率 41%~47%），系统后半周 BUY 推荐的 5 日平均成绩也弱于前半周。若非急票，可考虑等下周一开盘再操作。
            </div>
          );
        }
        if (wd === 1 || wd === 3) {
          return (
            <div className="panel p-3 mb-4 text-sm border-l-2 border-l-tea text-graphite">
              <span className="text-tea font-semibold">周内强势日（{wd === 1 ? '周一' : '周三'}）</span>
              　统计上大盘该日上涨概率较高（近一年胜率 65%~71%）。仅供参考，不构成建议。
            </div>
          );
        }
        return null;
      })()}

      {/* 指数定投信号卡片（2026-09-16）：五档水位，家人只需记住「1 份 = 多少钱」 */}
      {dca ? (() => {
        const cheap = dca.band === '深度低估' || dca.band === '偏低';
        const dear = dca.band === '偏高' || dca.band === '高估';
        const cls = cheap ? 'text-tea border-l-tea' : dear ? 'text-[#b8341f] border-l-[#b8341f]' : 'text-ink border-l-rule';
        return (
          <div className={`panel p-4 mb-4 border-l-2 ${cls}`}>
            <div className="flex items-baseline justify-between flex-wrap gap-2 mb-1">
              <div className="text-sm">
                <span className="font-serif font-semibold text-ink">指数定投信号</span>
                <span className="text-ash text-xs font-mono ml-2">{dca.index_name} · {dca.date} 估值数据</span>
              </div>
              <div className="font-mono text-lg font-bold">
                {dca.multiplier === 0 ? '暂停定投' : `建议投 ${dca.multiplier} 份`}
              </div>
            </div>
            <div className="text-sm text-graphite leading-relaxed">
              {dca.index_name} 估值<b>{dca.band}</b>（市盈率 {dca.pe}，位于近 10 年 {Math.round(dca.percentile)}% 水位）——{dca.advice}。
              「1 份」的金额由你自己定（比如 1000 元）：越便宜买越多、越贵买越少，长期下来自然做到低买高卖。适用于指数基金定投，与个股诊股互相独立。
            </div>
          </div>
        );
      })() : dcaMsg ? (
        <div className="panel p-3 mb-4 text-sm text-ash">定投信号：{dcaMsg}</div>
      ) : null}

      {error && (
        <div className="panel p-6 text-center text-sig-up mb-4">{error}</div>
      )}

      {loading && (
        <div className="panel p-12 text-center">
          <div className="text-sig-flat font-serif text-lg mb-1">正在综合分析 {symbol}</div>
          <div className="text-ash text-sm font-mono">技术信号 · 新闻情绪 · 基本面</div>
        </div>
      )}

      {data && vc && (
        <div className="space-y-4 ink-rise">
          {/* 大字判断 */}
          <div className={`${vc.cls} p-6`}>
            <div className="font-mono text-xs opacity-80 mb-2">
              {data.symbol} · {data.date}
            </div>
            <div className="headline text-6xl mb-3">{vc.text}</div>
            <div className="flex items-baseline gap-6 flex-wrap">
              <div>
                <span className="text-xs opacity-70">综合评分</span>
                <span className="font-mono text-3xl font-bold ml-2">{data.combined_score}</span>
                <span className="text-xs opacity-70 ml-1">/100</span>
              </div>
              <div>
                <span className="text-xs opacity-70">置信度</span>
                <span className="font-mono text-lg ml-2">{Math.round(data.confidence * 100)}%</span>
              </div>
              <div className="font-mono text-sm">
                ¥{data.close}
                <span className={`ml-2 ${data.pct_change >= 0 ? '' : 'opacity-90'}`}>
                  {data.pct_change >= 0 ? '↑' : '↓'} {Math.abs(data.pct_change)}%
                </span>
                <span className="ml-3 opacity-80">{data.trend}</span>
              </div>
            </div>
          </div>

          {/* 仓位建议 */}
          {data.position_advice && (
            <div className="panel p-4 border-l-2 border-l-tea">
              <div className="text-tea text-xs font-mono mb-1">仓位建议</div>
              <div className="text-ink">{data.position_advice}</div>
            </div>
          )}

          {/* 选手视角（2026-11-18）：独立于诊股结论的第二意见 */}
          {pv && pv.players && (
            <div className="panel p-5">
              <div className="flex items-center justify-between flex-wrap gap-2 mb-3">
                <h3 className="font-serif font-semibold text-ink text-lg">选手视角</h3>
                <span className="text-xs font-mono text-ash">
                  {pv.gate?.closed
                    ? `守门员熔断 t=${pv.gate.t_nw4}，不开新仓`
                    : (pv.gate?.t_nw4 == null
                      ? '守门员自检数据不足'
                      : `守门员未熔断 t=${pv.gate.t_nw4}`)}
                </span>
              </div>
              <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
                {PLAYER_KEYS.map(([k, label]) => {
                  const d = pv.players[k] || {};
                  return (
                    <div key={k} className="border border-rule p-2.5">
                      <div className="flex items-center justify-between gap-1">
                        <span className="text-sm font-serif text-ink">{label}</span>
                        <span className={`font-mono text-xs ${d.buy ? 'text-tea' : 'text-ash'}`}>
                          {d.buy ? '会买' : '不买'}
                        </span>
                      </div>
                      <div className="text-xs text-ash mt-1 leading-snug">{d.why || '--'}</div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {/* 大白话总结 */}
          <div className="panel p-5">
            <h3 className="font-serif font-semibold text-ink mb-2 text-lg">操作建议</h3>
            <p className="text-graphite leading-relaxed">{data.summary}</p>
          </div>

          {/* AI 综合研判 */}
          <div className="panel p-5 border-l-2 border-l-tea">
            <div className="flex items-center justify-between mb-3 flex-wrap gap-2">
              <h3 className="font-serif font-semibold text-ink text-lg flex items-center gap-2">
                AI 综合研判
                <span className="text-xs font-mono text-ash border border-rule px-1.5 py-0.5">DeepSeek</span>
              </h3>
              <button
                onClick={fetchAiResearch}
                disabled={aiLoading}
                className="btn-primary text-sm"
              >
                {aiLoading ? 'AI 分析中…' : aiData ? '重新研判' : '调用 AI 研判'}
              </button>
            </div>

            {aiLoading && (
              <div className="text-center py-8">
                <div className="text-graphite font-serif mb-1">DeepSeek 正在综合研判 {symbol}</div>
                <div className="text-ash text-xs font-mono">
                  技术 · 新闻 · 基本面 三维度推理（约 10-30 秒）
                </div>
              </div>
            )}

            {aiError && !aiLoading && (
              <div className="text-sig-up text-sm py-4 px-3 bg-paper border border-rule">
                ⚠ {aiError}
              </div>
            )}

            {aiData && !aiLoading && (
              <div className="space-y-4 ink-rise">
                {/* 结论横条 */}
                <div className={`p-4 ${aiData.verdict === 'BUY' ? 'bg-sig-up' : aiData.verdict === 'SELL' ? 'bg-sig-down' : 'bg-sig-flat'}`}>
                  <div className="flex items-baseline justify-between flex-wrap gap-3">
                    <div>
                      <span className="font-mono text-xs opacity-80">{aiData.verdict}</span>
                      <span className="headline text-3xl ml-2">
                        {aiData.verdict === 'BUY' ? '看多' : aiData.verdict === 'SELL' ? '看空' : '观望'}
                      </span>
                      <span className="ml-3 font-mono text-sm opacity-90">
                        置信度 {aiData.confidence}%
                      </span>
                    </div>
                    <div className="font-mono text-xs opacity-80">
                      时间窗：{aiData.time_horizon}
                    </div>
                  </div>
                  {aiData.action_advice && (
                    <div className="mt-2 font-serif text-sm opacity-95">→ {aiData.action_advice}</div>
                  )}
                </div>

                {/* 关键价位 */}
                <div className="grid grid-cols-2 gap-3">
                  <div className="border border-rule p-3">
                    <div className="text-ash text-xs">目标价</div>
                    <div className="sig-up font-mono text-2xl font-bold mt-1">¥{aiData.target_price}</div>
                    <div className="sig-up text-xs font-mono mt-0.5">+{aiData.upside_pct}%</div>
                  </div>
                  <div className="border border-rule p-3">
                    <div className="text-ash text-xs">止损价</div>
                    <div className="sig-down font-mono text-2xl font-bold mt-1">¥{aiData.stop_loss}</div>
                    <div className="sig-down text-xs font-mono mt-0.5">{aiData.downside_pct}%</div>
                  </div>
                </div>

                {/* 置信度条 */}
                <div>
                  <div className="flex justify-between text-xs text-ash font-mono mb-1">
                    <span>置信度</span>
                    <span>{aiData.confidence}/100</span>
                  </div>
                  <div className="bg-paper border border-rule h-2">
                    <div
                      className={`h-full ${aiData.verdict === 'BUY' ? 'bg-sig-up' : aiData.verdict === 'SELL' ? 'bg-sig-down' : 'bg-sig-flat'}`}
                      style={{ width: `${aiData.confidence}%` }}
                    />
                  </div>
                </div>

                {/* 分析正文 */}
                <div>
                  <div className="text-tea text-xs font-mono mb-1">分析依据</div>
                  <p className="text-graphite leading-relaxed text-sm whitespace-pre-wrap">
                    {aiData.reasoning}
                  </p>
                </div>

                {/* 催化剂 + 风险 */}
                <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                  {aiData.catalysts && aiData.catalysts.length > 0 && (
                    <div className="border border-rule p-3">
                      <div className="sig-up text-xs font-mono mb-2">潜在催化剂</div>
                      <ul className="space-y-1">
                        {aiData.catalysts.map((c, i) => (
                          <li key={i} className="text-graphite text-sm flex gap-2">
                            <span className="sig-up flex-shrink-0">+</span>
                            <span>{c}</span>
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                  {aiData.risk_factors && aiData.risk_factors.length > 0 && (
                    <div className="border border-rule p-3">
                      <div className="sig-down text-xs font-mono mb-2">风险因素</div>
                      <ul className="space-y-1">
                        {aiData.risk_factors.map((r, i) => (
                          <li key={i} className="text-graphite text-sm flex gap-2">
                            <span className="sig-down flex-shrink-0">!</span>
                            <span>{r}</span>
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>

                <div className="text-ash text-xs font-mono text-right">
                  生成于 {aiData.generated_at} · 仅供参考，不构成投资建议
                </div>
              </div>
            )}

            {!aiData && !aiLoading && !aiError && (
              <div className="text-ash text-sm py-3">
                点击"调用 AI 研判"，DeepSeek 将综合技术面、新闻情绪、基本面给出目标价与止损建议。
              </div>
            )}
          </div>

          {/* 雷达图 + 投票 */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            {radarOption && (
              <div className="panel p-4">
                <h3 className="font-serif font-semibold text-graphite mb-2 text-sm">多维雷达</h3>
                <ReactECharts option={radarOption} style={{ height: '260px' }} />
              </div>
            )}
            <div className="panel p-4">
              <h3 className="font-serif font-semibold text-graphite mb-3 text-sm">策略投票</h3>
              <div className="grid grid-cols-3 gap-2 mb-4">
                <div className="text-center border border-rule p-3">
                  <div className="sig-up font-mono text-2xl font-bold">{data.votes.buy}</div>
                  <div className="text-ash text-xs mt-1">看多</div>
                </div>
                <div className="text-center border border-rule p-3">
                  <div className="sig-flat font-mono text-2xl font-bold">{data.votes.hold}</div>
                  <div className="text-ash text-xs mt-1">中性</div>
                </div>
                <div className="text-center border border-rule p-3">
                  <div className="sig-down font-mono text-2xl font-bold">{data.votes.sell}</div>
                  <div className="text-ash text-xs mt-1">看空</div>
                </div>
              </div>
              <div className="space-y-2">
                {data.radar?.map((r, i) => (
                  <div key={i} className="flex items-center gap-2">
                    <span className="text-ash text-xs w-12 font-sans">{r.name}</span>
                    <div className="flex-1 bg-paper border border-rule h-3">
                      <div
                        className={`h-full ${
                          r.value >= 65 ? 'bg-sig-up' : r.value >= 45 ? 'bg-sig-flat' : 'bg-sig-down'
                        }`}
                        style={{ width: `${r.value}%` }}
                      />
                    </div>
                    <span className="font-mono text-xs w-8 text-right text-ink">{r.value}</span>
                  </div>
                ))}
              </div>
            </div>
          </div>

          {/* 新闻情绪 */}
          {data.news_sentiment && data.news_sentiment.score !== null && (
            <div className="panel p-5">
              <h3 className="font-serif font-semibold text-ink mb-3">新闻情绪</h3>
              <div className="flex items-center gap-4 mb-3">
                <div className={`px-3 py-1 font-serif font-semibold ${
                  data.news_sentiment.label === '偏多' ? 'sig-up' :
                  data.news_sentiment.label === '偏空' ? 'sig-down' : 'sig-flat'
                }`}>
                  {data.news_sentiment.label}
                  <span className="ml-2 font-mono text-sm">{data.news_sentiment.score}分</span>
                </div>
                <div className="text-ash text-xs font-mono">
                  正{data.news_sentiment.stats?.positive || 0} · 负{data.news_sentiment.stats?.negative || 0} · 共{data.news_sentiment.stats?.total || 0}
                </div>
              </div>
              {data.news_sentiment.news && data.news_sentiment.news.length > 0 && (
                <ul className="space-y-2 max-h-48 overflow-auto">
                  {data.news_sentiment.news.map((n, i) => (
                    <li key={i} className="flex items-start gap-3 border-b border-rule/30 pb-2">
                      <span className={`font-mono text-xs flex-shrink-0 w-12 text-center ${
                        n.sentiment > 0.1 ? 'sig-up' :
                        n.sentiment < -0.1 ? 'sig-down' : 'sig-flat'
                      }`}>
                        {n.label}
                      </span>
                      <div className="flex-1 min-w-0">
                        <div className="text-ink text-sm">{n.title}</div>
                        <div className="text-ash text-xs font-mono">{n.source} · {n.time}</div>
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}

          {/* 基本面 */}
          {data.fundamental && data.fundamental.score !== null && (
            <div className="panel p-5">
              <h3 className="font-serif font-semibold text-ink mb-3">基本面</h3>
              <div className="flex items-center gap-4 mb-3">
                <div className={`font-serif font-semibold ${
                  data.fundamental.grade === 'A' ? 'sig-up' :
                  data.fundamental.grade === 'B' ? 'text-tea' :
                  data.fundamental.grade === 'C' ? 'sig-flat' : 'sig-down'
                }`}>
                  {data.fundamental.grade}级
                  <span className="ml-2 font-mono text-sm">{data.fundamental.score}分</span>
                </div>
                {data.fundamental.industry && (
                  <div className="text-ash text-xs">{data.fundamental.industry}</div>
                )}
              </div>
              <div className="grid grid-cols-3 md:grid-cols-6 gap-3 text-sm">
                {data.fundamental.roe !== null && (
                  <div className="border border-rule p-2">
                    <div className="text-ash text-xs">ROE</div>
                    <div className="font-mono text-ink">{data.fundamental.roe}%</div>
                  </div>
                )}
                {data.fundamental.revenue_growth !== null && (
                  <div className="border border-rule p-2">
                    <div className="text-ash text-xs">营收增速</div>
                    <div className={`font-mono ${data.fundamental.revenue_growth >= 0 ? 'sig-up' : 'sig-down'}`}>
                      {data.fundamental.revenue_growth}%
                    </div>
                  </div>
                )}
                {data.fundamental.profit_growth !== null && (
                  <div className="border border-rule p-2">
                    <div className="text-ash text-xs">利润增速</div>
                    <div className={`font-mono ${data.fundamental.profit_growth >= 0 ? 'sig-up' : 'sig-down'}`}>
                      {data.fundamental.profit_growth}%
                    </div>
                  </div>
                )}
                {data.fundamental.pe !== null && data.fundamental.pe > 0 && (
                  <div className="border border-rule p-2">
                    <div className="text-ash text-xs">PE(动)</div>
                    <div className="font-mono text-ink">{data.fundamental.pe}</div>
                  </div>
                )}
                {data.fundamental.pb !== null && data.fundamental.pb > 0 && (
                  <div className="border border-rule p-2">
                    <div className="text-ash text-xs">PB</div>
                    <div className="font-mono text-ink">{data.fundamental.pb}</div>
                  </div>
                )}
                {data.fundamental.debt_ratio !== null && (
                  <div className="border border-rule p-2">
                    <div className="text-ash text-xs">负债率</div>
                    <div className="font-mono text-ink">{data.fundamental.debt_ratio}%</div>
                  </div>
                )}
              </div>
              <div className="text-ash text-xs mt-3">{data.fundamental.detail}</div>
            </div>
          )}

          {/* 策略明细 */}
          <div className="panel p-5">
            <h3 className="font-serif font-semibold text-ink mb-3">策略明细</h3>
            <div className="divide-y divide-rule/40">
              {data.signals.map((s, i) => (
                <div key={i} className="flex items-start gap-3 py-3">
                  <div className={`font-mono text-xs flex-shrink-0 w-12 text-center font-semibold ${
                    s.action === '看多' ? 'sig-up' :
                    s.action === '看空' ? 'sig-down' : 'sig-flat'
                  }`}>
                    {s.action}
                  </div>
                  <div className="flex-1">
                    <div className="text-ink font-serif font-semibold">{s.name}</div>
                    <div className="text-graphite text-sm mt-0.5">{s.detail}</div>
                    {s.applicability && (
                      <div className="sig-flat text-xs mt-1">⚠ {s.applicability}</div>
                    )}
                  </div>
                </div>
              ))}
            </div>
          </div>

          {/* 关键价位 */}
          <div className="panel p-5">
            <h3 className="font-serif font-semibold text-ink mb-3">关键价位</h3>
            <div className="grid grid-cols-2 gap-4">
              <div className="border border-rule p-3">
                <div className="text-ash text-sm">支撑位（近60日最低）</div>
                <div className="sig-down font-mono text-2xl font-bold mt-1">¥{data.levels.support}</div>
                <div className="text-ash text-xs font-mono mt-1">距当前 {data.levels.dist_support_pct}%</div>
              </div>
              <div className="border border-rule p-3">
                <div className="text-ash text-sm">阻力位（近60日最高）</div>
                <div className="sig-up font-mono text-2xl font-bold mt-1">¥{data.levels.resistance}</div>
                <div className="text-ash text-xs font-mono mt-1">距当前 {data.levels.dist_resistance_pct}%</div>
              </div>
            </div>
            {data.ma.ma5 && data.ma.ma20 && (
              <div className="mt-3 text-sm text-graphite font-mono">
                MA5={data.ma.ma5} · MA20={data.ma.ma20}
                {data.ma.ma60 && ` · MA60=${data.ma.ma60}`}
              </div>
            )}
          </div>

          {/* 免责声明 */}
          <div className="text-center text-ash text-xs py-4 border-t border-rule font-mono">
            {data.disclaimer}
          </div>
        </div>
      )}

      {/* 初始状态 */}
      {!data && !loading && !error && (
        <div className="panel p-16 text-center">
          <p className="headline text-3xl text-graphite mb-3">输入代码，开始诊股</p>
          <p className="text-sm text-ash">
            综合技术信号(40%) + 新闻情绪(30%) + 基本面(30%) 三维度判断
          </p>
        </div>
      )}
    </section>
  );
}
