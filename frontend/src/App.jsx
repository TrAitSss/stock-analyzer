import { useState, useEffect, useCallback, useRef } from 'react';
import { useAuth } from './auth';
import RecommendPage from './components/RecommendPage';
import RiskDashboard from './components/RiskDashboard';
import WatchlistPage from './components/WatchlistPage';
import PositionsPage from './components/PositionsPage';
import InfoEdgePage from './components/InfoEdgePage';
import SettingsPage from './components/SettingsPage';
import LearningPage from './components/LearningPage';
import HistoryPage from './components/HistoryPage';
import TodayPage from './components/TodayPage';
import ArenaPage from './components/ArenaPage';
import LoginPage from './components/LoginPage';
import AnnouncePage from './components/AnnouncePage';

const TABS = [
  { key: 'announce', label: '公告', sub: '更新·大事' },
  { key: 'today', label: '今日', sub: '开市前审股' },
  { key: 'arena', label: '选手', sub: '股林大会' },
  { key: 'recommend', label: '诊股', sub: '个股综合判断' },
  { key: 'history', label: '历史', sub: '诊股记录' },
  { key: 'positions', label: '持仓', sub: '账户持仓' },
  { key: 'watchlist', label: '自选股', sub: '收藏的标的' },
  { key: 'info-edge', label: '信息差', sub: '龙虎榜·资金·解禁' },
  { key: 'risk', label: '盘面', sub: '大盘风险' },
  { key: 'learning', label: '学习', sub: '经验积累' },
  { key: 'settings', label: '设置', sub: '大模型配置' },
];

function Masthead({ date, user, onLogout }) {
  return (
    <header className="border-b border-rule pb-4 mb-6">
      <div className="flex items-baseline justify-between flex-wrap gap-3">
        <div>
          <h1 className="headline text-4xl md:text-5xl text-ink">
            盘面
          </h1>
          <p className="text-sm text-graphite mt-1 font-sans tracking-wide">
            A股智能分析 · 家人版
          </p>
        </div>
        <div className="text-right font-mono text-xs text-ash flex items-baseline gap-4">
          <div>
            <div>{date}</div>
            <div className="mt-0.5">数据源 akshare · 仅供参考</div>
          </div>
          {user && (
            <div className="flex items-center gap-2">
              <span className="text-graphite">{user.username}</span>
              {user.is_admin && (
                <span className="text-xs text-tea border border-rule px-1.5 py-0.5">管理员</span>
              )}
              <button onClick={onLogout} className="btn-ghost text-xs">退出</button>
            </div>
          )}
        </div>
      </div>
    </header>
  );
}

function Nav({ mode, setMode, annDot }) {
  return (
    <nav className="border-b border-rule mb-6 overflow-x-auto">
      <ul className="flex gap-0 -mb-px">
        {TABS.map(t => (
          <li key={t.key}>
            <button
              onClick={() => setMode(t.key)}
              className={`px-5 py-2.5 text-sm border-b-2 transition-colors whitespace-nowrap ${
                mode === t.key
                  ? 'border-ink text-ink font-semibold'
                  : 'border-transparent text-graphite hover:text-ink'
              }`}
            >
              <span className="font-serif">{t.label}</span>
              {t.key === 'announce' && annDot && mode !== 'announce' && (
                <span className="ml-1.5 inline-block w-2 h-2 rounded-full bg-[#b8341f] align-middle" title="有新公告" />
              )}
              <span className="ml-2 text-xs text-ash hidden md:inline">{t.sub}</span>
            </button>
          </li>
        ))}
      </ul>
    </nav>
  );
}

export default function App() {
  const { user, loading: authLoading, logout } = useAuth();
  const [mode, setMode] = useState('today');
  const [recommendSymbol, setRecommendSymbol] = useState(null);
  // 刷新计数：即使重复点击同一股票也强制重新诊股（state bailout 不会因值相同重渲染）
  const [recommendKey, setRecommendKey] = useState(0);
  const [result, setResult] = useState(null);
  const [loading, setLoading] = useState(false);
  // render-once-then-hide：记录已访问过的 tab，首次访问即挂载，之后仅切换显隐，避免切 tab 卸载中断 in-flight 请求
  const [visited, setVisited] = useState(() => new Set(['today']));
  const [today] = useState(() => {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`;
  });

  // ===== 公告未读红点：最新公告时间 > 本地已读时间（YYYY-MM-DD HH:MM:SS 字典序可靠） =====
  const [annDot, setAnnDot] = useState(false);
  const annLatestRef = useRef(null);

  useEffect(() => {
    if (!user) return;
    let alive = true;
    (async () => {
      try {
        const r = await fetch('/api/announcements?limit=1');
        if (!r.ok || !alive) return;
        const d = await r.json();
        const latest = (d.items || [])[0]?.created_at;
        if (!latest) return;
        annLatestRef.current = latest;
        if (latest > (localStorage.getItem('ann_seen_at') || '')) setAnnDot(true);
      } catch { /* 红点检查失败不影响主功能 */ }
    })();
    return () => { alive = false; };
  }, [user]);

  const markAnnSeen = useCallback((latest) => {
    const t = latest || annLatestRef.current;
    if (t) localStorage.setItem('ann_seen_at', t);
    setAnnDot(false);
  }, []);

  // 切到公告 tab 即视为已读
  useEffect(() => {
    if (mode === 'announce' && annDot) markAnnSeen();
  }, [mode, annDot, markAnnSeen]);

  useEffect(() => {
    setVisited(prev => {
      if (prev.has(mode)) return prev;
      const next = new Set(prev);
      next.add(mode);
      return next;
    });
  }, [mode]);

  if (authLoading) {
    return (
      <div className="min-h-screen flex items-center justify-center">
        <div className="text-ash font-mono text-sm">加载中…</div>
      </div>
    );
  }

  if (!user) {
    return <LoginPage />;
  }

  return (
    <div className="min-h-screen max-w-[1240px] mx-auto px-5 md:px-8 py-6">
      <Masthead date={today} user={user} onLogout={logout} />
      <Nav mode={mode} setMode={setMode} annDot={annDot} />

      <main className="ink-rise">
        <div style={{ display: mode === 'announce' ? 'block' : 'none' }}>
          {visited.has('announce') && <AnnouncePage onSeen={markAnnSeen} />}
        </div>

        <div style={{ display: mode === 'today' ? 'block' : 'none' }}>
          {visited.has('today') && (
            <TodayPage
              active={mode === 'today'}
              onPick={(symbol) => {
                setRecommendSymbol(symbol);
                setRecommendKey((n) => n + 1);
                setMode('recommend');
              }}
              onGoPositions={() => setMode('positions')}
            />
          )}
        </div>

        <div style={{ display: mode === 'arena' ? 'block' : 'none' }}>
          {visited.has('arena') && (
            <ArenaPage
              active={mode === 'arena'}
              onPick={(symbol) => {
                setRecommendSymbol(symbol);
                setRecommendKey((n) => n + 1);
                setMode('recommend');
              }}
            />
          )}
        </div>

        <div style={{ display: mode === 'recommend' ? 'block' : 'none' }}>
          {visited.has('recommend') && <RecommendPage key={`${recommendSymbol}-${recommendKey}`} initialSymbol={recommendSymbol} />}
        </div>

        <div style={{ display: mode === 'history' ? 'block' : 'none' }}>
          {visited.has('history') && (
            <HistoryPage
              onPick={(symbol) => {
                setRecommendSymbol(symbol);
                setRecommendKey((n) => n + 1);
                setMode('recommend');
              }}
            />
          )}
        </div>

        <div style={{ display: mode === 'positions' ? 'block' : 'none' }}>
          {visited.has('positions') && (
            <PositionsPage
              active={mode === 'positions'}
              onPick={(symbol) => {
                setRecommendSymbol(symbol);
                setRecommendKey((n) => n + 1);
                setMode('recommend');
              }}
            />
          )}
        </div>

        <div style={{ display: mode === 'watchlist' ? 'block' : 'none' }}>
          {/* 三段式跳转（2026-09-01 修复：原 onPick={() => setMode('recommend')} 丢弃 symbol，
              自选股点「诊股」会显示上一次诊过的别的股票 —— 投资场景下看错股票的建议有实际误导） */}
          {visited.has('watchlist') && (
            <WatchlistPage
              active={mode === 'watchlist'}
              onPick={(symbol) => {
                setRecommendSymbol(symbol);
                setRecommendKey((n) => n + 1);
                setMode('recommend');
              }}
            />
          )}
        </div>

        <div style={{ display: mode === 'info-edge' ? 'block' : 'none' }}>
          {visited.has('info-edge') && (
            <InfoEdgePage
              onPick={(symbol) => {
                setRecommendSymbol(symbol);
                setRecommendKey((n) => n + 1);
                setMode('recommend');
              }}
            />
          )}
        </div>

        <div style={{ display: mode === 'risk' ? 'block' : 'none' }}>
          {visited.has('risk') && <RiskDashboard />}
        </div>

        <div style={{ display: mode === 'settings' ? 'block' : 'none' }}>
          {visited.has('settings') && <SettingsPage />}
        </div>

        <div style={{ display: mode === 'learning' ? 'block' : 'none' }}>
          {visited.has('learning') && (
            <LearningPage
              onPick={(symbol) => {
                setRecommendSymbol(symbol);
                setRecommendKey((n) => n + 1);
                setMode('recommend');
              }}
            />
          )}
        </div>
      </main>

      <footer className="mt-12 pt-4 border-t border-rule text-xs text-ash font-mono">
        盘面 · 仅供家人参考 · 投资有风险
      </footer>
    </div>
  );
}
