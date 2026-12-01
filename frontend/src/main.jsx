import React from 'react';
import ReactDOM from 'react-dom/client';
import './index.css';
import App from './App';
import { AuthProvider } from './auth';

// 全局 fetch 包装：
//  - 所有请求带 cookie（credentials:'include'）
//  - /api/* 返回 401 时派发 'auth:unauthorized' → AuthProvider 置空 user
//  - 豁免 /api/auth/login：其 401 由登录页自己处理，不触发全局登出跳转
//  - 非 2xx 的 JSON 响应把 FastAPI 的 {detail} 统一注入成 {error} 字段，
//    让各页面已有的 `if (d.error)` 检查生效，避免 422/500 被当成功数据导致白屏
//    （2026-09-01 修复：原实现把 error 注入到 r.clone() 解析出的副本对象上随即丢弃，
//     调用方 res.json() 重新解析原始流，永远看不到 error —— 注入从未生效）
const _origFetch = window.fetch;
window.fetch = async (input, init) => {
  const url = typeof input === 'string' ? input : (input?.url || '');
  // 统一取 pathname 判断（Request 对象的 url 是绝对地址，startsWith('/api/') 匹配不到 —— review r1 f8）
  const path = url ? new URL(url, location.origin).pathname : '';
  const merged = { credentials: 'include', ...(init || {}) };
  const r = await _origFetch(input, merged);
  if (path.startsWith('/api/') && !path.startsWith('/api/auth/login') && !r.ok) {
    if (r.status === 401) window.dispatchEvent(new CustomEvent('auth:unauthorized'));
    try {
      const body = await r.clone().json();
      if (body && typeof body === 'object' && !('error' in body)) {
        const msg = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail ?? '');
        return new Response(JSON.stringify({ ...body, error: msg || `请求失败 ${r.status}` }), {
          status: r.status,
          // 只设 content-type（沿用原 headers 会带上旧 body 的 content-length —— review r1 f8）
          headers: { 'Content-Type': 'application/json' },
        });
      }
    } catch { /* 非 JSON 响应（网关 HTML 等）原样返回 */ }
  }
  return r;
};

ReactDOM.createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <AuthProvider>
      <App />
    </AuthProvider>
  </React.StrictMode>
);
