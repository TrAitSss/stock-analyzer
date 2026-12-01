import { useState, useEffect, useCallback } from 'react';
import { useAuth } from '../auth';

/**
 * 设置 tab —— 多套模型渠道（保存 / 切换 / 测试 / 同步服务器）+ 管理员用户管理
 *
 * 后端端点：
 *   GET    /api/ai/presets                 渠道列表（Key 脱敏）+ 当前生效配置
 *   POST   /api/ai/presets                 新建/更新渠道（Key 加密存储）
 *   DELETE /api/ai/presets/{id}            删除渠道
 *   POST   /api/ai/presets/{id}/activate   一键启用（可同步到 user1）
 *   POST   /api/ai/presets/{id}/test       测试已保存渠道
 *   POST   /api/ai/test-config             测试表单里尚未保存的配置
 *
 * 同步口径：服务器定时任务读取 admin(user1) 的配置；管理员启用渠道时可
 * 勾选「同步到服务器后台」，无需改 .env、无需重启进程。
 */

const PROVIDERS = [
  { key: 'deepseek', label: 'DeepSeek', base: 'https://api.deepseek.com/v1', model: 'deepseek-chat', hint: 'https://platform.deepseek.com/api_keys' },
  { key: 'openai', label: 'OpenAI', base: 'https://api.openai.com/v1', model: 'gpt-4o-mini', hint: 'https://platform.openai.com/api-keys' },
  { key: 'kimi', label: '月之暗面 Kimi', base: 'https://api.moonshot.cn/v1', model: 'moonshot-v1-8k', hint: 'https://platform.moonshot.cn/console/api-keys' },
  { key: 'zhipu', label: '智谱 GLM', base: 'https://open.bigmodel.cn/api/paas/v4', model: 'glm-4-flash', hint: 'https://open.bigmodel.cn/usercenter/apikeys' },
  { key: 'qwen', label: '阿里通义', base: 'https://dashscope.aliyuncs.com/compatible-mode/v1', model: 'qwen-plus', hint: 'https://bailian.console.aliyun.com/' },
  { key: 'siliconflow', label: '硅基流动', base: 'https://api.siliconflow.cn/v1', model: 'deepseek-ai/DeepSeek-V3', hint: 'https://cloud.siliconflow.cn/account/ak' },
  { key: 'sensenova', label: '商汤日日新（Token Plan）', base: 'https://token.sensenova.cn/v1', model: 'sensenova-6.8-flash-lite', hint: 'https://www.sensenova.cn/' },
  { key: 'sensenova-deepseek', label: '商汤 · DeepSeek V4.1', base: 'https://token.sensenova.cn/v1', model: 'deepseek-flash', hint: 'https://platform.sensenova.cn/console/keys' },
  { key: 'sensecore', label: '商汤日日新（大装置）', base: 'https://api.sensenova.cn/compatible-mode/v2', model: 'SenseChat-5', hint: 'https://console.sensecore.cn/aistudio/management/api-key' },
  { key: 'custom', label: '自定义（OpenAI 兼容）', base: '', model: '', hint: '' },
];

const DEFAULT_FORM = {
  id: null,
  name: '',
  provider: 'deepseek',
  base_url: 'https://api.deepseek.com/v1',
  model: 'deepseek-chat',
  api_key: '',
};

function providerLabel(key) {
  return PROVIDERS.find((p) => p.key === key)?.label || key || '自定义';
}

export default function SettingsPage() {
  const { user } = useAuth();
  const isServerAccount = Number(user?.id) === 1;

  const [config, setConfig] = useState(null);
  const [presets, setPresets] = useState([]);
  const [loading, setLoading] = useState(false);
  const [msg, setMsg] = useState('');

  const [form, setForm] = useState({ ...DEFAULT_FORM });
  const [showKey, setShowKey] = useState(false);
  const [saving, setSaving] = useState(false);
  const [testingForm, setTestingForm] = useState(false);
  const [testResult, setTestResult] = useState(null);
  const [cardTest, setCardTest] = useState(null);
  const [busyId, setBusyId] = useState(null);
  const [globalApply, setGlobalApply] = useState(true);

  // —— 用户管理状态（仅 admin） ——
  const [users, setUsers] = useState([]);
  const [usersLoading, setUsersLoading] = useState(false);
  const [userMsg, setUserMsg] = useState('');
  const [newUsername, setNewUsername] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [newIsAdmin, setNewIsAdmin] = useState(false);
  const [creating, setCreating] = useState(false);
  const [revealing, setRevealing] = useState(false);

  const loadPresets = useCallback(async () => {
    setLoading(true);
    try {
      const r = await fetch('/api/ai/presets');
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      const d = await r.json();
      setPresets(d.items || []);
      setConfig(d.config || null);
    } catch (e) {
      setMsg('加载渠道失败: ' + e.message);
    }
    setLoading(false);
  }, []);

  const loadUsers = useCallback(async () => {
    setUsersLoading(true);
    setUserMsg('');
    try {
      const r = await fetch('/api/auth/users');
      if (r.ok) {
        const d = await r.json();
        setUsers(d.items || []);
      } else if (r.status === 403) {
        setUserMsg('无权访问用户列表（需管理员）');
      } else {
        setUserMsg('加载用户列表失败');
      }
    } catch (e) {
      setUserMsg('加载用户列表失败: ' + e.message);
    }
    setUsersLoading(false);
  }, []);

  useEffect(() => { loadPresets(); }, [loadPresets]);
  useEffect(() => {
    if (user?.is_admin) loadUsers();
  }, [user, loadUsers]);

  // ---------- 渠道表单 ----------
  const resetForm = () => {
    setForm({ ...DEFAULT_FORM });
    setTestResult(null);
    setShowKey(false);
  };

  const onProviderChange = (e) => {
    const key = e.target.value;
    const p = PROVIDERS.find((x) => x.key === key) || PROVIDERS[0];
    setForm((f) => ({
      ...f,
      provider: key,
      name: f.id ? f.name : (key === 'custom' ? f.name : p.label),
      base_url: key === 'custom' ? f.base_url : p.base,
      model: key === 'custom' ? f.model : p.model,
    }));
    setTestResult(null);
  };

  const startEdit = (p) => {
    setForm({
      id: p.id,
      name: p.name,
      provider: p.provider,
      base_url: p.base_url,
      model: p.model,
      api_key: '',
    });
    setTestResult(null);
    setShowKey(false);
    document.getElementById('preset-form')?.scrollIntoView({ behavior: 'smooth', block: 'center' });
  };

  const savePreset = async () => {
    if (!form.name.trim()) { setMsg('请填写渠道名'); return; }
    if (!form.base_url.trim()) { setMsg('请填写 Base URL'); return; }
    if (!form.model.trim()) { setMsg('请填写模型名'); return; }
    if (!form.id && !form.api_key.trim()) { setMsg('新建渠道必须填写 API Key'); return; }
    setSaving(true);
    setMsg('');
    try {
      const r = await fetch('/api/ai/presets', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          id: form.id,
          name: form.name.trim(),
          provider: form.provider,
          base_url: form.base_url.trim(),
          model: form.model.trim(),
          api_key: form.api_key.trim(),
        }),
      });
      const d = await r.json().catch(() => ({}));
      if (r.ok && d.ok) {
        setPresets(d.items || []);
        setConfig(d.config || null);
        setMsg(form.id ? '✓ 渠道已更新，生效中则已热同步' : '✓ 渠道已保存');
        resetForm();
      } else {
        setMsg(`✗ ${d.detail || '保存失败'}`);
      }
    } catch (e) {
      setMsg(`✗ ${e.message}`);
    }
    setSaving(false);
  };

  const testForm = async () => {
    if (!form.base_url.trim() || !form.model.trim()) {
      setMsg('请先填写 Base URL 和模型名');
      return;
    }
    setTestingForm(true);
    setTestResult(null);
    try {
      const r = await fetch('/api/ai/test-config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          id: form.id,
          api_key: form.api_key.trim(),
          base_url: form.base_url.trim(),
          model: form.model.trim(),
        }),
      });
      setTestResult(await r.json());
    } catch (e) {
      setTestResult({ ok: false, error: e.message });
    }
    setTestingForm(false);
  };

  // ---------- 渠道卡片操作 ----------
  const testPresetCard = async (p) => {
    setBusyId(p.id);
    setCardTest({ id: p.id, loading: true });
    try {
      const r = await fetch(`/api/ai/presets/${p.id}/test`, { method: 'POST' });
      const d = await r.json();
      setCardTest({ id: p.id, ...d });
    } catch (e) {
      setCardTest({ id: p.id, ok: false, error: e.message });
    }
    setBusyId(null);
  };

  const activatePreset = async (p) => {
    setBusyId(p.id);
    setMsg('');
    try {
      const applyGlobal = Boolean(user?.is_admin && globalApply);
      const r = await fetch(`/api/ai/presets/${p.id}/activate`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ apply_global: applyGlobal }),
      });
      const d = await r.json().catch(() => ({}));
      if (r.ok && d.ok) {
        setPresets(d.items || []);
        setConfig(d.config || null);
        const arenaOk = d.arena && d.arena.ok && !d.arena.skipped;
        const arenaCleared = d.arena && d.arena.cleared;
        const arenaFail = d.arena && d.arena.ok === false && !d.arena.skipped;
        setMsg(
          `✓ 已启用「${p.name}」，立即生效` +
          (d.applied_global ? '，股票后台已同步' : '') +
          (arenaOk ? '，股林大会已同步' : '') +
          (arenaCleared ? '，股林大会已恢复默认渠道' : '') +
          (arenaFail ? `；股林大会同步失败：${d.arena.error || '未知错误'}` : '')
        );
      } else {
        setMsg(`✗ ${d.detail || '启用失败'}`);
      }
    } catch (e) {
      setMsg(`✗ ${e.message}`);
    }
    setBusyId(null);
  };

  const deletePresetCard = async (p) => {
    if (!window.confirm(`确认删除渠道「${p.name}」？当前 Key 不会被清空。`)) return;
    setBusyId(p.id);
    setMsg('');
    try {
      const r = await fetch(`/api/ai/presets/${p.id}`, { method: 'DELETE' });
      const d = await r.json().catch(() => ({}));
      if (r.ok && d.ok) {
        setPresets(d.items || []);
        setConfig(d.config || null);
        if (form.id === p.id) resetForm();
        setMsg(`✓ 已删除「${p.name}」`);
      } else {
        setMsg(`✗ ${d.detail || '删除失败'}`);
      }
    } catch (e) {
      setMsg(`✗ ${e.message}`);
    }
    setBusyId(null);
  };

  // ---------- 用户管理操作 ----------
  const handleResetPassword = async (id, username) => {
    const pwd = window.prompt(`为 ${username} 输入新密码（至少6位）`);
    if (pwd === null) return;
    if (pwd.length < 6) {
      setUserMsg('✗ 密码长度不足6位');
      return;
    }
    try {
      const r = await fetch(`/api/auth/users/${id}/reset-password`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ password: pwd }),
      });
      const d = await r.json().catch(() => ({}));
      if (r.ok) {
        setUserMsg(`✓ 已重置 ${username} 的密码`);
      } else {
        setUserMsg(`✗ ${d.detail || '重置失败'}`);
      }
    } catch (e) {
      setUserMsg(`✗ ${e.message}`);
    }
  };

  const handleResetToken = async (id, username) => {
    if (!window.confirm(`确认重置 ${username} 的同步令牌？旧令牌将立即失效。`)) return;
    try {
      const r = await fetch(`/api/auth/users/${id}/sync-token`, { method: 'POST' });
      const d = await r.json().catch(() => ({}));
      if (r.ok) {
        window.alert(`${username} 的新同步令牌：\n${d.sync_token}\n\n请妥善保存，关闭后将无法再次查看完整令牌。`);
        loadUsers();
      } else {
        setUserMsg(`✗ ${d.detail || '重置令牌失败'}`);
      }
    } catch (e) {
      setUserMsg(`✗ ${e.message}`);
    }
  };

  const handleDelete = async (id, username) => {
    if (!window.confirm(`确认删除用户 ${username}？此操作不可撤销。`)) return;
    try {
      const r = await fetch(`/api/auth/users/${id}`, { method: 'DELETE' });
      const d = await r.json().catch(() => ({}));
      if (r.ok) {
        setUserMsg(`✓ 已删除用户 ${username}`);
        loadUsers();
      } else {
        setUserMsg(`✗ ${d.detail || '删除失败'}`);
      }
    } catch (e) {
      setUserMsg(`✗ ${e.message}`);
    }
  };

  const handleCreateUser = async () => {
    if (!newUsername.trim() || !newPassword) {
      setUserMsg('请输入用户名和密码');
      return;
    }
    if (newPassword.length < 6) {
      setUserMsg('✗ 密码长度不足6位');
      return;
    }
    setCreating(true);
    try {
      const r = await fetch('/api/auth/users', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          username: newUsername.trim(),
          password: newPassword,
          is_admin: newIsAdmin,
        }),
      });
      const d = await r.json().catch(() => ({}));
      if (r.ok) {
        setUserMsg(`✓ 已创建用户 ${d.username}`);
        setNewUsername('');
        setNewPassword('');
        setNewIsAdmin(false);
        loadUsers();
      } else if (r.status === 409) {
        setUserMsg(`✗ 用户名 "${newUsername.trim()}" 已存在`);
      } else {
        setUserMsg(`✗ ${d.detail || '创建失败'}`);
      }
    } catch (e) {
      setUserMsg(`✗ ${e.message}`);
    }
    setCreating(false);
  };

  const currentProvider = PROVIDERS.find((p) => p.key === form.provider);

  return (
    <section className="max-w-2xl">
      <div className="flex items-baseline justify-between mb-4 border-b border-rule pb-2">
        <h2 className="headline text-2xl text-ink">设置</h2>
        <button onClick={loadPresets} disabled={loading} className="btn-ghost text-xs">
          {loading ? '加载中…' : '刷新'}
        </button>
      </div>

      {msg && (
        <div className={`panel p-3 text-sm mb-4 ${msg.startsWith('✓') ? 'text-tea' : 'text-sig-up'}`}>
          {msg}
        </div>
      )}

      {/* 我的同步令牌（家庭本地小软件上传持仓用） */}
      <div className="panel p-4 mb-6">
        <div className="text-ash text-xs font-mono mb-3">我的同步令牌（本地小软件上传持仓用）</div>
        <div className="flex items-center gap-3 text-sm flex-wrap">
          <span className="text-graphite">当前令牌</span>
          <span className="font-mono text-ink">{user?.sync_token_masked || '—'}</span>
          <button
            className="btn-ghost text-xs"
            disabled={revealing}
            onClick={async () => {
              setRevealing(true);
              try {
                const r = await fetch('/api/auth/sync-token', { method: 'POST' });
                const d = await r.json();
                if (d.sync_token) {
                  window.alert(`你的同步令牌：\n\n${d.sync_token}\n\n请妥善保存，用于本地小软件上传持仓。`);
                } else {
                  setMsg('获取同步令牌失败: ' + (d.error || '未知错误'));
                }
              } catch (e) {
                setMsg('获取同步令牌失败: ' + e.message);
              } finally {
                setRevealing(false);
              }
            }}
          >
            {revealing ? '获取中…' : '查看完整令牌'}
          </button>
        </div>
      </div>

      {/* 当前生效配置 */}
      {config && (
        <div className="panel p-4 mb-6 ink-rise">
          <div className="text-ash text-xs font-mono mb-3">当前生效</div>
          <div className="space-y-2 text-sm font-mono">
            <div className="flex items-center gap-2">
              <span className="text-graphite w-20">渠道</span>
              <span className="text-ink">{config.preset_name || '未绑定渠道'}</span>
              {config.server_scope && (
                <span className="text-xs text-tea border border-rule px-1.5 py-0.5">服务器后台</span>
              )}
            </div>
            <div className="flex items-center gap-2">
              <span className="text-graphite w-20">厂商</span>
              <span className="text-ink">{providerLabel(config.provider)}</span>
            </div>
            <div className="flex items-center gap-2">
              <span className="text-graphite w-20">API Key</span>
              <span className={config.api_key_set ? 'sig-down' : 'text-ash'}>
                {config.api_key_set
                  ? config.api_key_masked
                  : (config.server_default ? '使用服务器默认（未配置自己的 Key）' : '未配置')}
              </span>
            </div>
            <div className="flex items-center gap-2">
              <span className="text-graphite w-20">Base URL</span>
              <span className="text-ink break-all">{config.base_url}</span>
            </div>
            <div className="flex items-center gap-2">
              <span className="text-graphite w-20">模型</span>
              <span className="text-ink">{config.model}</span>
            </div>
            {config.updated_at && (
              <div className="flex items-center gap-2">
                <span className="text-graphite w-20">更新于</span>
                <span className="text-ash">{config.updated_at}</span>
              </div>
            )}
            <div className="flex items-center gap-2">
              <span className="text-graphite w-20">来源</span>
              <span className="text-ash">
                {config.source === 'user' ? '网页保存（加密）' : '环境变量 / .env'}
              </span>
            </div>
          </div>
        </div>
      )}

      {/* 渠道列表 */}
      <div className="panel p-5 mb-6 ink-rise">
        <div className="flex items-baseline justify-between mb-3">
          <h3 className="font-serif font-semibold text-ink text-lg">模型渠道</h3>
          <span className="text-ash text-xs font-mono">{presets.length} 个</span>
        </div>

        {presets.length === 0 ? (
          <div className="text-ash text-sm">
            还没有保存的渠道。下面新增一个，之后就能一键切换。
          </div>
        ) : (
          <div className="space-y-3">
            {presets.map((p) => (
              <div
                key={p.id}
                className={`border p-3 ${p.active ? 'border-tea bg-paper/60' : 'border-rule'}`}
              >
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="font-serif font-semibold text-ink">{p.name}</span>
                  <span className="text-[11px] text-ash border border-rule px-1.5 py-0.5">
                    {providerLabel(p.provider)}
                  </span>
                  {p.active && (
                    <span className="text-[11px] text-tea border border-tea/40 px-1.5 py-0.5">
                      生效中
                    </span>
                  )}
                </div>
                <div className="text-xs font-mono text-graphite mt-1 break-all">
                  {p.model} · {p.base_url}
                </div>
                <div className="text-xs font-mono text-ash mt-0.5">
                  Key {p.api_key_masked || '未设置'} · 更新 {p.updated_at}
                </div>

                <div className="flex items-center gap-2 mt-2 flex-wrap">
                  {!p.active && (
                    <button
                      className="btn-primary text-xs"
                      onClick={() => activatePreset(p)}
                      disabled={busyId === p.id}
                    >
                      {busyId === p.id ? '启用中…' : '启用'}
                    </button>
                  )}
                  <button
                    className="btn-ghost text-xs"
                    onClick={() => testPresetCard(p)}
                    disabled={busyId === p.id}
                  >
                    测试
                  </button>
                  <button className="btn-ghost text-xs" onClick={() => startEdit(p)}>
                    编辑
                  </button>
                  <button
                    className="btn-ghost text-xs"
                    onClick={() => deletePresetCard(p)}
                    disabled={busyId === p.id}
                  >
                    删除
                  </button>
                </div>

                {cardTest?.id === p.id && (
                  <div className={`mt-2 text-xs font-mono ${cardTest.loading ? 'text-ash' : cardTest.ok ? 'text-tea' : 'text-sig-up'}`}>
                    {cardTest.loading
                      ? '测试中…'
                      : cardTest.ok
                        ? `✓ 连接成功 · ${cardTest.elapsed_ms}ms · ${cardTest.model}`
                        : `✗ ${cardTest.error}`}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}

        {user?.is_admin && (
          <label className="flex items-start gap-2 text-xs text-graphite mt-4 cursor-pointer">
            <input
              type="checkbox"
              checked={globalApply}
              onChange={(e) => setGlobalApply(e.target.checked)}
              style={{ width: 'auto', padding: 0, marginTop: 2 }}
            />
            <span>
              启用时同步到服务器后台（股票定时任务 + 股林大会）
              {isServerAccount ? '；当前账号就是服务器账号' : '；会写入 admin 账号'}
            </span>
          </label>
        )}
      </div>

      {/* 新增 / 编辑渠道 */}
      <div id="preset-form" className="panel p-5 ink-rise">
        <div className="flex items-baseline justify-between mb-4">
          <h3 className="font-serif font-semibold text-ink text-lg">
            {form.id ? '编辑渠道' : '新增渠道'}
          </h3>
          {form.id && (
            <button className="btn-ghost text-xs" onClick={resetForm}>取消编辑</button>
          )}
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          <div>
            <label className="block text-ash text-xs font-mono mb-1">厂商</label>
            <select
              value={form.provider}
              onChange={onProviderChange}
              className="w-full font-mono text-sm"
            >
              {PROVIDERS.map((p) => (
                <option key={p.key} value={p.key}>{p.label}</option>
              ))}
            </select>
          </div>
          <div>
            <label className="block text-ash text-xs font-mono mb-1">渠道名</label>
            <input
              type="text"
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
              placeholder="例如：DeepSeek 主力"
              className="w-full font-mono text-sm"
            />
          </div>
        </div>

        <div className="mt-4">
          <label className="block text-ash text-xs font-mono mb-1">
            API Key {form.id && <span className="text-ash">（留空保留原 Key）</span>}
          </label>
          <div className="flex gap-2">
            <input
              type={showKey ? 'text' : 'password'}
              value={form.api_key}
              onChange={(e) => setForm({ ...form, api_key: e.target.value })}
              placeholder={form.id ? '留空则不修改已保存的 Key' : 'sk-xxxxxxxxxxxxxxxx'}
              className="flex-1 font-mono text-sm"
              autoComplete="off"
            />
            <button
              type="button"
              onClick={() => setShowKey(!showKey)}
              className="btn-ghost text-xs whitespace-nowrap"
            >
              {showKey ? '隐藏' : '显示'}
            </button>
          </div>
          {currentProvider?.hint && (
            <p className="text-ash text-xs mt-1">
              获取 Key：<a href={currentProvider.hint} target="_blank" rel="noopener noreferrer" className="text-tea underline">{currentProvider.hint}</a>
            </p>
          )}
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-4 mt-4">
          <div>
            <label className="block text-ash text-xs font-mono mb-1">Base URL</label>
            <input
              type="text"
              value={form.base_url}
              onChange={(e) => setForm({ ...form, base_url: e.target.value })}
              placeholder="https://api.deepseek.com/v1"
              className="w-full font-mono text-sm"
            />
          </div>
          <div>
            <label className="block text-ash text-xs font-mono mb-1">模型名</label>
            <input
              type="text"
              value={form.model}
              onChange={(e) => setForm({ ...form, model: e.target.value })}
              placeholder="deepseek-chat"
              className="w-full font-mono text-sm"
            />
          </div>
        </div>

        <div className="flex items-center gap-3 pt-4">
          <button
            onClick={savePreset}
            disabled={saving}
            className="btn-primary text-sm"
          >
            {saving ? '保存中…' : (form.id ? '保存修改' : '保存渠道')}
          </button>
          <button
            onClick={testForm}
            disabled={testingForm}
            className="btn-ghost text-sm"
            title="用当前表单值发一个最小请求，不保存"
          >
            {testingForm ? '测试中…' : '测试连接'}
          </button>
        </div>

        {testResult && (
          <div className={`panel p-4 mt-4 ${testResult.ok ? 'border-l-2 border-l-tea' : 'border-l-2 border-l-sig-up'}`}>
            <div className="text-ash text-xs font-mono mb-2">连接测试</div>
            {testResult.ok ? (
              <div className="space-y-1 text-sm font-mono">
                <div className="sig-down">✓ 连接成功</div>
                <div className="text-graphite">耗时 {testResult.elapsed_ms}ms · 模型 {testResult.model}</div>
                <div className="text-ash text-xs">返回: {testResult.response}</div>
              </div>
            ) : (
              <div className="space-y-1 text-sm font-mono">
                <div className="text-sig-up">✗ 连接失败</div>
                <div className="text-graphite break-all">{testResult.error}</div>
                {testResult.model && (
                  <div className="text-ash text-xs">模型 {testResult.model} · {testResult.base_url}</div>
                )}
              </div>
            )}
          </div>
        )}
      </div>

      {/* 说明 */}
      <div className="panel p-4 mt-6 bg-paper/60">
        <div className="text-ash text-xs font-mono leading-relaxed">
          <div className="text-graphite mb-2 font-semibold">渠道说明</div>
          <div className="mb-1">· 每个渠道的 API Key 都加密存在服务器，可保存多套随时切换</div>
          <div className="mb-1">· 启用即热生效，不重启服务、不改 .env</div>
          <div className="mb-1">· 服务器定时任务（扫描 / 精析 / 蒸馏 / 推送）读取 admin 账号的配置；管理员启用时勾选同步即可一键切换</div>
          <div className="mb-1">· 勾选同步后，股林大会也会热读取同一套渠道，无需重启 arena 服务</div>
          <div className="mb-1">· Key 不回填明文，编辑时留空 = 保留原 Key</div>
          <div>· 支持 DeepSeek、OpenAI、Kimi、智谱、通义、硅基流动及任何 OpenAI 兼容协议</div>
        </div>
      </div>

      {/* 管理员用户管理面板 */}
      {user?.is_admin && (
        <div className="mt-8">
          <div className="flex items-baseline justify-between mb-4 border-b border-rule pb-2">
            <h2 className="headline text-2xl text-ink">用户管理</h2>
            <button onClick={loadUsers} disabled={usersLoading} className="btn-ghost text-xs">
              {usersLoading ? '加载中…' : '刷新'}
            </button>
          </div>

          {userMsg && (
            <div className={`panel p-3 text-sm mb-4 ${userMsg.startsWith('✓') ? 'text-tea' : 'text-sig-up'}`}>
              {userMsg}
            </div>
          )}

          <div className="panel p-4 mb-6 ink-rise overflow-auto">
            <table className="w-full text-sm font-mono">
              <thead>
                <tr className="text-ash border-b border-rule">
                  <th className="text-left py-2 px-3 font-normal">用户名</th>
                  <th className="text-left py-2 px-3 font-normal">角色</th>
                  <th className="text-left py-2 px-3 font-normal">同步令牌</th>
                  <th className="text-left py-2 px-3 font-normal">创建时间</th>
                  <th className="text-right py-2 px-3 font-normal">操作</th>
                </tr>
              </thead>
              <tbody>
                {users.map((u) => (
                  <tr key={u.id} className="border-b border-rule/40">
                    <td className="py-2 px-3 text-ink">{u.username}</td>
                    <td className="py-2 px-3">
                      {u.is_admin ? (
                        <span className="text-tea">管理员</span>
                      ) : (
                        <span className="text-graphite">普通</span>
                      )}
                    </td>
                    <td className="py-2 px-3 text-ash">
                      {u.sync_token_masked ? <span>{u.sync_token_masked}</span> : '—'}
                    </td>
                    <td className="py-2 px-3 text-ash">{u.created_at || '—'}</td>
                    <td className="py-2 px-3 text-right whitespace-nowrap">
                      <button
                        onClick={() => handleResetPassword(u.id, u.username)}
                        className="btn-ghost text-xs mr-1"
                      >
                        改密
                      </button>
                      <button
                        onClick={() => handleResetToken(u.id, u.username)}
                        className="btn-ghost text-xs mr-1"
                      >
                        重置令牌
                      </button>
                      <button
                        onClick={() => handleDelete(u.id, u.username)}
                        disabled={user.id === u.id}
                        title={user.id === u.id ? '不能删除自己' : ''}
                        className="btn-ghost text-xs"
                      >
                        删除
                      </button>
                    </td>
                  </tr>
                ))}
                {users.length === 0 && !usersLoading && (
                  <tr>
                    <td colSpan={5} className="py-6 text-center text-ash">暂无用户</td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>

          <div className="panel p-5 ink-rise">
            <h3 className="font-serif font-semibold text-ink mb-4 text-lg">新建用户</h3>
            <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
              <div>
                <label className="block text-ash text-xs font-mono mb-1">用户名</label>
                <input
                  type="text"
                  value={newUsername}
                  onChange={(e) => setNewUsername(e.target.value)}
                  className="w-full font-mono text-sm"
                />
              </div>
              <div>
                <label className="block text-ash text-xs font-mono mb-1">密码（≥6位）</label>
                <input
                  type="password"
                  value={newPassword}
                  onChange={(e) => setNewPassword(e.target.value)}
                  className="w-full font-mono text-sm"
                />
              </div>
              <div className="flex items-end gap-3">
                <label className="flex items-center gap-2 text-sm text-graphite cursor-pointer">
                  <input
                    type="checkbox"
                    checked={newIsAdmin}
                    onChange={(e) => setNewIsAdmin(e.target.checked)}
                    style={{ width: 'auto', padding: 0, margin: 0 }}
                  />
                  管理员
                </label>
                <button
                  onClick={handleCreateUser}
                  disabled={creating}
                  className="btn-primary text-sm"
                >
                  {creating ? '创建中…' : '创建'}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
