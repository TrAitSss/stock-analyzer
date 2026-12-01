'use client';

export default function MetricsPanel({ metrics }) {
  if (!metrics) return null;

  const cards = [
    { label: '总收益', value: metrics.total_return, color: 'text-green-400' },
    { label: '年化收益', value: metrics.annualized_return, color: 'text-sky-400' },
    { label: '最大回撤', value: metrics.max_drawdown, color: 'text-red-400' },
    { label: '夏普比率', value: metrics.sharpe_ratio, color: 'text-amber-400' },
    { label: '交易次数', value: metrics.total_trades, color: 'text-slate-300' },
    { label: '胜率', value: metrics.win_rate, color: 'text-purple-400' },
    { label: '初始资金', value: `¥${metrics.initial_capital?.toLocaleString()}`, color: 'text-slate-300' },
    { label: '最终净值', value: `¥${metrics.final_equity?.toLocaleString()}`, color: 'text-green-400' },
    { label: '交易成本', value: `¥${metrics.total_cost?.toFixed(0)}`, color: 'text-orange-400' },
    { label: '交易天数', value: metrics.trading_days, color: 'text-slate-300' },
  ];

  return (
    <div className="grid grid-cols-5 gap-3">
      {cards.map((c, i) => (
        <div key={i} className="bg-slate-800 rounded-lg p-3 text-center">
          <div className="text-xs text-slate-400 mb-1">{c.label}</div>
          <div className={`text-lg font-bold ${c.color}`}>{c.value}</div>
        </div>
      ))}
    </div>
  );
}
