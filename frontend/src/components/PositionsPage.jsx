import { useState, useEffect, useCallback } from 'react';

/**
 * 持仓 tab
 * 数据来源：本地 Windows 小软件 broker_sync/sync.py 通过同花顺读取后 POST 上传
 *   后端 GET /api/broker/positions 返回 {items, total, synced_at, total_pnl, total_market_value, total_pnl_pct, balance}
 *   后端 GET /api/broker/orders    返回今日委托流水
 *   后端 GET /api/broker/client-info 返回小软件元信息；GET /api/broker/client 下载 exe
 *
 * 信息差扫描：GET /api/info-edge/positions-alert
 *   返回 {alerts: [{symbol, lhb_hits, restricted_hits, sell_probability, risk_level, signals}], summary}
 */
export default function PositionsPage({ onPick, active }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [uploading, setUploading] = useState(false);
  const [uploadMsg, setUploadMsg] = useState('');

  // 委托流水
  const [orders, setOrders] = useState(null);
  const [ordersLoading, setOrdersLoading] = useState(false);
  const [showOrders, setShowOrders] = useState(false);

  // 小软件下载
  const [clientInfo, setClientInfo] = useState(null);
  const [downloading, setDownloading] = useState(false);
  const [downloadMsg, setDownloadMsg] = useState('');

  // 信息差扫描状态
  const [alertData, setAlertData] = useState(null);
  const [scanning, setScanning] = useState(false);
  const [scanMsg, setScanMsg] = useState('');
  // symbol -> alert 索引，便于表格行查找
  const [alertMap, setAlertMap] = useState({});

  // 调仓建议状态（功能 B）
  const [adviceData, setAdviceData] = useState(null);
  const [adviceLoading, setAdviceLoading] = useState(false);
  const [adviceMsg, setAdviceMsg] = useState('');

  // 手动持仓（对话记账已下线，直接用 改/卖/删 管理）
  const [manualPos, setManualPos] = useState(null);   // GET /portfolio/positions
  const [manualPosError, setManualPosError] = useState(''); // 加载失败反馈（UX审查 f7）
  const [manualLoading, setManualLoading] = useState(false);
  const [evalMsg, setEvalMsg] = useState('');
  const [portEval, setPortEval] = useState(null);
  const [portEvalLoading, setPortEvalLoading] = useState(false);
  // 手动持仓 改/卖/删 操作反馈（Phase5：不依赖 AI 对话，直接管理）
  const [posOpMsg, setPosOpMsg] = useState(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const r = await fetch('/api/broker/positions');
      const d = await r.json();
      setData(d);
    } catch (e) {
      setError('加载持仓失败: ' + e.message);
    }
    setLoading(false);
  }, []);

  const loadClientInfo = useCallback(async () => {
    try {
      const r = await fetch('/api/broker/client-info');
      if (r.ok) setClientInfo(await r.json());
    } catch (e) {
      // 静默失败，下载按钮仍然显示
    }
  }, []);

  const loadOrders = useCallback(async () => {
    setOrdersLoading(true);
    try {
      const r = await fetch('/api/broker/orders');
      if (r.ok) setOrders(await r.json());
    } catch (e) {
      // 静默
    }
    setOrdersLoading(false);
  }, []);

  // 手动持仓列表（2026-09-01 UX审查 f7：失败不再静默，显式报错）
  const loadManualPos = useCallback(async () => {
    setManualLoading(true);
    setManualPosError('');
    try {
      const r = await fetch('/api/ai/portfolio/positions');
      if (r.ok) {
        setManualPos(await r.json());
      } else {
        setManualPosError(`手动持仓加载失败 (${r.status})，请刷新重试`);
      }
    } catch (e) {
      setManualPosError('手动持仓加载失败: ' + e.message);
    }
    setManualLoading(false);
  }, []);

  // 手动持仓深度评估
  const handlePortEval = async () => {
    setPortEvalLoading(true);
    setPortEval(null);
    setEvalMsg('');
    try {
      const r = await fetch('/api/ai/portfolio/evaluate');
      const d = await r.json();
      if (d.items && d.items.length > 0) {
        setPortEval(d);
        const c = d.action_counts || {};
        setEvalMsg(`✓ 深度评估完成：${c.hold || 0} 持有 / ${c.reduce || 0} 减仓 / ${c.clear || 0} 清仓`);
      } else {
        setEvalMsg(d.error || '✗ 无可评估持仓');
      }
    } catch (e) {
      setEvalMsg(`✗ 评估请求失败: ${e.message}`);
    }
    setPortEvalLoading(false);
  };

  useEffect(() => { load(); loadClientInfo(); loadManualPos(); }, [load, loadClientInfo, loadManualPos]);

  // tab 激活时刷新（今日页「记一笔」后切到本页能看到新持仓 —— 2026-09-01 实用性审查修复）
  useEffect(() => {
    if (active) { load(); loadManualPos(); }
  }, [active, load, loadManualPos]);

  // 手动持仓 改/卖/删（Phase5：直接调 quick-edit，无 LLM。
  // UX审查修复：拦截 0 股、卖出默认留空、清仓二次确认、modify 可改备注）
  const runPosOp = async (it, action) => {
    let body;
    if (action === 'delete') {
      if (!window.confirm(`确认删除 ${it.symbol} 的持仓记录？`)) return;
      body = { symbol: it.symbol, action: 'delete' };
    } else if (action === 'sell') {
      const vStr = window.prompt(`卖出 ${it.symbol} 多少股？（当前 ${it.volume} 股；留空=全部卖出）`, '');
      if (vStr == null) return;
      const vol = vStr.trim() === '' ? it.volume : parseInt(vStr, 10);
      if (!Number.isInteger(vol) || vol <= 0) { setPosOpMsg({ symbol: it.symbol, text: '卖出股数需为正整数', ok: false }); return; }
      // 清仓（>= 持仓）是破坏性操作，与「删」同一保护等级
      if (vol >= it.volume && !window.confirm(`将按 ${it.volume} 股全部卖出并清除记录，确认？`)) return;
      body = { symbol: it.symbol, action: 'sell', volume: vol };
    } else { // modify（改总数/成本/备注，2026-09-01 补备注 U 缺口 f6）
      const vStr = window.prompt(`修改 ${it.symbol} 总数量（当前 ${it.volume} 股，留空不变）：`, '');
      if (vStr == null) return;
      const cStr = window.prompt(`修改成本价（当前 ¥${it.cost ?? '—'}，留空不变）：`, '');
      if (cStr == null) return;
      const nStr = window.prompt(`修改备注（当前 ${it.note || '—'}，留空不变）：`, '');
      if (nStr == null) return;
      const v = vStr.trim() === '' ? null : parseInt(vStr, 10);
      const c = cStr.trim() === '' ? null : parseFloat(cStr);
      const n = nStr.trim();
      if ((v != null && (!Number.isInteger(v) || v <= 0)) || (c != null && (!isFinite(c) || c <= 0))) {
        setPosOpMsg({ symbol: it.symbol, text: '数量/成本格式不正确', ok: false });
        return;
      }
      if (v == null && c == null && !n) { setPosOpMsg({ symbol: it.symbol, text: '未做任何修改', ok: false }); return; }
      body = { symbol: it.symbol, action: 'modify' };
      if (v != null) body.volume = v;
      if (c != null) body.cost = c;
      if (n) body.note = n;
    }
    try {
      const r = await fetch('/api/ai/portfolio/quick-edit', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      const d = await r.json();
      setPosOpMsg({ symbol: it.symbol, text: (d && (d.reply || d.error)) || `请求失败 (${r.status})`, ok: r.ok });
      if (r.ok) {
        loadManualPos(); // 操作成功后刷新列表
        // 持仓变了，旧的深度评估/调仓建议结论作废（UX审查 f11）
        setPortEval(null);
        setAdviceData(null);
      }
    } catch (e) {
      setPosOpMsg({ symbol: it.symbol, text: '操作失败: ' + e.message, ok: false });
    }
  };

  // 持仓变化时清空过期的预警
  useEffect(() => {
    setAlertData(null);
    setAlertMap({});
    setScanMsg('');
  }, [data?.synced_at]);

  const handleUpload = async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setUploading(true);
    setUploadMsg('');
    const fd = new FormData();
    fd.append('file', file);
    try {
      const r = await fetch('/api/broker/upload-csv', { method: 'POST', body: fd });
      const d = await r.json();
      if (r.ok && d.ok) {
        setUploadMsg(`✓ 已上传 ${d.count} 条持仓 · 总盈亏 ¥${d.total_pnl}`);
        load();
      } else {
        setUploadMsg(`✗ ${d.detail || '上传失败'}`);
      }
    } catch (err) {
      setUploadMsg(`✗ ${err.message}`);
    }
    setUploading(false);
    e.target.value = '';
  };

  const handleDownloadClient = async () => {
    setDownloading(true);
    setDownloadMsg('');
    try {
      const r = await fetch('/api/broker/client');
      if (!r.ok) {
        const d = await r.json().catch(() => ({}));
        setDownloadMsg(`✗ ${d.detail || '下载失败（HTTP ' + r.status + '）'}`);
      } else {
        // 触发浏览器下载
        const blob = await r.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = clientInfo?.filename || '同花顺持仓同步.exe';
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        URL.revokeObjectURL(url);
        setDownloadMsg('✓ 已开始下载，双击运行即可');
      }
    } catch (err) {
      setDownloadMsg(`✗ ${err.message}`);
    } finally {
      setDownloading(false);
    }
  };

  const toggleOrders = () => {
    if (!showOrders && !orders) {
      loadOrders();
    }
    setShowOrders(!showOrders);
  };

  const handleScan = async () => {
    setScanning(true);
    setScanMsg('');
    try {
      const r = await fetch('/api/info-edge/positions-alert');
      const d = await r.json();
      if (d.error) {
        setScanMsg(`✗ ${d.error}`);
        setAlertData(null);
        setAlertMap({});
      } else {
        setAlertData(d);
        const m = {};
        (d.alerts || []).forEach((a) => { m[a.symbol] = a; });
        setAlertMap(m);
        const s = d.summary || {};
        const errs = d.errors || [];
        let msg = `✓ 扫描完成：${s.alerted || 0} 只预警 / ${s.normal || 0} 只正常`;
        if (errs.length > 0) msg += `（${errs.length} 个数据源异常）`;
        setScanMsg(msg);
      }
    } catch (e) {
      setScanMsg(`✗ 扫描失败: ${e.message}`);
    }
    setScanning(false);
  };

  const handleAdvice = async () => {
    setAdviceLoading(true);
    setAdviceMsg('');
    setAdviceData(null);
    try {
      const r = await fetch('/api/ai/position-advice');
      const d = await r.json();
      if (d.error && (!d.items || d.items.length === 0)) {
        setAdviceMsg(`✗ ${d.error}`);
      } else if (d.items && d.items.length > 0) {
        setAdviceData(d);
        const c = d.action_counts || {};
        const p = d.portfolio;
        const posBits = [`${c.hold || 0} 持有 / ${c.reduce || 0} 减仓 / ${c.clear || 0} 清仓`];
        if (p?.summary) posBits.push(p.summary);
        setAdviceMsg(`✓ 调仓建议生成：${posBits.join('；')}`);
      } else {
        setAdviceMsg(d.error || '✗ 无可分析持仓');
      }
    } catch (e) {
      setAdviceMsg(`✗ 请求失败: ${e.message}`);
    }
    setAdviceLoading(false);
  };

  const fmt = (v, digits = 2) => {
    if (v === null || v === undefined) return '—';
    return Number(v).toLocaleString('zh-CN', {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    });
  };

  const fmtVol = (v) => {
    if (v === null || v === undefined) return '—';
    return Number(v).toLocaleString('zh-CN');
  };

  const pnlClass = (pnl) => {
    if (pnl === null || pnl === undefined) return 'text-ash';
    if (pnl > 0) return 'sig-up';
    if (pnl < 0) return 'sig-down';
    return 'sig-flat';
  };

  const pnlSign = (v) => (v > 0 ? '+' : '');

  // 风险等级 → 徽章 class
  const riskBadgeClass = (level) => {
    if (level === 'high') return 'bg-sig-up';
    if (level === 'medium') return 'bg-sig-flat';
    return 'text-ash';
  };
  const riskLabel = (level) => {
    if (level === 'high') return '高风险';
    if (level === 'medium') return '中风险';
    return '正常';
  };

  // 卖出概率色：>=70 红，60-69 橙，其余灰
  const probClass = (p) => {
    if (p === null || p === undefined) return 'text-ash';
    if (p >= 70) return 'sig-up';
    if (p >= 60) return 'sig-flat';
    return 'text-graphite';
  };

  const totalPnl = data?.total_pnl ?? 0;
  const totalPnlPct = data?.total_pnl_pct ?? 0;
  const totalMV = data?.total_market_value ?? 0;
  const totalCost = data?.total_cost ?? 0;
  const syncedAt = data?.synced_at;
  const items = data?.items ?? [];
  const balance = data?.balance;

  // 预警统计
  const summary = alertData?.summary;
  const highCount = (alertData?.alerts || []).filter(a => a.risk_level === 'high').length;
  const mediumCount = (alertData?.alerts || []).filter(a => a.risk_level === 'medium').length;

  return (
    <section className="max-w-5xl">
      <div className="flex items-baseline justify-between mb-4 border-b border-rule pb-2 flex-wrap gap-2">
        <h2 className="headline text-2xl text-ink">持仓</h2>
        <div className="flex items-center gap-3 text-xs text-ash font-mono">
          <span>{items.length} 只</span>
          <button
            onClick={load}
            disabled={loading}
            className="btn-ghost text-xs"
            title="刷新持仓"
          >
            {loading ? '刷新中…' : '刷新'}
          </button>
          <button
            onClick={handleScan}
            disabled={scanning || items.length === 0}
            className="btn-primary text-xs"
            title="扫描龙虎榜异动 + 限售解禁信号"
          >
            {scanning ? '扫描中…' : '信息差扫描'}
          </button>
          <button
            onClick={handleAdvice}
            disabled={adviceLoading || items.length === 0}
            className="btn-ghost text-xs border border-tea text-tea"
            title="AI 分析全部持仓，给出持有/减仓/清仓建议 + 行业替代"
          >
            {adviceLoading ? 'AI 分析中…' : '调仓建议'}
          </button>
          <button
            onClick={toggleOrders}
            disabled={!syncedAt}
            className="btn-ghost text-xs"
            title="查看今日委托/成交"
          >
            {showOrders ? '隐藏委托' : '今日委托'}
          </button>
          <label
            className={`btn-ghost text-xs cursor-pointer ${uploading ? 'opacity-60 pointer-events-none' : ''}`}
            title="上传钱龙/同花顺导出的持仓文件（支持 .xls/.xlsx/.csv）"
          >
            {uploading ? '上传中…' : '上传持仓'}
            <input
              type="file"
              accept=".xls,.xlsx,.csv"
              onChange={handleUpload}
              className="hidden"
              disabled={uploading}
            />
          </label>
          <button
            onClick={handleDownloadClient}
            disabled={downloading}
            className="btn-primary text-xs"
            title="下载本地同步小软件（双击即用，无需装 Python）"
          >
            {downloading ? '下载中…' : '↓ 下载同步助手'}
          </button>
        </div>
      </div>

      {error && (
        <div className="panel p-4 text-sig-up text-sm mb-4">⚠ {error}</div>
      )}

      {uploadMsg && (
        <div className={`panel p-3 text-sm mb-4 ${uploadMsg.startsWith('✓') ? 'text-tea' : 'text-sig-up'}`}>
          {uploadMsg}
        </div>
      )}

      {downloadMsg && (
        <div className={`panel p-3 text-sm mb-4 ${downloadMsg.startsWith('✓') ? 'text-tea' : 'text-sig-up'}`}>
          {downloadMsg}
        </div>
      )}

      {scanMsg && (
        <div className={`panel p-3 text-sm mb-4 ${scanMsg.startsWith('✓') ? 'text-tea' : 'text-sig-up'}`}>
          {scanMsg}
        </div>
      )}

      {adviceMsg && (
        <div className={`panel p-3 text-sm mb-4 ${adviceMsg.startsWith('✓') ? 'text-tea' : 'text-sig-up'}`}>
          {adviceMsg}
        </div>
      )}

      {/* 手动登记持仓 */}
      <div className="panel mb-6 ink-rise">
        <div className="flex items-baseline justify-between flex-wrap gap-3">
          <div>
            <h3 className="headline text-xl text-ink">手动登记持仓</h3>
            <p className="text-xs text-ash mt-1 leading-relaxed">
              在下方列表用 <span className="text-tea font-mono">改 / 卖 / 删</span> 直接管理；
              或在「今日」页用「记一笔」登记买卖。点「深度评估」逐只做 AI 研判。
            </p>
          </div>
          <div className="flex items-center gap-2">
            <button
              onClick={handlePortEval}
              disabled={portEvalLoading || !manualPos || manualPos.total === 0}
              className="btn-primary text-xs"
              title="对手动登记的持仓逐只做 AI 深度评估（每日收盘 cron 也会自动推送）"
            >
              {portEvalLoading ? '评估中…' : '深度评估'}
            </button>
            <button onClick={() => { loadManualPos(); load(); }} className="btn-ghost text-xs" disabled={manualLoading}>
              {manualLoading ? '刷新中…' : '刷新'}
            </button>
          </div>
        </div>

        {/* 深度评估反馈 */}
        {evalMsg && (
          <div className={`mt-3 text-sm px-3 py-2 border ${evalMsg.startsWith('✓') ? 'text-tea border-tea/40' : 'text-sig-up border-rule'}`}>
            {evalMsg}
          </div>
        )}

        {/* 手动持仓加载失败反馈（UX审查 f7） */}
        {manualPosError && (
          <div className="mt-3 text-xs text-sig-up border border-rule px-3 py-2">
            {manualPosError}
            <button onClick={loadManualPos} className="ml-2 underline">重试</button>
          </div>
        )}

        {/* 手动登记持仓列表 */}
        {manualPos && manualPos.total > 0 && (
          <div className="mt-4 border border-rule">
            <div className="flex items-baseline justify-between px-3 py-2 border-b border-rule text-xs font-mono text-graphite flex-wrap gap-2">
              <span>
                手动登记 {manualPos.total} 只 · 成本 ¥{manualPos.total_cost?.toLocaleString()}
                {' '}· 市值 ¥{manualPos.total_mv?.toLocaleString()}
              </span>
              <span className={manualPos.total_pnl >= 0 ? 'sig-up' : 'sig-down'}>
                盈亏 {manualPos.total_pnl >= 0 ? '+' : ''}¥{manualPos.total_pnl?.toLocaleString()}
                （{manualPos.total_pnl >= 0 ? '+' : ''}{manualPos.total_pnl_pct}%）
              </span>
            </div>
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-rule text-ash text-xs">
                  <th className="text-left py-2 px-3 font-normal">代码 / 名称</th>
                  <th className="text-right py-2 px-3 font-normal">持仓</th>
                  <th className="text-right py-2 px-3 font-normal">成本</th>
                  <th className="text-right py-2 px-3 font-normal">现价</th>
                  <th className="text-right py-2 px-3 font-normal">盈亏</th>
                  <th className="text-left py-2 px-3 font-normal">备注</th>
                  <th className="py-2 px-3"></th>
                </tr>
              </thead>
              <tbody>
                {manualPos.items.map((it) => (
                  <tr key={it.symbol} className="border-b border-rule/40 hover:bg-paper/60">
                    <td className="py-2 px-3">
                      <div className="font-serif font-semibold text-ink">{it.name || it.symbol}</div>
                      <div className="flex items-center gap-2 flex-wrap">
                        <span className="font-mono text-xs text-ash">{it.symbol}</span>
                        {/* Phase2/4：来自系统推荐的持仓——实际盈亏 vs 推荐后表现对照 */}
                        {it.recommend && (
                          <span className="text-[11px] px-1.5 py-px border border-tea/40 text-tea font-mono">
                            AI推荐 {it.recommend.date?.slice(5)}
                            {it.recommend.fwd_5d != null && (
                              <span className={it.recommend.fwd_5d >= 0 ? ' sig-up' : ' sig-down'}>
                                {' '}系统5日 {it.recommend.fwd_5d >= 0 ? '+' : ''}{it.recommend.fwd_5d}%
                              </span>
                            )}
                            {it.pnl_pct != null && (
                              <span className={it.pnl_pct >= 0 ? ' sig-up' : ' sig-down'}>
                                {' '}你实盘 {it.pnl_pct >= 0 ? '+' : ''}{it.pnl_pct}%
                              </span>
                            )}
                          </span>
                        )}
                      </div>
                    </td>
                    <td className="py-2 px-3 text-right font-mono text-ink">{it.volume?.toLocaleString()}</td>
                    <td className="py-2 px-3 text-right font-mono text-graphite">¥{it.cost ?? '—'}</td>
                    <td className="py-2 px-3 text-right font-mono text-graphite">¥{it.current_price ?? '—'}</td>
                    <td className={`py-2 px-3 text-right font-mono font-semibold ${
                      it.pnl === null ? 'text-ash' : it.pnl >= 0 ? 'sig-up' : 'sig-down'
                    }`}>
                      {it.pnl === null ? '—' : (it.pnl >= 0 ? '+' : '') + '¥' + it.pnl?.toLocaleString()}
                    </td>
                    <td className="py-2 px-3 text-xs text-ash max-w-[140px] truncate">{it.note || '—'}</td>
                    <td className="py-2 px-3 text-right">
                      <div className="flex items-center justify-end gap-1.5 flex-wrap">
                        <button onClick={() => runPosOp(it, 'modify')} className="btn-ghost text-xs" title="改数量/成本">改</button>
                        <button onClick={() => runPosOp(it, 'sell')} className="btn-ghost text-xs" title="卖出（部分或全部）">卖</button>
                        <button onClick={() => runPosOp(it, 'delete')} className="btn-ghost text-xs text-sig-up" title="删除记录">删</button>
                        <button onClick={() => onPick && onPick(it.symbol)} className="btn-ghost text-xs" title="去诊股">诊股</button>
                      </div>
                      {posOpMsg && posOpMsg.symbol === it.symbol && (
                        <div className={`text-[11px] mt-1 font-mono ${posOpMsg.ok ? 'text-tea' : 'text-sig-up'}`}>
                          {posOpMsg.text}
                        </div>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {/* 手动持仓评估结果（与调仓建议共用 AdviceCard） */}
        {(portEvalLoading || portEval) && (
          <div className="mt-4">
            {portEvalLoading && (
              <div className="text-center py-4 text-ash font-mono text-sm">
                正在对手动持仓做 AI 深度评估（并行，约 1-2 分钟）…
              </div>
            )}
            {portEval && portEval.items.length > 0 && (
              <div className="space-y-4">
                {portEval.items.map((it) => (
                  <AdviceCard key={it.symbol} item={it} onPick={onPick} />
                ))}
              </div>
            )}
          </div>
        )}
      </div>

      {/* 调仓建议结果面板（功能 B） */}
      {(adviceLoading || adviceData) && (
        <div className="panel p-5 mb-6 ink-rise">
          <div className="flex items-baseline justify-between flex-wrap gap-2 mb-3">
            <h3 className="headline text-xl text-ink">AI 调仓建议</h3>
            {adviceData && (
              <div className="flex items-center gap-3 text-xs font-mono text-graphite">
                {(adviceData.action_counts?.clear > 0) && (
                  <span className="sig-down font-semibold">清仓 {adviceData.action_counts.clear}</span>
                )}
                {(adviceData.action_counts?.reduce > 0) && (
                  <span className="sig-flat font-semibold">减仓 {adviceData.action_counts.reduce}</span>
                )}
                {(adviceData.action_counts?.hold > 0) && (
                  <span className="sig-up font-semibold">持有 {adviceData.action_counts.hold}</span>
                )}
                <span className="text-ash">{adviceData.generated_at?.slice(11) || ''}</span>
              </div>
            )}
          </div>

          <p className="text-xs text-ash mb-3 leading-relaxed">
            基于技术面 + 新闻面 + 基本面 + 信息差 + <span className="text-tea">持仓盈亏/占比</span> 的 AI 综合研判，
            给出 hold/reduce/clear 建议 + 同行业替代标的。每只约 15-30 秒，最多分析 10 只。
          </p>

          {/* 组合级总览 */}
          {adviceData?.portfolio && (
            <div className="mb-4 border border-rule bg-paper p-4">
              <div className="flex items-baseline justify-between flex-wrap gap-2 mb-2">
                <span className="text-tea text-xs font-mono">组合仓位总览</span>
                <span className="text-xs font-mono text-ash">
                  股票 {adviceData.portfolio.current_stock_pct}% → 建议 {adviceData.portfolio.target_stock_pct}%
                  {' '}· 可释放现金 ≈ {adviceData.portfolio.freed_cash_pct}%
                </span>
              </div>
              <p className="text-sm text-graphite leading-relaxed mb-2">
                {adviceData.portfolio.summary}
              </p>
              <p className="text-xs text-ash leading-relaxed">{adviceData.portfolio.hint}</p>
            </div>
          )}

          {adviceLoading && (
            <div className="text-center py-6 text-ash font-mono text-sm">
              正在用 AI 分析 {items.length} 只持仓…
              <div className="text-xs mt-1">并行调 LLM（最多 3 并发），整体约 1-3 分钟</div>
            </div>
          )}

          {adviceData && adviceData.items.length > 0 && (
            <div className="space-y-4">
              {adviceData.items.map((it) => (
                <AdviceCard key={it.symbol} item={it} onPick={onPick} />
              ))}
              <div className="text-xs text-ash mt-2 font-mono text-right">
                仅供参考，不构成投资建议 · AI 输出可能存在偏差
              </div>
            </div>
          )}
        </div>
      )}

      {/* 下载小软件使用提示 */}
      {clientInfo && clientInfo.available && (
        <div className="panel p-3 mb-4 text-xs text-graphite font-mono bg-paper/60">
          <span className="text-tea">↓ 同步助手 v1.0</span>
          <span className="text-ash mx-2">·</span>
          <span>{clientInfo.size_mb} MB</span>
          <span className="text-ash mx-2">·</span>
          <span>更新于 {clientInfo.updated_at}</span>
          <span className="text-ash mx-2">·</span>
          <span className="text-graphite">使用步骤：下载 → 双击运行 → 自动读取同花顺持仓并上传</span>
        </div>
      )}

      {/* 汇总卡 */}
      {data && items.length > 0 && (
        <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-6 ink-rise">
          <div className="panel p-4">
            <div className="text-ash text-xs font-mono">总市值</div>
            <div className="font-mono text-2xl font-bold text-ink mt-1">
              ¥{fmt(totalMV)}
            </div>
            <div className="text-ash text-xs font-mono mt-0.5">
              成本 ¥{fmt(totalCost)}
            </div>
          </div>
          <div className="panel p-4">
            <div className="text-ash text-xs font-mono">总盈亏</div>
            <div className={`font-mono text-2xl font-bold mt-1 ${pnlClass(totalPnl)}`}>
              {pnlSign(totalPnl)}¥{fmt(totalPnl)}
            </div>
            <div className="text-ash text-xs font-mono mt-0.5">浮动</div>
          </div>
          <div className="panel p-4">
            <div className="text-ash text-xs font-mono">盈亏率</div>
            <div className={`font-mono text-2xl font-bold mt-1 ${pnlClass(totalPnlPct)}`}>
              {pnlSign(totalPnlPct)}{fmt(totalPnlPct)}%
            </div>
            <div className="text-ash text-xs font-mono mt-0.5">相对成本</div>
          </div>
          {balance ? (
            <div className="panel p-4 border-l-2 border-l-tea">
              <div className="text-ash text-xs font-mono">账户资金</div>
              <div className="font-mono text-2xl font-bold text-ink mt-1">
                ¥{fmt(balance.total_asset)}
              </div>
              <div className="text-ash text-xs font-mono mt-0.5">
                可用 ¥{fmt(balance.available)}
                {balance.frozen ? ` / 冻结 ¥${fmt(balance.frozen)}` : ''}
              </div>
            </div>
          ) : (
            <div className="panel p-4">
              <div className="text-ash text-xs font-mono">同步时间</div>
              <div className="font-mono text-sm text-ink mt-2 break-all">
                {syncedAt || '—'}
              </div>
              <div className="text-ash text-xs font-mono mt-0.5">同花顺快照</div>
            </div>
          )}
        </div>
      )}

      {/* 资金明细卡（balance 存在时显示，含今日盈亏和同步时间） */}
      {data && items.length > 0 && balance && (
        <div className="grid grid-cols-2 md:grid-cols-3 gap-3 mb-6 ink-rise">
          <div className="panel p-4">
            <div className="text-ash text-xs font-mono">今日盈亏</div>
            <div className={`font-mono text-xl font-bold mt-1 ${pnlClass(balance.pnl_today)}`}>
              {pnlSign(balance.pnl_today || 0)}¥{fmt(balance.pnl_today)}
            </div>
            <div className="text-ash text-xs font-mono mt-0.5">当日浮动</div>
          </div>
          <div className="panel p-4">
            <div className="text-ash text-xs font-mono">证券市值</div>
            <div className="font-mono text-xl font-bold text-ink mt-1">
              ¥{fmt(balance.market_value)}
            </div>
            <div className="text-ash text-xs font-mono mt-0.5">持仓市值</div>
          </div>
          <div className="panel p-4">
            <div className="text-ash text-xs font-mono">同步时间</div>
            <div className="font-mono text-sm text-ink mt-2 break-all">
              {balance.synced_at || syncedAt || '—'}
            </div>
            <div className="text-ash text-xs font-mono mt-0.5">同花顺快照</div>
          </div>
        </div>
      )}

      {/* 信息差预警汇总 */}
      {alertData && summary && (
        <div className="panel p-4 mb-4 ink-rise border-l-4 border-l-sig-up">
          <div className="flex items-baseline justify-between flex-wrap gap-2">
            <div className="flex items-center gap-4 flex-wrap">
              <span className="font-serif font-semibold text-ink">信息差预警</span>
              <span className="font-mono text-sm">
                <span className="sig-up font-bold">{summary.alerted || 0}</span>
                <span className="text-ash"> 只预警</span>
                <span className="text-ash mx-2">/</span>
                <span className="sig-down font-bold">{summary.normal || 0}</span>
                <span className="text-ash"> 只正常</span>
              </span>
              {highCount > 0 && (
                <span className="bg-sig-up text-xs px-2 py-0.5 font-mono">
                  高风险 {highCount}
                </span>
              )}
              {mediumCount > 0 && (
                <span className="bg-sig-flat text-xs px-2 py-0.5 font-mono">
                  中风险 {mediumCount}
                </span>
              )}
            </div>
            <span className="text-xs text-ash font-mono">
              规则：龙虎榜净卖出 +20% · 上榜后1日跌&gt;5% +15% · 30天内解禁占流通&gt;10% +20% · 90天内解禁 +10%
            </span>
          </div>
        </div>
      )}

      {/* 持仓表格 */}
      {data && items.length > 0 && (
        <div className="panel ink-rise">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-rule text-ash text-xs">
                <th className="text-left py-3 px-4 font-normal">代码 / 名称</th>
                <th className="text-right py-3 px-4 font-normal">持仓 / 可卖</th>
                <th className="text-right py-3 px-4 font-normal">成本价</th>
                <th className="text-right py-3 px-4 font-normal">现价</th>
                <th className="text-right py-3 px-4 font-normal">浮动盈亏</th>
                <th className="text-right py-3 px-4 font-normal">盈亏%</th>
                <th className="text-left py-3 px-4 font-normal">信息差信号</th>
                <th className="py-3 px-4"></th>
              </tr>
            </thead>
            <tbody>
              {items.map((it) => {
                const al = alertMap[it.symbol];
                return (
                  <tr key={it.symbol} className="border-b border-rule/40 hover:bg-paper/60">
                    <td className="py-3 px-4">
                      <div className="font-serif font-semibold text-ink">{it.name || '—'}</div>
                      <div className="font-mono text-xs text-ash">{it.symbol}</div>
                    </td>
                    <td className="py-3 px-4 text-right font-mono">
                      <div className="text-ink">{fmtVol(it.volume)}</div>
                      <div className="text-ash text-xs">
                        可卖 {fmtVol(it.can_sell)}
                      </div>
                    </td>
                    <td className="py-3 px-4 text-right font-mono text-graphite">
                      {it.cost !== null ? '¥' + fmt(it.cost) : '—'}
                    </td>
                    <td className="py-3 px-4 text-right font-mono text-ink">
                      {it.current_price !== null ? '¥' + fmt(it.current_price) : '—'}
                    </td>
                    <td className={`py-3 px-4 text-right font-mono font-semibold ${pnlClass(it.pnl)}`}>
                      {it.pnl !== null ? pnlSign(it.pnl) + '¥' + fmt(it.pnl) : '—'}
                    </td>
                    <td className={`py-3 px-4 text-right font-mono font-semibold ${pnlClass(it.pnl_pct)}`}>
                      {it.pnl_pct !== null ? pnlSign(it.pnl_pct) + fmt(it.pnl_pct) + '%' : '—'}
                    </td>
                    <td className="py-3 px-4">
                      <AlertBadge alert={al} />
                    </td>
                    <td className="py-3 px-4 text-right">
                      <button
                        onClick={() => onPick && onPick(it.symbol)}
                        className="btn-ghost text-xs"
                        title="去诊股"
                      >
                        诊股
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {/* 今日委托/成交流水（可折叠） */}
      {showOrders && (
        <div className="panel ink-rise mt-4">
          <div className="flex items-baseline justify-between border-b border-rule px-4 py-3">
            <div className="flex items-baseline gap-3">
              <span className="font-serif font-semibold text-ink">今日委托</span>
              <span className="font-mono text-xs text-ash">
                {orders?.total ?? 0} 条
                {orders?.synced_at ? ` · 同步于 ${orders.synced_at}` : ''}
              </span>
            </div>
            <button
              onClick={loadOrders}
              disabled={ordersLoading}
              className="btn-ghost text-xs"
            >
              {ordersLoading ? '加载中…' : '刷新'}
            </button>
          </div>
          {ordersLoading && !orders ? (
            <div className="p-8 text-center text-ash text-sm">加载中…</div>
          ) : orders && orders.items && orders.items.length > 0 ? (
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-rule text-ash text-xs">
                  <th className="text-left py-2 px-4 font-normal">时间</th>
                  <th className="text-left py-2 px-4 font-normal">代码 / 名称</th>
                  <th className="text-center py-2 px-4 font-normal">方向</th>
                  <th className="text-right py-2 px-4 font-normal">委托价</th>
                  <th className="text-right py-2 px-4 font-normal">委托 / 成交</th>
                  <th className="text-center py-2 px-4 font-normal">状态</th>
                </tr>
              </thead>
              <tbody>
                {orders.items.map((o, i) => (
                  <tr key={(o.order_id || '') + i} className="border-b border-rule/40 hover:bg-paper/60">
                    <td className="py-2 px-4 font-mono text-xs text-graphite">{o.time || '—'}</td>
                    <td className="py-2 px-4">
                      <div className="font-serif text-ink">{o.name || '—'}</div>
                      <div className="font-mono text-xs text-ash">{o.symbol}</div>
                    </td>
                    <td className="py-2 px-4 text-center">
                      <span className={`text-xs font-mono px-2 py-0.5 ${
                        o.side === 'buy' ? 'sig-up' : o.side === 'sell' ? 'sig-down' : 'text-ash'
                      }`}>
                        {o.side === 'buy' ? '买入' : o.side === 'sell' ? '卖出' : '—'}
                      </span>
                    </td>
                    <td className="py-2 px-4 text-right font-mono text-graphite">
                      {o.price !== null ? '¥' + fmt(o.price) : '—'}
                    </td>
                    <td className="py-2 px-4 text-right font-mono text-xs">
                      <div className="text-ink">{fmtVol(o.volume)}</div>
                      <div className="text-ash">成交 {fmtVol(o.filled_volume)}</div>
                    </td>
                    <td className="py-2 px-4 text-center font-mono text-xs text-graphite">
                      {o.status || '—'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : (
            <div className="p-8 text-center text-ash text-sm">
              暂无委托记录
              <div className="text-xs text-ash mt-2">
                提示：使用「下载同步助手」自动同步可获取完整委托流水
              </div>
            </div>
          )}
        </div>
      )}

      {/* 空态 */}
      {data && items.length === 0 && !error && (
        <div className="panel p-16 text-center ink-rise">
          <p className="headline text-2xl text-graphite mb-3">尚无持仓</p>
          <p className="text-sm text-ash mb-4 leading-relaxed">
            推荐：点击右上角 <span className="text-tea font-mono">↓ 下载同步助手</span>，
            下载小软件双击运行，自动读取同花顺持仓/委托/资金并上传。
          </p>
          <div className="font-mono text-xs text-ash text-left max-w-md mx-auto bg-paper border border-rule p-3 leading-relaxed mb-3">
            <div className="text-graphite mb-1 font-semibold">方式一：同步助手（同花顺专用，全自动）</div>
            <div className="text-graphite mb-1">1. 点「↓ 下载同步助手」下载 exe</div>
            <div className="text-graphite mb-1">2. 确保同花顺下单客户端已登录</div>
            <div className="text-tea mt-1">3. 双击运行 exe → 自动读取并上传</div>
          </div>
          <div className="font-mono text-xs text-ash text-left max-w-md mx-auto bg-paper border border-rule p-3 leading-relaxed">
            <div className="text-graphite mb-1 font-semibold">方式二：手动上传（钱龙/同花顺通用）</div>
            <div className="text-graphite mb-1">1. 钱龙经典版：报价 → 持仓查询 → 导出 .xls</div>
            <div className="text-graphite mb-1">   同花顺：持仓页 → 右键 → 导出 CSV</div>
            <div className="text-graphite mb-1">2. 支持格式：.xls（钱龙）/ .xlsx / .csv</div>
            <div className="text-tea mt-2">3. 回到本页 → 点「上传持仓」→ 选择文件</div>
          </div>
        </div>
      )}

      {/* 初始加载 */}
      {!data && !error && (
        <div className="panel p-12 text-center text-ash">加载中…</div>
      )}

      {data && items.length > 0 && (
        <p className="text-xs text-ash mt-3 font-mono">
          提示：点击「信息差扫描」检测持仓中龙虎榜异动/限售解禁信号。点击"诊股"跳转诊股页查看技术面/AI 研判。
        </p>
      )}
    </section>
  );
}

/**
 * 单只持仓的信息差预警徽章
 * - 未扫描：显示 "—"
 * - 已扫描但无命中：显示 "正常"（灰）
 * - 命中：显示风险徽章 + 卖出概率 + 信号列表
 */
function AlertBadge({ alert }) {
  if (!alert) {
    // 未扫描
    return <span className="text-ash text-xs font-mono">—</span>;
  }
  if ((!alert.lhb_hits || alert.lhb_hits.length === 0) &&
      (!alert.restricted_hits || alert.restricted_hits.length === 0)) {
    return <span className="text-xs font-mono sig-down">正常</span>;
  }

  const level = alert.risk_level || 'normal';
  const prob = alert.sell_probability ?? 50;
  const signals = alert.signals || [];

  return (
    <div className="flex flex-col gap-1 min-w-[180px]">
      <div className="flex items-center gap-2 flex-wrap">
        <span className={`text-xs px-2 py-0.5 font-mono ${riskBadgeClass(level)}`}>
          {riskLabel(level)}
        </span>
        <span className={`text-xs font-mono font-bold ${probClass(prob)}`}>
          卖出概率 {prob}%
        </span>
      </div>
      {signals.length > 0 && (
        <div className="flex flex-col gap-0.5">
          {signals.map((s, i) => (
            <span key={i} className="text-xs text-graphite font-mono leading-snug">
              · {s}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

/**
 * 持仓调仓建议卡片（功能 B）
 * 展示 AI 给出的 hold/reduce/clear + reasoning + 替代标的
 */
const ACTION_CLS = {
  hold: 'bg-sig-up',
  reduce: 'bg-sig-flat',
  clear: 'bg-sig-down',
};
const ACTION_TEXT = {
  hold: '持有',
  reduce: '减仓',
  clear: '清仓',
};

function AdviceCard({ item, onPick }) {
  // 出错的卡片
  if (item.error) {
    return (
      <div className="border border-rule p-4 bg-paper/60">
        <div className="flex items-baseline justify-between mb-2">
          <div>
            <span className="font-serif font-semibold text-ink">{item.name || '—'}</span>
            <span className="ml-2 font-mono text-xs text-ash">{item.symbol}</span>
          </div>
          <span className="text-xs text-sig-up font-mono">⚠ 失败</span>
        </div>
        <div className="text-xs text-graphite">{item.error}</div>
      </div>
    );
  }

  const action = item.action || 'hold';
  const cls = ACTION_CLS[action] || 'bg-sig-flat';
  const txt = ACTION_TEXT[action] || '持有';

  return (
    <div className={`border border-rule p-4 ${action === 'hold' ? '' : 'bg-sig-up/3'}`}>
      {/* 头部：名称 + 持仓信息 + action 徽章 */}
      <div className="flex items-start justify-between flex-wrap gap-3 mb-3">
        <div>
          <div className="flex items-baseline gap-2">
            <span className="font-serif font-semibold text-ink text-lg">{item.name || '—'}</span>
            <span className="font-mono text-xs text-ash">{item.symbol}</span>
          </div>
          <div className="flex gap-3 mt-1 text-xs font-mono text-graphite flex-wrap">
            <span>持仓 {item.volume?.toLocaleString() || '—'} 股</span>
            <span>成本 ¥{item.cost?.toFixed(2) || '—'}</span>
            <span>现价 ¥{item.current_price?.toFixed(2) || '—'}</span>
            <span className={(item.pnl ?? -1) >= 0 ? 'sig-up' : 'sig-down'}>
              盈亏 {item.pnl != null && item.pnl >= 0 ? '+' : ''}¥{item.pnl?.toFixed(2) ?? '—'}
              （{item.pnl_pct != null && item.pnl_pct >= 0 ? '+' : ''}{item.pnl_pct?.toFixed(2) ?? '—'}%）
            </span>
            <span className="text-ash">占比 {item.weight_pct}%</span>
            {item.target_weight_pct != null && (
              <span className="text-tea">目标 → {item.target_weight_pct}%</span>
            )}
          </div>
        </div>
        <div className={`${cls} px-4 py-2 text-right`}>
          <div className="font-mono text-xs opacity-80">{action.toUpperCase()}</div>
          <div className="font-serif font-semibold text-ink">{txt}</div>
          {action === 'reduce' && item.reduce_pct > 0 && (
            <div className="font-mono text-xs text-ink mt-0.5">建议减 {item.reduce_pct}%</div>
          )}
        </div>
      </div>

      {/* 上下文快照 */}
      {item.fallback && (
        <div className="mb-3 border border-rule bg-paper px-3 py-2 text-xs text-sig-flat font-mono">
          ⚠ AI 模型暂不可用，当前为系统规则降级建议（基于技术面/盈亏/趋势）
        </div>
      )}
      {item.context_snapshot && (
        <div className="flex gap-2 text-xs font-mono text-ash mb-3 flex-wrap">
          <span>{item.context_snapshot.trend}</span>
          <span>·</span>
          <span>技术 {item.context_snapshot.tech_score ?? '—'}</span>
          {item.context_snapshot.news_score != null && (
            <>
              <span>·</span>
              <span>新闻 {item.context_snapshot.news_score}</span>
            </>
          )}
          {item.context_snapshot.fund_grade && (
            <>
              <span>·</span>
              <span>基本面 {item.context_snapshot.fund_grade}级</span>
            </>
          )}
          {item.context_snapshot.industry && (
            <>
              <span>·</span>
              <span>{item.context_snapshot.industry}</span>
            </>
          )}
        </div>
      )}

      {/* AI 分析 */}
      <p className="text-sm text-graphite leading-relaxed mb-3 whitespace-pre-wrap">
        {item.reasoning}
      </p>

      {/* 目标价 / 止损（upside/downside 为调仓建议专有字段，深度评估结果可能缺失） */}
      <div className="flex gap-4 text-xs font-mono mb-3 flex-wrap">
        <span className="text-ash">
          目标价 <span className="sig-up font-semibold">¥{item.target_price ?? '—'}</span>
          {item.upside_pct != null && (
            <span className="ml-1 text-ash">（+{item.upside_pct}%）</span>
          )}
        </span>
        <span className="text-ash">
          止损 <span className="sig-down font-semibold">¥{item.stop_loss ?? '—'}</span>
          {item.downside_pct != null && (
            <span className="ml-1 text-ash">（{item.downside_pct}%）</span>
          )}
        </span>
        {item.confidence != null && <span className="text-ash">置信度 {item.confidence}%</span>}
      </div>

      {/* 风险 / 催化剂 */}
      {(item.risk_factors?.length > 0 || item.catalysts?.length > 0) && (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3 mb-3">
          {item.risk_factors?.length > 0 && (
            <div>
              <div className="text-xs text-sig-down font-mono mb-1">⚠ 风险</div>
              <ul className="text-xs text-graphite space-y-0.5">
                {item.risk_factors.map((r, i) => <li key={i}>· {r}</li>)}
              </ul>
            </div>
          )}
          {item.catalysts?.length > 0 && (
            <div>
              <div className="text-xs text-sig-up font-mono mb-1">↑ 催化剂</div>
              <ul className="text-xs text-graphite space-y-0.5">
                {item.catalysts.map((c, i) => <li key={i}>· {c}</li>)}
              </ul>
            </div>
          )}
        </div>
      )}

      {/* 行业替代标的 */}
      {item.alternatives?.length > 0 && (
        <div className="border-t border-rule pt-3 mb-3">
          <div className="text-xs text-tea font-mono mb-2">同行业可替代标的</div>
          <div className="flex flex-wrap gap-2">
            {item.alternatives.map((a, i) => (
              <button
                key={i}
                onClick={() => onPick?.(a.symbol)}
                className="text-xs border border-tea/40 bg-paper px-2 py-1 hover:border-tea transition-colors text-left"
                title={a.reason}
              >
                <span className="font-mono text-tea">{a.symbol}</span>
                <span className="ml-1 text-ink">{a.name}</span>
                {a.reason && (
                  <div className="text-ash text-xs mt-0.5">{a.reason}</div>
                )}
              </button>
            ))}
          </div>
        </div>
      )}

      {/* 操作建议 */}
      {item.action_advice && (
        <div className="text-sm text-ink font-serif border-l-2 border-l-tea pl-3">
          → {item.action_advice}
        </div>
      )}

      {/* 跳诊股 */}
      <div className="mt-3 text-right">
        <button
          onClick={() => onPick?.(item.symbol)}
          className="text-tea hover:underline text-xs"
        >
          详细诊股 →
        </button>
      </div>
    </div>
  );
}
