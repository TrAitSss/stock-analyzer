import { useEffect, useState, useRef } from 'react';

/**
 * 历史 tab —— 历史诊股记录（AI 综合研判历史），按日期分组。
 *
 * 后端端点：
 *   GET    /api/ai/history            研判历史列表（含摘要字段，按 created_at 降序）
 *   GET    /api/ai/history/{id}       单条完整结果（备用，列表已含全部字段）
 *   DELETE /api/ai/history/{id}       删除单条（仅限本人）
 *
 * 数据来源：ai_research_history 表，每次「调用 AI 研判」成功即落库。
 */

const VERDICT = {
  BUY: { cls: 'bg-sig-up', text: '看多' },
  SELL: { cls: 'bg-sig-down', text: '看空' },
  HOLD: { cls: 'bg-sig-flat', text: '观望' },
};

function localDateStr(d) {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

function fmtDay(dateStr) {
  const day = (dateStr || '').slice(0, 10);
  if (!day) return '';
  const today = localDateStr(new Date());
  const yesterday = localDateStr(new Date(Date.now() - 86400000));
  if (day === today) return '今天';
  if (day === yesterday) return '昨天';
  const [y, m, d] = day.split('-');
  return `${y}年${Number(m)}月${Number(d)}日`;
}

function fmtTime(dateStr) {
  return (dateStr || '').slice(11, 16) || '';
}

export default function HistoryPage({ onPick }) {
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [expanded, setExpanded] = useState(null); // 当前展开的记录 id
  const [deleting, setDeleting] = useState(null); // 正在删除的记录 id
  const deletingRef = useRef(false); // 同步锁，防双击重复发 DELETE

  const load = async () => {
    setLoading(true);
    setError('');
    try {
      const res = await fetch('/api/ai/history?limit=200');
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
      setItems(d.items || []);
    } catch (e) {
      setError('加载失败: ' + e.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => { load(); }, []);

  const remove = async (id) => {
    if (deletingRef.current) return;
    deletingRef.current = true;
    if (!window.confirm('确定删除这条诊股记录？')) {
      deletingRef.current = false;
      return;
    }
    setDeleting(id);
    try {
      const res = await fetch(`/api/ai/history/${id}`, { method: 'DELETE' });
      if (res.ok) {
        setItems((prev) => prev.filter((it) => it.id !== id));
        setExpanded((prev) => (prev === id ? null : prev));
      } else {
        let msg = '删除失败';
        try {
          const e = await res.json();
          msg = (e && e.detail) || msg;
        } catch (_) { /* ignore */ }
        setError(msg);
      }
    } catch (e) {
      setError('删除失败: ' + e.message);
    } finally {
      deletingRef.current = false;
      setDeleting(null);
    }
  };

  // 按日期分组（后端已按 created_at 降序返回，分组顺序即日期降序）
  const groups = [];
  const groupMap = new Map();
  for (const it of items) {
    const day = (it.created_at || '').slice(0, 10);
    if (!groupMap.has(day)) {
      const g = { day, items: [] };
      groupMap.set(day, g);
      groups.push(g);
    }
    groupMap.get(day).items.push(it);
  }

  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between flex-wrap gap-3">
        <div>
          <h2 className="headline text-2xl text-ink">历史诊股记录</h2>
          <p className="text-sm text-graphite mt-1 max-w-xl">
            每次「AI 综合研判」成功都会自动存档到这里，按日期归类，可随时回看当时的
            结论、目标价与止损建议。
          </p>
        </div>
        <button className="btn-ghost text-sm" onClick={load} disabled={loading}>
          {loading ? '加载中…' : '刷新'}
        </button>
      </div>

      {error && (
        <div className="text-sm text-sig-up border border-rule px-3 py-2">{error}</div>
      )}

      {loading && items.length === 0 && (
        <div className="text-sm text-ash font-mono">加载中…</div>
      )}

      {!loading && !error && items.length === 0 && (
        <div className="panel p-16 text-center">
          <p className="headline text-2xl text-graphite mb-2">还没有诊股记录</p>
          <p className="text-sm text-ash">
            去「诊股」页点击「调用 AI 研判」，成功后就会存档到这里。
          </p>
        </div>
      )}

      {groups.map((g) => (
        <div key={g.day}>
          <div className="flex items-baseline gap-3 mb-2">
            <span className="font-serif font-semibold text-ink">{fmtDay(g.day)}</span>
            <span className="font-mono text-xs text-ash">{g.day} · {g.items.length} 条</span>
          </div>
          <div className="space-y-2">
            {g.items.map((it) => {
              const vc = VERDICT[it.verdict] || VERDICT.HOLD;
              const isOpen = expanded === it.id;
              return (
                <div key={it.id} className="panel p-4">
                  {/* 摘要行：点击展开/收起 */}
                  <button
                    className="w-full text-left flex items-start gap-3"
                    onClick={() => setExpanded(isOpen ? null : it.id)}
                  >
                    <span className={`flex-shrink-0 px-2 py-0.5 text-xs font-serif font-semibold ${vc.cls}`}>
                      {vc.text}
                    </span>
                    {onPick ? (
                      <span
                        className="font-mono text-ink flex-shrink-0 underline decoration-dotted underline-offset-4 hover:text-tea cursor-pointer"
                        onClick={(e) => { e.stopPropagation(); onPick(it.symbol); }}
                        title="去诊股"
                      >
                        {it.symbol}
                      </span>
                    ) : (
                      <span className="font-mono text-ink flex-shrink-0">{it.symbol}</span>
                    )}
                    <span className="font-mono text-xs text-ash flex-shrink-0">
                      置信 {it.confidence != null ? `${it.confidence}%` : '--'} · {fmtTime(it.created_at)}
                    </span>
                    <span className="flex-1 text-sm text-graphite truncate">
                      {it.reasoning_summary || it.action_advice || '（无摘要）'}
                    </span>
                    <span className="text-ash text-xs flex-shrink-0">{isOpen ? '▲' : '▼'}</span>
                  </button>

                  {/* 展开详情 */}
                  {isOpen && (
                    <div className="mt-4 pt-4 border-t border-rule space-y-4 ink-rise">
                      {it.action_advice && (
                        <div className="font-serif text-sm text-ink">
                          → {it.action_advice}
                        </div>
                      )}

                      {(it.target_price !== null && it.target_price !== undefined) && (
                        <div className="grid grid-cols-2 gap-3">
                          <div className="border border-rule p-3">
                            <div className="text-ash text-xs">目标价</div>
                            <div className="sig-up font-mono text-xl font-bold mt-1">¥{it.target_price}</div>
                            {it.upside_pct !== null && it.upside_pct !== undefined && (
                              <div className={`${it.upside_pct >= 0 ? 'sig-up' : 'sig-down'} text-xs font-mono mt-0.5`}>
                                {it.upside_pct >= 0 ? '+' : ''}{it.upside_pct}%
                              </div>
                            )}
                          </div>
                          <div className="border border-rule p-3">
                            <div className="text-ash text-xs">止损价</div>
                            <div className="sig-down font-mono text-xl font-bold mt-1">¥{it.stop_loss}</div>
                            {it.downside_pct !== null && it.downside_pct !== undefined && (
                              <div className={`${it.downside_pct <= 0 ? 'sig-down' : 'sig-up'} text-xs font-mono mt-0.5`}>
                                {it.downside_pct <= 0 ? '' : '+'}{it.downside_pct}%
                              </div>
                            )}
                          </div>
                        </div>
                      )}

                      {it.reasoning && (
                        <div>
                          <div className="text-tea text-xs font-mono mb-1">分析依据</div>
                          <p className="text-graphite leading-relaxed text-sm whitespace-pre-wrap">
                            {it.reasoning}
                          </p>
                        </div>
                      )}

                      {(it.catalysts?.length > 0 || it.risk_factors?.length > 0) && (
                        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                          {it.catalysts?.length > 0 && (
                            <div className="border border-rule p-3">
                              <div className="sig-up text-xs font-mono mb-2">潜在催化剂</div>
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
                            <div className="border border-rule p-3">
                              <div className="sig-down text-xs font-mono mb-2">风险因素</div>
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

                      <div className="flex items-center justify-between text-xs text-ash font-mono">
                        <span>
                          {it.time_horizon ? `时间窗 ${it.time_horizon} · ` : ''}生成于 {it.generated_at || it.created_at}
                        </span>
                        <button
                          className="btn-ghost text-xs text-sig-down"
                          onClick={() => remove(it.id)}
                          disabled={deleting === it.id}
                        >
                          {deleting === it.id ? '删除中…' : '删除'}
                        </button>
                      </div>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      ))}
    </div>
  );
}
