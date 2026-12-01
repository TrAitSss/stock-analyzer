import { useState } from 'react';
import ReactECharts from 'echarts-for-react';

export default function RiskDashboard() {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  const fetchRisk = async () => {
    setLoading(true);
    setError('');
    try {
      const res = await fetch('/api/risk/dashboard');
      const d = await res.json();
      if (d.error) {
        setError(d.error);
      } else {
        setData(d);
      }
    } catch (e) {
      setError('请求失败: ' + e.message);
    }
    setLoading(false);
  };

  const gaugeOption = data ? {
    backgroundColor: 'transparent',
    series: [{
      type: 'gauge',
      min: 0,
      max: 100,
      splitNumber: 4,
      axisLine: {
        lineStyle: {
          width: 16,
          color: [
            [0.3, '#b8341f'],
            [0.5, '#a07a3a'],
            [0.7, '#4a4640'],
            [1, '#0e5e54'],
          ],
        },
      },
      pointer: { width: 4, length: '70%', itemStyle: { color: '#1a1814' } },
      axisTick: { distance: -16, length: 5, lineStyle: { color: '#f5f1e8' } },
      splitLine: { distance: -16, length: 15, lineStyle: { color: '#f5f1e8', width: 2 } },
      axisLabel: { color: '#8a8378', distance: 8, fontSize: 10 },
      detail: {
        valueAnimation: true,
        formatter: '{value}',
        color: '#1a1814',
        fontSize: 28,
        offsetCenter: [0, '40%'],
        fontFamily: '"JetBrains Mono", monospace',
      },
      title: {
        offsetCenter: [0, '70%'],
        fontSize: 14,
        color: '#4a4640',
      },
      data: [{ value: data.risk_score, name: data.risk_text }],
    }],
  } : null;

  const riskClsMap = {
    green: 'bg-sig-down',
    yellow: 'bg-sig-flat',
    orange: 'bg-sig-up',
    red: 'bg-sig-up',
  };

  return (
    <section className="max-w-3xl">
      <div className="flex items-baseline justify-between mb-4 border-b border-rule pb-2">
        <h2 className="headline text-2xl text-ink">盘面风险</h2>
        <button onClick={fetchRisk} disabled={loading} className="btn-primary text-sm">
          {loading ? '分析中' : data ? '刷新' : '查看'}
        </button>
      </div>

      {error && <div className="panel p-4 text-sig-up mb-4">{error}</div>}

      {loading && (
        <div className="panel p-12 text-center">
          <div className="text-sig-flat font-serif">正在分析大盘环境...</div>
        </div>
      )}

      {data && !loading && (
        <div className="space-y-4 ink-rise">
          {/* 风险等级大卡 */}
          <div className={`${riskClsMap[data.risk_color]} p-6`}>
            <div className="font-mono text-xs opacity-80 mb-2">
              {data.index} · {data.date}
            </div>
            <div className="headline text-5xl mb-3">{data.risk_text}</div>
            <div className="flex items-baseline gap-4 flex-wrap font-mono">
              <div>
                <span className="text-xs opacity-70">风险评分</span>
                <span className="text-2xl font-bold ml-2">{data.risk_score}</span>
                <span className="text-xs opacity-70">/100</span>
              </div>
              <div>
                <span className="text-xs opacity-70">收盘</span>
                <span className="ml-2">{data.close}</span>
              </div>
            </div>
            <div className="text-sm mt-3 opacity-90">{data.action}</div>
          </div>

          {/* 总结 */}
          <div className="panel p-5">
            <p className="text-graphite leading-relaxed">{data.summary}</p>
          </div>

          {/* 仪表盘 + 指标 */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            {gaugeOption && (
              <div className="panel p-4">
                <h3 className="font-serif font-semibold text-graphite mb-2 text-sm">风险温度计</h3>
                <ReactECharts option={gaugeOption} style={{ height: '240px' }} />
              </div>
            )}
            <div className="panel p-4">
              <h3 className="font-serif font-semibold text-graphite mb-3 text-sm">市场指标</h3>
              <div className="space-y-2">
                {data.indicators.map((ind, i) => (
                  <div key={i} className="flex items-center justify-between border-b border-rule/30 pb-1.5">
                    <span className="text-graphite text-sm">{ind.name}</span>
                    <span className={`font-mono text-sm font-semibold ${ind.good ? 'sig-down' : 'sig-up'}`}>
                      {ind.value}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          </div>

          {/* 均线详情 */}
          <div className="panel p-5">
            <h3 className="font-serif font-semibold text-ink mb-3">均线系统</h3>
            <div className="grid grid-cols-5 gap-2 text-center text-sm">
              {['ma5', 'ma20', 'ma60', 'ma120', 'ma250'].map(k => (
                <div key={k} className="border border-rule p-2">
                  <div className="text-ash text-xs font-mono uppercase">{k}</div>
                  <div className="font-mono text-ink font-semibold">{data.ma[k] || '—'}</div>
                </div>
              ))}
            </div>
            <div className="mt-3 grid grid-cols-3 gap-3 text-sm">
              <div className="border border-rule p-2 text-center">
                <div className="text-ash text-xs">5日涨跌</div>
                <div className={`font-mono font-semibold ${data.pct_change['5d'] >= 0 ? 'sig-up' : 'sig-down'}`}>
                  {data.pct_change['5d']}%
                </div>
              </div>
              <div className="border border-rule p-2 text-center">
                <div className="text-ash text-xs">20日涨跌</div>
                <div className={`font-mono font-semibold ${data.pct_change['20d'] >= 0 ? 'sig-up' : 'sig-down'}`}>
                  {data.pct_change['20d']}%
                </div>
              </div>
              <div className="border border-rule p-2 text-center">
                <div className="text-ash text-xs">60日涨跌</div>
                <div className={`font-mono font-semibold ${data.pct_change['60d'] >= 0 ? 'sig-up' : 'sig-down'}`}>
                  {data.pct_change['60d']}%
                </div>
              </div>
            </div>
          </div>
        </div>
      )}

      {!data && !loading && !error && (
        <div className="panel p-16 text-center">
          <p className="headline text-2xl text-graphite mb-2">市场风险仪表盘</p>
          <p className="text-sm text-ash">分析上证指数趋势、波动率、均线位置</p>
        </div>
      )}
    </section>
  );
}
