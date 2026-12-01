import { useState, useEffect, useCallback } from 'react';
import { useAuth } from '../auth';

/**
 * 公告 tab —— 系统更新优化与重大事项（全局共享，全员可见）
 *
 * 后端端点：
 *   GET    /api/announcements         公告列表（登录）
 *   POST   /api/announcements         发布（管理员）
 *   DELETE /api/announcements/{id}    撤回（管理员）
 *
 * 家人只读；管理员多一个发布表单 + 每条撤回按钮。
 * 数据加载成功后回调 onSeen(最新公告时间)，App 用它清掉 tab 上的未读红点。
 */
const TAG_META = {
  update: { label: '更新', cls: 'text-tea border-tea' },
  event: { label: '大事', cls: 'text-[#b8341f] border-[#b8341f]' },
};

export default function AnnouncePage({ onSeen }) {
  const { user } = useAuth();
  const [items, setItems] = useState(null);
  const [msg, setMsg] = useState('');

  // 发布表单（仅管理员可见）
  const [title, setTitle] = useState('');
  const [body, setBody] = useState('');
  const [tag, setTag] = useState('update');
  const [publishing, setPublishing] = useState(false);

  const load = useCallback(async () => {
    try {
      const r = await fetch('/api/announcements?limit=50');
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const d = await r.json();
      setItems(d.items || []);
      // 通知 App：已看到最新一条（用于清未读红点）
      if (onSeen && (d.items || []).length > 0) onSeen(d.items[0].created_at);
    } catch (e) {
      setMsg('加载公告失败: ' + e.message);
    }
  }, [onSeen]);

  useEffect(() => { load(); }, [load]);

  const publish = async () => {
    if (!title.trim() || !body.trim()) { setMsg('标题和正文都要填'); return; }
    setPublishing(true);
    setMsg('');
    try {
      const r = await fetch('/api/announcements', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: title.trim(), body: body.trim(), tag }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || `HTTP ${r.status}`);
      setTitle(''); setBody(''); setTag('update');
      setMsg('已发布');
      await load();
    } catch (e) {
      setMsg('发布失败: ' + e.message);
    }
    setPublishing(false);
  };

  const retract = async (id, t) => {
    if (!window.confirm(`确定撤回「${t}」？`)) return;
    try {
      const r = await fetch(`/api/announcements/${id}`, { method: 'DELETE' });
      if (!r.ok) {
        const d = await r.json().catch(() => ({}));
        throw new Error(d.detail || `HTTP ${r.status}`);
      }
      await load();
    } catch (e) {
      setMsg('撤回失败: ' + e.message);
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex items-baseline justify-between border-b border-rule pb-3">
        <h2 className="headline text-2xl text-ink">公告栏</h2>
        <span className="text-xs text-ash font-mono">系统更新与重大事项</span>
      </div>

      {user?.is_admin && (
        <div className="panel p-5 space-y-3">
          <div className="text-sm font-serif font-semibold text-ink">发布新公告</div>
          <input
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="标题（100 字以内）"
            maxLength={100}
            className="w-full border border-rule bg-transparent px-3 py-2 text-sm text-ink placeholder:text-ash focus:outline-none focus:border-ink"
          />
          <div className="flex items-center gap-4 text-xs">
            <span className="text-graphite">分类：</span>
            {Object.entries(TAG_META).map(([k, m]) => (
              <label key={k} className="flex items-center gap-1.5 cursor-pointer text-graphite">
                <input type="radio" name="ann-tag" checked={tag === k} onChange={() => setTag(k)} />
                <span className={m.cls}>{m.label}</span>
              </label>
            ))}
          </div>
          <textarea
            value={body}
            onChange={(e) => setBody(e.target.value)}
            placeholder="正文：讲给家人听，少用术语，说清楚改了什么、对他们有什么用（4000 字以内）"
            maxLength={4000}
            rows={4}
            className="w-full border border-rule bg-transparent px-3 py-2 text-sm text-ink placeholder:text-ash focus:outline-none focus:border-ink resize-y"
          />
          <div className="flex items-center gap-3">
            <button onClick={publish} disabled={publishing} className="btn-primary text-sm">
              {publishing ? '发布中…' : '发布'}
            </button>
            {msg && <span className="text-xs text-graphite">{msg}</span>}
          </div>
        </div>
      )}

      {!user?.is_admin && msg && <div className="text-xs text-graphite">{msg}</div>}

      {items === null ? (
        <div className="text-ash font-mono text-sm py-8 text-center">加载中…</div>
      ) : items.length === 0 ? (
        <div className="text-ash font-mono text-sm py-8 text-center">暂无公告</div>
      ) : (
        <div className="space-y-4">
          {items.map((a) => {
            const m = TAG_META[a.tag] || TAG_META.update;
            return (
              <article key={a.id} className="panel p-5">
                <div className="flex items-start justify-between gap-3 flex-wrap">
                  <div className="flex items-center gap-2.5 flex-wrap">
                    <span className={`text-xs border px-1.5 py-0.5 font-mono ${m.cls}`}>{m.label}</span>
                    <h3 className="font-serif text-lg font-semibold text-ink">{a.title}</h3>
                  </div>
                  <span className="text-xs text-ash font-mono whitespace-nowrap">{a.created_at}</span>
                </div>
                <p className="mt-3 text-sm leading-relaxed text-graphite whitespace-pre-wrap">{a.body}</p>
                <div className="mt-3 pt-2 border-t border-rule flex items-center justify-between">
                  <span className="text-xs text-ash font-mono">—— {a.author}</span>
                  {user?.is_admin && (
                    <button onClick={() => retract(a.id, a.title)} className="btn-ghost text-xs">撤回</button>
                  )}
                </div>
              </article>
            );
          })}
        </div>
      )}
    </div>
  );
}
