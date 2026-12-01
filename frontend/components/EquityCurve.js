'use client';

import ReactECharts from 'echarts-for-react';

export default function EquityCurve({ equityCurve, initialCapital }) {
  if (!equityCurve || equityCurve.length === 0) {
    return <div className="text-gray-500 text-center py-12">暂无资金曲线</div>;
  }

  const dates = equityCurve.map(e => e.date);
  const values = equityCurve.map(e => e.equity);
  const baseline = dates.map(() => initialCapital || values[0]);

  // 最大回撤线
  let peak = values[0];
  const drawdown = values.map(v => {
    peak = Math.max(peak, v);
    return peak;
  });

  const option = {
    backgroundColor: '#1e293b',
    tooltip: { trigger: 'axis' },
    legend: { top: 5, textStyle: { color: '#94a3b8' } },
    grid: { left: '8%', right: '4%', top: 40, bottom: '15%' },
    xAxis: { type: 'category', data: dates, axisLabel: { color: '#64748b', fontSize: 10 } },
    yAxis: { type: 'value', scale: true, axisLabel: { color: '#64748b' },
      splitLine: { lineStyle: { color: '#334155' } } },
    dataZoom: [{ type: 'inside', start: 0, end: 100 }],
    series: [
      {
        name: '账户净值', type: 'line', data: values, smooth: true,
        lineStyle: { width: 2, color: '#22c55e' }, areaStyle: { opacity: 0.1 },
        symbol: 'none',
      },
      {
        name: '初始资金', type: 'line', data: baseline,
        lineStyle: { width: 1, color: '#64748b', type: 'dashed' }, symbol: 'none',
      },
      {
        name: '历史峰值', type: 'line', data: drawdown,
        lineStyle: { width: 1, color: '#475569' }, symbol: 'none',
      },
    ],
  };

  return <ReactECharts option={option} style={{ height: '280px' }} />;
}
