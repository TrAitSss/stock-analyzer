'use client';

import ReactECharts from 'echarts-for-react';

export default function KLineChart({ kline, trades }) {
  if (!kline || kline.length === 0) {
    return <div className="text-gray-500 text-center py-12">暂无K线数据</div>;
  }

  const dates = kline.map(k => k.date);
  const ohlc = kline.map(k => [k.open, k.close, k.low, k.high]);
  const volumes = kline.map(k => k.volume);

  // 均线
  const maShort = kline.map(k => k.ma_short ?? null);
  const maLong = kline.map(k => k.ma_long ?? null);

  // 买卖标记
  const buyPoints = trades.filter(t => t.action === 'buy').map(t => {
    const idx = dates.indexOf(t.date);
    return idx >= 0 ? [idx, t.price] : null;
  }).filter(Boolean);

  const sellPoints = trades.filter(t => t.action === 'sell').map(t => {
    const idx = dates.indexOf(t.date);
    return idx >= 0 ? [idx, t.price] : null;
  }).filter(Boolean);

  const option = {
    backgroundColor: '#1e293b',
    legend: { top: 5, textStyle: { color: '#94a3b8' } },
    tooltip: { trigger: 'axis', axisPointer: { type: 'cross' } },
    axisPointer: { link: [{ xAxisIndex: 'all' }] },
    grid: [
      { left: '8%', right: '4%', top: 40, height: '55%' },
      { left: '8%', right: '4%', top: '72%', height: '18%' },
    ],
    xAxis: [
      { type: 'category', data: dates, scale: true, boundaryGap: false,
        axisLine: { lineStyle: { color: '#475569' } },
        axisLabel: { color: '#64748b', fontSize: 10 } },
      { type: 'category', gridIndex: 1, data: dates, scale: true,
        axisLabel: { show: false } },
    ],
    yAxis: [
      { scale: true, splitLine: { lineStyle: { color: '#334155' } },
        axisLabel: { color: '#64748b' } },
      { gridIndex: 1, splitLine: { show: false },
        axisLabel: { color: '#64748b' } },
    ],
    dataZoom: [
      { type: 'inside', xAxisIndex: [0, 1], start: 60, end: 100 },
      { show: true, type: 'slider', xAxisIndex: [0, 1], top: '93%',
        start: 60, end: 100, textStyle: { color: '#64748b' } },
    ],
    series: [
      {
        name: 'K线', type: 'candlestick', data: ohlc,
        itemStyle: {
          color: '#ef4444', color0: '#22c55e',
          borderColor: '#ef4444', borderColor0: '#22c55e',
        },
        markPoint: {
          symbol: 'triangle', symbolSize: 12,
          data: [
            ...buyPoints.map(p => ({
              coord: p, itemStyle: { color: '#f59e0b' },
              symbolRotate: 0, symbolOffset: [0, 15],
            })),
            ...sellPoints.map(p => ({
              coord: p, itemStyle: { color: '#ec4899' },
              symbolRotate: 180, symbolOffset: [0, -15],
            })),
          ],
        },
      },
      { name: 'MA短', type: 'line', data: maShort, smooth: true,
        lineStyle: { width: 1, color: '#fbbf24' }, symbol: 'none' },
      { name: 'MA长', type: 'line', data: maLong, smooth: true,
        lineStyle: { width: 1, color: '#3b82f6' }, symbol: 'none' },
      {
        name: '成交量', type: 'bar', xAxisIndex: 1, yAxisIndex: 1, data: volumes,
        itemStyle: { color: '#475569' },
      },
    ],
  };

  return <ReactECharts option={option} style={{ height: '520px' }} />;
}
