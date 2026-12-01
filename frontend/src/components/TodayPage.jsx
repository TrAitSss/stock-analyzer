import { useEffect, useState } from 'react';

/**
 * 今日 tab —— 开市前自动 AI 审股（全局共享，所有登录用户可见）。
 *
 * 后端端点：
 *   GET /api/market-research/today   今日 10 支 AI 深度审股
 * 数据来源：每个交易日 9:00 由后台任务自动生成（候选池→筛选→Top5→AI 研判）。
 */

const VERDICT_CLS = {
  '建议关注': 'bg-sig-up',
  '持有观望': 'bg-sig-flat',
  '注意风险': 'bg-sig-down',
};

/* 选手视角（2026-11-18）：股林大会四个机械选手，规则见后端 player_view.py */
const PLAYER_KEYS = [
  ['gatekeeper', '守门员'],
  ['factorv2', '因子修士'],
  ['factor', '因子信徒'],
  ['picker', '审股信徒'],
];

export default function TodayPage({ active, onPick, onGoPositions }) {
  const [data, setData] = useState(null);
  const [stats, setStats] = useState(null);
  const [review, setReview] = useState(null); // 昨日推荐回顾（Phase3）
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [expanded, setExpanded] = useState(null);
  const [watched, setWatched] = useState({}); // symbol -> true/false（本期已收藏）
  const [built, setBuilt] = useState({}); // symbol -> {volume,cost} 已建仓状态（Phase4）

  const load = async () => {
    if (document.hidden) return; // 隐藏 tab 不轮询（防后台常驻请求，2026-09-01 审查修复）
    setLoading(true);
    setError('');
    try {
      const res = await fetch('/api/market-research/today');
      if (!res.ok) {
        let msg = `加载失败 (${res.status})`;
        try {
          const e = await res.json();
          msg = (e && (e.detail || e.error)) || msg;
        } catch (_) { /* 非 JSON 忽略 */ }
        if (res.status === 401) msg = '登录已过期，请重新登录';
        setError(msg);
        return;
      }
      const d = await res.json();
      setData(d);
    } catch (e) {
      setError('加载失败: ' + e.message);
    } finally {
      setLoading(false);
    }
  };

  // 推荐战绩（Phase1：命中率 + 平均前向收益 + 沪深300 超额）
  const loadStats = async () => {
    try {
      const res = await fetch('/api/market-research/stats?days=30');
      if (!res.ok) return;
      const d = await res.json();
      setStats(d);
    } catch { /* 战绩面板失败不阻断主流程 */ }
  };

  // 昨日推荐回顾（Phase3：假设昨日买入，今日收益多少）
  const loadReview = async () => {
    try {
      const res = await fetch('/api/market-research/prev-review');
      if (!res.ok) return;
      const d = await res.json();
      setReview(d);
    } catch { /* 回顾面板失败不阻断主流程 */ }
  };

  // 已建仓的持仓（Phase4/5：卡片显示「已建仓 N股」持久状态，来自 manual_positions。
  // 不限 source：对话建的仓也显示「加仓」而非「记一笔」——2026-09-01 UX审查 f10）
  const loadBuilt = async () => {
    try {
      const res = await fetch('/api/ai/portfolio/positions');
      if (!res.ok) return;
      const d = await res.json();
      const map = {};
      (d.items || []).forEach((it) => {
        map[it.symbol] = { volume: it.volume, cost: it.cost, pnl_pct: it.pnl_pct };
      });
      setBuilt(map);
    } catch { /* 建仓状态拉取失败不阻断 */ }
  };

  useEffect(() => { load(); loadStats(); loadReview(); loadBuilt(); }, []);

  // tab 激活时刷新（切回本页时战绩/回顾/建仓状态保持最新 —— 2026-09-01 实用性审查修复）
  useEffect(() => {
    if (active) { load(); loadStats(); loadReview(); loadBuilt(); }
  }, [active]);

  // 加入自选（复用 watchlist API；防连点）
  const addWatch = async (symbol) => {
    if (watched[symbol]) return;
    try {
      const r = await fetch(`/api/watchlist?symbol=${encodeURIComponent(symbol)}`, { method: 'POST' });
      if (r.ok) setWatched((w) => ({ ...w, [symbol]: true }));
    } catch { /* 静默：收藏失败不阻断 */ }
  };

  // 记一笔：一键登记建仓（Phase2，source=recommend 供持仓页标注推荐后表现）
  const [quickMsg, setQuickMsg] = useState(null);
  const [quickBusy, setQuickBusy] = useState(null); // symbol -> 防连点（2026-09-01 UX审查 f10）
  const quickAdd = async (it) => {
    if (quickBusy) return; // 防连点
    const volStr = window.prompt(`登记建仓 ${it.symbol} ${it.name || ''}\n买入股数：`, '100');
    if (volStr == null) return; // 取消
    const volume = parseInt(volStr, 10);
    if (!Number.isInteger(volume) || volume <= 0) {
      setQuickMsg({ symbol: it.symbol, text: '股数需为正整数', ok: false });
      return;
    }
    // 成本默认取卡片昨收（推荐日收盘价），可留空
    const costStr = window.prompt(`成本价（默认 ${it.close ?? '—'}）：`, it.close != null ? String(it.close) : '');
    if (costStr == null) return;
    const cost = costStr.trim() === '' ? null : parseFloat(costStr);
    setQuickBusy(it.symbol);
    try {
      const r = await fetch('/api/ai/portfolio/quick-add', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ symbol: it.symbol, volume, cost: (cost != null && isFinite(cost) && cost > 0) ? cost : null }),
      });
      const d = await r.json();
      if (r.ok) {
        // 联动：用后端返回的持仓总量同步「已建仓」状态（Phase5：原用本次增量，加仓时徽章数字错误）
        setBuilt((b) => ({ ...b, [it.symbol]: { volume: d.total_volume ?? volume, cost: cost ?? it.close, pnl_pct: null } }));
        setQuickMsg({ symbol: it.symbol, text: (d && d.reply) || '✓ 已登记', ok: true });
      } else {
        setQuickMsg({ symbol: it.symbol, text: (d && (d.error || d.detail)) || `请求失败 (${r.status})`, ok: false });
      }
    } catch (e) {
      setQuickMsg({ symbol: it.symbol, text: '登记失败: ' + e.message, ok: false });
    }
    setQuickBusy(null);
  };

  // running 每 30s 轮询；none（未开盘/未生成）降频 2 分钟轮询，隐藏 tab 跳过
  // ——原实现 none 也 30s 无限轮询且隐藏 tab 照发（2026-09-01 审查修复）
  useEffect(() => {
    if (!data) return;
    if (data.status === 'running') {
      const t = setInterval(load, 30000);
      return () => clearInterval(t);
    }
    if (data.status === 'none') {
      const t = setInterval(load, 120000);
      return () => clearInterval(t);
    }
  }, [data?.status]);

  const items = data?.items || [];
  const status = data?.status || 'none';

  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between flex-wrap gap-3">
        <div>
          <h2 className="headline text-2xl text-ink">今日开市前审股</h2>
          <p className="text-sm text-graphite mt-1">
            每个交易日 9:00 自动从四大来源（涨幅榜/龙虎榜/北向/因子扫描）选出 10 支，AI 深度研判。
            {data?.finished_at && <span className="font-mono text-xs text-ash"> · 生成于 {data.finished_at}</span>}
          </p>
          {data?.player_view?.gate && (
            <p className="text-xs text-ash mt-1 font-mono">
              选手视角 · 守门员{' '}
              {data.player_view.gate.closed
                ? `熔断中 t=${data.player_view.gate.t_nw4}，不开新仓`
                : (data.player_view.gate.t_nw4 == null
                  ? '自检数据不足，按放行处理'
                  : `未熔断 t=${data.player_view.gate.t_nw4}`)}
              {' '}· 因子看全市场综合分 Top10
            </p>
          )}
        </div>
        <button className="btn-ghost text-sm" onClick={load} disabled={loading}>
          {loading ? '加载中…' : '刷新'}
        </button>
      </div>

      {error && (
        <div className="text-sm text-sig-up border border-rule px-3 py-2">{error}</div>
      )}

      {/* 推荐战绩面板（Phase1）：让"推的股票后来表现如何"可感知 */}
      {stats && stats.total > 0 && (
        <div className="panel p-4">
          <div className="flex items-center justify-between flex-wrap gap-2 mb-3">
            <h3 className="font-serif font-semibold text-ink">近 {stats.days} 天推荐战绩</h3>
            <span className="text-xs text-ash font-mono">
              5 日窗口 · BUY 已判定 {stats.by_verdict?.BUY?.judged ?? 0}/{stats.by_verdict?.BUY?.count ?? 0}
            </span>
          </div>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
            <div>
              <div className="text-xs text-ash font-mono mb-1">方向命中率</div>
              <div className={`font-serif text-2xl font-semibold ${(stats.hit_rate ?? 0) >= 50 ? 'sig-up' : 'sig-down'}`}>
                {stats.hit_rate != null ? stats.hit_rate + '%' : '--'}
              </div>
            </div>
          </div>
          {/* 按 verdict 分开（2026-09-20）：原先把 BUY/HOLD/SELL 的原样收益混算成一个「超额」
              数字，但 SELL 要跌了才算对、HOLD 本无方向 → 混合值会误导。线上实测 BUY 为
              +1.71%，混入 HOLD(-4.06%)/SELL(-10.17%) 后变成 -0.95%，看起来像系统跑输基准。 */}
          {stats.by_verdict && (
            <div className="mt-3 pt-3 border-t border-rule">
              <div className="flex items-center gap-4 text-xs text-ash font-mono mb-1.5">
                <span className="w-12">方向</span>
                <span className="w-12 text-right">支数</span>
                <span className="w-20 text-right">5 日收益</span>
                <span className="w-24 text-right">5 日超额</span>
                <span className="ml-auto">命中</span>
              </div>
              {[
                ['BUY', '买入'],
                ['HOLD', '观望'],
                ['SELL', '回避'],
              ].map(([k, label]) => {
                const v = stats.by_verdict[k]
                if (!v || !v.count) return null
                const pct = (x) => (x == null ? '--' : `${x > 0 ? '+' : ''}${x}%`)
                const cls = (x) => (x == null ? 'text-ash' : x >= 0 ? 'sig-up' : 'sig-down')
                return (
                  <div key={k} className="flex items-center gap-4 text-sm">
                    <span className="w-12 font-mono text-ink">{label}</span>
                    <span className="w-12 text-right font-mono text-graphite">{v.count}</span>
                    <span className={`w-20 text-right font-mono ${cls(v.avg_fwd_5d)}`}>{pct(v.avg_fwd_5d)}</span>
                    <span className={`w-24 text-right font-mono ${cls(v.avg_vs_benchmark)}`}>{pct(v.avg_vs_benchmark)}</span>
                    <span className="ml-auto text-xs font-mono text-graphite">
                      {v.judged > 0 ? `${v.hits}/${v.judged}${v.hit_rate != null ? ` (${v.hit_rate}%)` : ''}` : '--'}
                    </span>
                  </div>
                )
              })}
            </div>
          )}
          {stats.last7 && stats.last7.length > 0 && (
            <div className="mt-3 pt-3 border-t border-rule flex items-center gap-4 flex-wrap">
              <span className="text-xs text-ash font-mono">近 7 日 BUY：</span>
              {stats.last7.map((d) => (
                <span key={d.date} className="text-xs font-mono text-graphite">
                  {d.date.slice(5)}·{d.judged > 0 ? `${d.hits}/${d.judged}` : '--'}
                  <span className="text-ash">({d.avg_5d != null ? (d.avg_5d > 0 ? '+' : '') + d.avg_5d + '%' : '积累中'})</span>
                </span>
              ))}
            </div>
          )}
        </div>
      )}

      {/* 昨日推荐回顾（Phase3）：假设昨日买入，今日收益多少 */}
      {review && review.date && (
        <div className="panel p-4">
          <div className="flex items-center justify-between flex-wrap gap-2 mb-3">
            <h3 className="font-serif font-semibold text-ink">
              昨日推荐回顾 <span className="text-sm text-ash font-mono">（{review.date} 推荐 → 今日）</span>
            </h3>
            <span className="text-xs text-ash font-mono">假设按推荐日收盘价买入，今日收盘卖出</span>
          </div>

          {review.summary ? (
            <>
              <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-3">
                <div>
                  <div className="text-xs text-ash font-mono mb-1">平均收益</div>
                  <div className={`font-serif text-2xl font-semibold ${review.summary.avg_ret_1d >= 0 ? 'sig-up' : 'sig-down'}`}>
                    {review.summary.avg_ret_1d >= 0 ? '+' : ''}{review.summary.avg_ret_1d}%
                  </div>
                </div>
                <div>
                  <div className="text-xs text-ash font-mono mb-1">涨 / 跌</div>
                  <div className="font-serif text-2xl font-semibold text-ink">
                    <span className="sig-up">{review.summary.up}</span>
                    <span className="text-ash text-lg"> / </span>
                    <span className="sig-down">{review.summary.down}</span>
                  </div>
                </div>
                <div>
                  <div className="text-xs text-ash font-mono mb-1">方向命中（1日）</div>
                  <div className={`font-serif text-2xl font-semibold ${review.summary.hit_1d_judged > 0 && review.summary.hit_1d / review.summary.hit_1d_judged >= 0.5 ? 'sig-up' : 'sig-down'}`}>
                    {review.summary.hit_1d_judged > 0
                      ? `${review.summary.hit_1d}/${review.summary.hit_1d_judged}`
                      : '--'}
                  </div>
                </div>
                <div>
                  <div className="text-xs text-ash font-mono mb-1">较沪深300（1日）</div>
                  <div className={`font-serif text-2xl font-semibold ${(review.summary.avg_vs_bench ?? 0) >= 0 ? 'sig-up' : 'sig-down'}`}>
                    {review.summary.avg_vs_bench != null
                      ? (review.summary.avg_vs_bench > 0 ? '+' : '') + review.summary.avg_vs_bench + '%'
                      : '--'}
                  </div>
                </div>
              </div>

              <div className="border-t border-rule divide-y divide-rule/40">
                {review.items.map((it) => (
                  <div key={it.symbol} className="flex items-center justify-between gap-3 py-2 text-sm">
                    <div className="flex items-center gap-2 min-w-0">
                      <span className="font-serif font-semibold text-ink truncate">{it.name || it.symbol}</span>
                      <span className="font-mono text-xs text-ash flex-shrink-0">{it.symbol}</span>
                      <span className={`text-[11px] px-1.5 flex-shrink-0 ${it.verdict === 'BUY' ? 'bg-sig-up' : it.verdict === 'SELL' ? 'bg-sig-down' : 'bg-sig-flat'}`}>
                        {it.verdict_cn}
                      </span>
                    </div>
                    <div className="flex items-center gap-3 flex-shrink-0">
                      {it.fwd_1d != null ? (
                        <>
                          <span className={`font-mono ${it.fwd_1d >= 0 ? 'sig-up' : 'sig-down'}`}>
                            {it.fwd_1d >= 0 ? '+' : ''}{it.fwd_1d}%
                          </span>
                          {it.hit_1d != null && (
                            <span className={`font-mono text-[11px] px-1.5 ${it.hit_1d ? 'bg-sig-up' : 'bg-sig-down'}`}>
                              {it.hit_1d ? '✓' : '✗'}
                            </span>
                          )}
                        </>
                      ) : (
                        <span className="text-xs text-ash font-mono">待收盘</span>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            </>
          ) : (
            <div className="text-sm text-ash">
              {review.judged === 0
                ? '今日收益将在收盘后（约 17:00）自动更新，届时回到本页查看。'
                : '昨日暂无推荐记录，明日开始显示昨日收益。'}
            </div>
          )}
        </div>
      )}

      {status === 'none' && !loading && (
        <div className="panel p-12 text-center">
          <p className="headline text-xl text-graphite mb-2">今日审股尚未生成</p>
          <p className="text-sm text-ash">
            每个交易日 9:00（开市前半小时）自动生成，届时回到本页即可查看。
          </p>
        </div>
      )}

      {status === 'running' && (
        <div className="panel p-12 text-center">
          <p className="text-graphite font-serif mb-1">AI 正在深度审股中…</p>
          <p className="text-ash text-xs font-mono">候选池 → 技术筛选 → 多维评分 → AI 研判（约 2-3 分钟）</p>
        </div>
      )}

      {status === 'partial' && data?.errors && (
        <div className="text-xs text-sig-flat border border-rule px-3 py-2">
          部分数据源异常：{data.errors}
        </div>
      )}

      {(status === 'done' || status === 'partial') && items.length > 0 && (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {items.map((it) => {
            const vc = VERDICT_CLS[it.verdict_cn] || 'bg-sig-flat';
            const isOpen = expanded === it.symbol;
            const pct = it.pct_change;
            return (
              <div key={it.symbol} className="panel p-4">
                {/* 头部：名称 + 结论 */}
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <div className="flex items-baseline gap-2">
                      <span className="font-serif font-semibold text-ink text-lg">{it.name || it.symbol}</span>
                      <span className="font-mono text-xs text-ash">{it.symbol}</span>
                    </div>
                    <div className="font-mono text-sm text-graphite mt-1">
                      {it.close != null && `昨收 ¥${it.close}`}
                      {pct != null && (
                        <span className={`ml-2 ${pct >= 0 ? 'sig-up' : 'sig-down'}`}>
                          {pct >= 0 ? '↑' : '↓'} {Math.abs(pct).toFixed(2)}%
                        </span>
                      )}
                    </div>
                  </div>
                  <span className={`px-2 py-0.5 text-xs font-serif font-semibold flex-shrink-0 ${vc}`}>
                    {it.verdict_cn}
                  </span>
                </div>

                {/* 置信 + 技术评分 + 目标/止损（附距现价空间，一眼看懂盈亏比） */}
                <div className="mt-3 flex items-center gap-4 flex-wrap">
                  <span className="font-mono text-xs text-ash">置信 {it.confidence != null ? it.confidence + '%' : '--'}</span>
                  {it.screen_score != null && (
                    <span className="font-mono text-xs text-ash">技术评分 {it.screen_score}</span>
                  )}
                  {it.target_price != null && it.close > 0 && (
                    <span className="font-mono text-xs sig-up">
                      目标 ¥{it.target_price}
                      <span className="text-ash"> ({(it.target_price / it.close - 1) * 100 > 0 ? '+' : ''}{(it.target_price / it.close - 1) * 100}%)</span>
                    </span>
                  )}
                  {it.stop_loss != null && it.close > 0 && (
                    <span className="font-mono text-xs sig-down">
                      止损 ¥{it.stop_loss}
                      <span className="text-ash"> ({(it.stop_loss / it.close - 1) * 100}%)</span>
                    </span>
                  )}
                  {/* 买入指引（2026-09-21）：原先只在后端内存里算完就被丢弃，网页上看不到
                      「什么价位买、买多少」。「本股上限」与下面购买方案的「合计」是两个维度 */}
                  {it.verdict === 'BUY' && it.price_low != null && it.price_high != null && (
                    <span className="font-mono text-xs text-ink">
                      买入 ¥{it.price_low}~¥{it.price_high}
                      {it.position_pct != null && (
                        <span className="text-ash"> · 本股上限 {it.position_pct}%</span>
                      )}
                    </span>
                  )}
                </div>

                {it.action_advice && (
                  <div className="mt-2 font-serif text-sm text-ink">→ {it.action_advice}</div>
                )}

                {/* 购买方案（Phase3：规则模板，怎么买/买多少/哪里止损） */}
                {it.buy_plan && (
                  <div className="mt-2 text-xs leading-relaxed text-graphite border-l-2 border-tea/50 pl-2">
                    <span className="font-mono text-tea mr-1">购买方案</span>{it.buy_plan}
                  </div>
                )}

                {/* 选手视角（2026-11-18）：按机械选手规则判断会不会买，悬停看原因 */}
                {it.players && (
                  <div className="mt-2 flex items-center gap-1.5 flex-wrap text-xs font-mono">
                    <span className="text-ash mr-1">选手</span>
                    {PLAYER_KEYS.map(([k, label]) => {
                      const d = it.players[k] || {};
                      return (
                        <span key={k} title={d.why || ''}
                          className={`px-1.5 py-0.5 border border-rule ${d.buy ? 'text-tea' : 'text-ash'}`}>
                          {label}{d.buy ? ' ✓' : ' ✗'}
                        </span>
                      );
                    })}
                  </div>
                )}

                {/* 推荐后表现徽章（Phase1：让"推完涨没涨"可见） */}
                {(it.fwd_1d != null || it.fwd_5d != null) && (
                  <div className="mt-2 flex items-center gap-3 flex-wrap">
                    <span className="text-xs text-ash font-mono">推荐后</span>
                    {it.fwd_1d != null && (
                      <span className={`font-mono text-xs px-1.5 py-0.5 border border-rule ${it.fwd_1d >= 0 ? 'sig-up' : 'sig-down'}`}>
                        1日 {it.fwd_1d >= 0 ? '+' : ''}{it.fwd_1d}%
                      </span>
                    )}
                    {it.fwd_5d != null && (
                      <span className={`font-mono text-xs px-1.5 py-0.5 border border-rule ${it.fwd_5d >= 0 ? 'sig-up' : 'sig-down'}`}>
                        5日 {it.fwd_5d >= 0 ? '+' : ''}{it.fwd_5d}%
                      </span>
                    )}
                    {it.hit != null && (
                      <span className={`font-mono text-xs px-1.5 py-0.5 ${it.hit ? 'bg-sig-up' : 'bg-sig-down'}`}>
                        {it.hit ? '✓ 方向命中' : '✗ 方向未中'}
                      </span>
                    )}
                  </div>
                )}

                <div className="mt-2 flex items-center gap-3 flex-wrap">
                  <button
                    className={`text-xs px-2 py-0.5 border ${watched[it.symbol] ? 'text-ash border-rule' : 'text-tea border-tea/40 hover:bg-tea/5'}`}
                    disabled={watched[it.symbol]}
                    onClick={() => addWatch(it.symbol)}
                  >
                    {watched[it.symbol] ? '已加入自选 ✓' : '+ 加入自选'}
                  </button>
                  {onPick && (
                    <button
                      className="text-xs px-2 py-0.5 border border-rule hover:bg-tea/5 text-graphite"
                      onClick={() => onPick(it.symbol)}
                    >
                      诊股
                    </button>
                  )}
                  <button
                    className="text-xs px-2 py-0.5 border border-rule hover:bg-tea/5 text-graphite"
                    onClick={() => quickAdd(it)}
                  >
                    {built[it.symbol] ? '加仓' : '记一笔（建仓）'}
                  </button>
                  {built[it.symbol] && (
                    <span className="text-[11px] px-1.5 py-px border border-tea/40 text-tea font-mono">
                      已建仓 {built[it.symbol].volume}股
                      {built[it.symbol].pnl_pct != null && (
                        <span className={built[it.symbol].pnl_pct >= 0 ? ' sig-up' : ' sig-down'}>
                          {' '}现盈亏 {built[it.symbol].pnl_pct >= 0 ? '+' : ''}{built[it.symbol].pnl_pct}%
                        </span>
                      )}
                    </span>
                  )}
                  {quickMsg && quickMsg.symbol === it.symbol && (
                    <span className={`text-xs font-mono ${quickMsg.ok ? 'text-tea' : 'sig-up'}`}>
                      {quickMsg.text}
                    </span>
                  )}
                  {quickMsg && quickMsg.ok && quickMsg.symbol === it.symbol && onGoPositions && (
                    <button
                      className="text-xs px-2 py-0.5 bg-tea text-paper font-mono"
                      onClick={onGoPositions}
                    >
                      去持仓页查看 →
                    </button>
                  )}
                </div>

                {!it.ai_ok && (
                  <div className="mt-2 text-xs text-ash">AI 研判暂不可用，仅技术面评分</div>
                )}

                <button
                  className="mt-3 text-xs text-tea"
                  onClick={() => setExpanded(isOpen ? null : it.symbol)}
                >
                  {isOpen ? '收起 ▲' : '展开分析 ▼'}
                </button>

                {isOpen && (
                  <div className="mt-3 pt-3 border-t border-rule space-y-3 ink-rise">
                    {it.reasoning && (
                      <p className="text-graphite text-sm leading-relaxed whitespace-pre-wrap">{it.reasoning}</p>
                    )}
                    {it.catalysts?.length > 0 && (
                      <div>
                        <div className="sig-up text-xs font-mono mb-1">潜在催化剂</div>
                        <ul className="space-y-1">
                          {it.catalysts.map((c, i) => (
                            <li key={i} className="text-graphite text-sm flex gap-2">
                              <span className="sig-up flex-shrink-0">+</span>
                              <span>{c}</span>
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}
                    {it.risk_factors?.length > 0 && (
                      <div>
                        <div className="sig-down text-xs font-mono mb-1">风险因素</div>
                        <ul className="space-y-1">
                          {it.risk_factors.map((r, i) => (
                            <li key={i} className="text-graphite text-sm flex gap-2">
                              <span className="sig-down flex-shrink-0">!</span>
                              <span>{r}</span>
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      <div className="text-center text-ash text-xs py-2 border-t border-rule font-mono">
        数据截至昨日收盘 · 仅供参考，不构成投资建议
      </div>
    </div>
  );
}
