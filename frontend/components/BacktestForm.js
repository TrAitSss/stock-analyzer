'use client';

import { useState, useEffect } from 'react';

const STRATEGY_PARAMS = {
  ma_cross: [
    { key: 'short', label: '短期均线', default: 5, min: 2, max: 30 },
    { key: 'long', label: '长期均线', default: 20, min: 5, max: 120 },
  ],
  macd: [
    { key: 'fast', label: '快线', default: 12, min: 5, max: 30 },
    { key: 'slow', label: '慢线', default: 26, min: 10, max: 60 },
    { key: 'signal', label: '信号线', default: 9, min: 3, max: 20 },
  ],
  kdj: [
    { key: 'n', label: 'RSV周期', default: 9, min: 3, max: 30 },
    { key: 'm1', label: 'K平滑', default: 3, min: 2, max: 10 },
    { key: 'm2', label: 'D平滑', default: 3, min: 2, max: 10 },
  ],
};

export default function BacktestForm({ onResult, onLoading }) {
  const [symbol, setSymbol] = useState('000001');
  const [strategy, setStrategy] = useState('ma_cross');
  const [startDate, setStartDate] = useState('2023-01-01');
  const [endDate, setEndDate] = useState('2026-08-05');
  const [capital, setCapital] = useState(1000000);
  const [params, setParams] = useState({ short: 5, long: 20 });
  const [strategies, setStrategies] = useState([]);

  useEffect(() => {
    fetch('/api/strategies')
      .then(r => r.json())
      .then(d => setStrategies(d.strategies || []))
      .catch(() => {});
  }, []);

  const onStrategyChange = (name) => {
    setStrategy(name);
    const defs = STRATEGY_PARAMS[name] || [];
    const newParams = {};
    defs.forEach(p => { newParams[p.key] = p.default; });
    setParams(newParams);
  };

  const runBacktest = async () => {
    onLoading(true);
    try {
      const res = await fetch('/api/backtest', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          symbol, strategy, start: startDate, end: endDate,
          initial_capital: Number(capital), params,
        }),
      });
      const data = await res.json();
      onResult(data);
    } catch (e) {
      alert('回测请求失败: ' + e.message);
    }
    onLoading(false);
  };

  const currentParams = STRATEGY_PARAMS[strategy] || [];

  return (
    <div className="bg-slate-800 rounded-lg p-5 space-y-4">
      <h2 className="text-lg font-bold text-sky-300">回测配置</h2>

      <div className="grid grid-cols-2 gap-3">
        <div>
          <label className="block text-sm text-slate-400 mb-1">股票代码</label>
          <input value={symbol} onChange={e => setSymbol(e.target.value)}
            placeholder="如 000001 / 600519"
            className="w-full px-3 py-2 rounded bg-slate-100 text-slate-900 text-sm" />
        </div>
        <div>
          <label className="block text-sm text-slate-400 mb-1">策略</label>
          <select value={strategy} onChange={e => onStrategyChange(e.target.value)}
            className="w-full px-3 py-2 rounded bg-slate-100 text-slate-900 text-sm">
            {strategies.map(s => (
              <option key={s.name} value={s.name}>{s.display_name}</option>
            ))}
          </select>
        </div>
        <div>
          <label className="block text-sm text-slate-400 mb-1">起始日期</label>
          <input type="date" value={startDate} onChange={e => setStartDate(e.target.value)}
            className="w-full px-3 py-2 rounded bg-slate-100 text-slate-900 text-sm" />
        </div>
        <div>
          <label className="block text-sm text-slate-400 mb-1">结束日期</label>
          <input type="date" value={endDate} onChange={e => setEndDate(e.target.value)}
            className="w-full px-3 py-2 rounded bg-slate-100 text-slate-900 text-sm" />
        </div>
        <div className="col-span-2">
          <label className="block text-sm text-slate-400 mb-1">初始资金（元）</label>
          <input type="number" value={capital} onChange={e => setCapital(e.target.value)}
            className="w-full px-3 py-2 rounded bg-slate-100 text-slate-900 text-sm" />
        </div>
      </div>

      {currentParams.length > 0 && (
        <div>
          <h3 className="text-sm text-slate-400 mb-2">策略参数</h3>
          <div className="grid grid-cols-3 gap-2">
            {currentParams.map(p => (
              <div key={p.key}>
                <label className="block text-xs text-slate-500 mb-1">{p.label}</label>
                <input type="number" value={params[p.key] ?? p.default}
                  min={p.min} max={p.max}
                  onChange={e => setParams({ ...params, [p.key]: Number(e.target.value) })}
                  className="w-full px-2 py-1 rounded bg-slate-100 text-slate-900 text-sm" />
              </div>
            ))}
          </div>
        </div>
      )}

      <button onClick={runBacktest}
        className="w-full py-2.5 bg-sky-600 hover:bg-sky-500 text-white rounded font-semibold transition">
        运行回测
      </button>
    </div>
  );
}
