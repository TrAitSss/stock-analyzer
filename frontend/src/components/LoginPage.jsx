import { useState } from 'react';
import { useAuth } from '../auth';

/**
 * 登录页 —— 无注册。
 * httpOnly Cookie 鉴权，登录成功由 AuthProvider 设置 user，App 自动切走本页。
 */
export default function LoginPage() {
  const { login } = useAuth();
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [submitting, setSubmitting] = useState(false);

  const handleSubmit = async (e) => {
    e.preventDefault();
    setError('');
    if (!username.trim() || !password) {
      setError('请输入用户名和密码');
      return;
    }
    setSubmitting(true);
    const res = await login(username.trim(), password);
    setSubmitting(false);
    if (!res.ok) {
      setError(res.error || '登录失败');
    }
    // 成功：AuthProvider 设置 user → App 重渲染离开本页
  };

  return (
    <div className="min-h-screen flex items-center justify-center px-5 py-10">
      <div className="w-full max-w-sm">
        <div className="panel p-8 ink-rise">
          <h1 className="headline text-4xl text-ink">盘面</h1>
          <p className="text-sm text-graphite mt-1 font-sans tracking-wide">
            A股智能分析 · 家人版
          </p>
          <div className="border-t border-rule my-5" />

          <form onSubmit={handleSubmit} className="space-y-4">
            <div>
              <label className="block text-ash text-xs font-mono mb-1">用户名</label>
              <input
                type="text"
                value={username}
                onChange={e => setUsername(e.target.value)}
                autoComplete="username"
                className="w-full font-mono text-sm"
                disabled={submitting}
              />
            </div>
            <div>
              <label className="block text-ash text-xs font-mono mb-1">密码</label>
              <input
                type="password"
                value={password}
                onChange={e => setPassword(e.target.value)}
                autoComplete="current-password"
                className="w-full font-mono text-sm"
                disabled={submitting}
              />
            </div>

            {error && (
              <div className="text-sig-up text-sm">{error}</div>
            )}

            <button
              type="submit"
              disabled={submitting}
              className="btn-primary w-full text-sm"
            >
              {submitting ? '登录中…' : '登录'}
            </button>
          </form>
        </div>

        <p className="text-center text-xs text-ash font-mono mt-4">
          投资有风险 · 仅供家人参考
        </p>
      </div>
    </div>
  );
}
