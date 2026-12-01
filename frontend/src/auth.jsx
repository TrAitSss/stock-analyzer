import { createContext, useContext, useState, useEffect, useCallback } from 'react';

const AuthContext = createContext(null);

/**
 * 鉴权上下文 —— 基于 httpOnly Cookie。
 * - mount 时 GET /api/auth/me 探测登录态
 * - login 成功后再 GET /api/auth/me 拿完整字段（含 sync_token / created_at）
 * - 监听全局 'auth:unauthorized' 事件（fetch 包装器在 /api/* 401 时派发）→ 置空 user
 */
export function AuthProvider({ children }) {
  const [user, setUser] = useState(null);
  const [loading, setLoading] = useState(true);

  // mount: 探测当前登录态
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const r = await fetch('/api/auth/me');
        if (r.ok) {
          const d = await r.json();
          if (!cancelled) setUser(d);
        } else {
          if (!cancelled) setUser(null);
        }
      } catch (e) {
        if (!cancelled) setUser(null);
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => { cancelled = true; };
  }, []);

  // 401 全局兜底：fetch 包装器派发的 'auth:unauthorized' → 登出
  useEffect(() => {
    const handler = () => setUser(null);
    window.addEventListener('auth:unauthorized', handler);
    return () => window.removeEventListener('auth:unauthorized', handler);
  }, []);

  const login = useCallback(async (username, password) => {
    try {
      const r = await fetch('/api/auth/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username, password }),
      });
      if (r.ok) {
        // 登录成功后再拉一次 /me 拿完整字段（login 返回的 user 不含 sync_token/created_at）
        try {
          const me = await fetch('/api/auth/me');
          if (me.ok) {
            setUser(await me.json());
          } else {
            const d = await r.json();
            setUser(d.user);
          }
        } catch (e) {
          const d = await r.json();
          setUser(d.user);
        }
        return { ok: true };
      }
      // 401 由登录页自己处理（fetch 包装器已豁免 /api/auth/login 的 unauthorized 派发）
      let detail = '用户名或密码错误';
      if (r.status === 429) {
        // login 限流 8/minute 触发：slowapi 返回 {error}（非 FastAPI 的 {detail}），
        // 不能误报成"用户名或密码错误"让用户继续撞（review r1 f10）
        detail = '尝试过于频繁，请 1 分钟后再试';
      } else {
        try {
          const d = await r.json();
          if (d && d.detail) detail = d.detail;
          else if (d && d.error) detail = d.error;
        } catch (e) { /* ignore */ }
      }
      return { ok: false, error: detail };
    } catch (e) {
      return { ok: false, error: e.message };
    }
  }, []);

  const logout = useCallback(async () => {
    try {
      await fetch('/api/auth/logout', { method: 'POST' });
    } catch (e) {
      // 即便请求失败也清除前端态
    }
    setUser(null);
  }, []);

  // 改密 / 建号 / 重置令牌后刷新当前用户信息
  const refresh = useCallback(async () => {
    try {
      const r = await fetch('/api/auth/me');
      if (r.ok) setUser(await r.json());
    } catch (e) {
      // ignore
    }
  }, []);

  return (
    <AuthContext.Provider value={{ user, loading, login, logout, refresh }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error('useAuth must be used within AuthProvider');
  return ctx;
}
