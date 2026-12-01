/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{js,jsx}'],
  theme: {
    extend: {
      colors: {
        paper: '#f5f1e8',       /* 暖纸白底 */
        ink: '#1a1814',          /* 深墨黑 - 正文 */
        graphite: '#4a4640',     /* 次级文字 */
        ash: '#8a8378',          /* 三级文字/分隔 */
        rule: '#d8d1c0',         /* hairline 分隔线 */
        tea: '#0e5e54',          /* 深茶绿 - 唯一饱和强调色 */
        signal: {
          up: '#b8341f',          /* 深朱红 - 涨/买入（A股红涨绿跌） */
          down: '#0e5e54',        /* 深茶绿 - 跌/卖出 */
          flat: '#a07a3a',        /* 暗金 - 观望 */
        },
        panel: '#fbf7ec',        /* 卡片底色，比纸白稍亮 */
      },
      fontFamily: {
        serif: ['"Noto Serif SC"', 'Georgia', 'serif'],
        sans: ['"Noto Sans SC"', 'system-ui', 'sans-serif'],
        mono: ['"JetBrains Mono"', '"SF Mono"', 'Menlo', 'monospace'],
      },
    },
  },
  plugins: [],
};
