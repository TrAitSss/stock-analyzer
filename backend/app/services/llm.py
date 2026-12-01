"""DeepSeek LLM 客户端 - OpenAI 兼容协议（多用户版）

配置来源（优先级高 → 低）：
  1. user_llm_config 表（每用户独立，API Key 经 Fernet 加密存储，网页设置页写入）
  2. 环境变量 DEEPSEEK_API_KEY / DEEPSEEK_BASE_URL / DEEPSEEK_MODEL（全局兜底）

保持无状态、可重试、严格 JSON 输出。所有函数接受 user_id 以读取该用户的配置。
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests
from cryptography.fernet import Fernet

from app.core.config import ARENA_LLM_FILE, LLM_ENC_KEY
from app.db import get_conn

logger = logging.getLogger("app.services.llm")

# 单次请求超时（秒）—— DeepSeek 推理通常 10-30s
REQUEST_TIMEOUT = 60
MAX_RETRIES = 2

# 渠道故障转移（2026-11-18）：当前渠道超时/报错时，按「渠道列表」顺序自动切到
# 备用渠道继续本次调用。失败渠道冷却 5 分钟，避免每个调用都先卡满它的超时重试；
# 冷却结束后自动回切主渠道，不需要手动改配置。
CHANNEL_COOLDOWN = 300  # 秒
_CHANNEL_COOLDOWN_UNTIL: dict[tuple, float] = {}
# AI 研判等长输出默认 max_tokens：reasoning 较长，1200 会被截断导致 JSON 不完整
# 2026-08-30 增大到 8000：deepseek-v4-pro 等 reasoning 模型推理过程占用 token，
# 4000 时推理未完成即截断 → content 为空（reasoning_content 有内容但无最终 JSON）。
CHAT_JSON_MAX_TOKENS = 8000

# 环境变量兜底配置（用户未配置时使用）
_ENV_CFG = {
    "api_key": os.getenv("DEEPSEEK_API_KEY", ""),
    "base_url": os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1").rstrip("/"),
    "model": os.getenv("DEEPSEEK_MODEL", "deepseek-chat"),
}


# ============================================================
# 用量计价（2026-10-23 ADR-079：成本可追踪）
# ============================================================
# 单价：元 / 百万 token，(峰时, 空闲) 两档。
# 来源：https://api-docs.deepseek.com/zh-cn/quick_start/pricing/ 2026-10-23 查询。
# ⚠ 价格会变（官方保留调价权）——改价须另立 ADR 并更新查询日期。
_PRICE = {  # 模型家族 → {in_miss/in_hit/out: (peak, offpeak)}
    "pro":   {"in_miss": (9.0, 4.5), "in_hit": (0.30, 0.15), "out": (27.0, 13.5)},
    "flash": {"in_miss": (2.0, 1.0), "in_hit": (0.04, 0.02), "out": (8.0, 4.0)},
}


def _price_family(model: str) -> str:
    """模型名 → 计价家族。v4-pro 独档；其余（deepseek-chat 旧名已映射 Flash）按 flash。"""
    m = (model or "").lower()
    return "pro" if "v4-pro" in m else "flash"


def _is_peak(now: datetime | None = None) -> bool:
    """峰时 = 工作日 9:00-12:00 / 14:00-18:00（北京时间），其余空闲（官方口径）。"""
    now = now or datetime.now()
    if now.weekday() >= 5:
        return False
    m = now.hour * 60 + now.minute
    return (9 * 60) <= m < (12 * 60) or (14 * 60) <= m < (18 * 60)


def _est_cost_yuan(model: str, prompt: int, completion: int, cache_hit: int,
                   now: datetime | None = None) -> tuple[float, int]:
    """估算单次调用费用（元）与峰时标记。cache_hit 部分按命中价、其余按未命中价。"""
    fam = _price_family(model)
    peak = 1 if _is_peak(now) else 0
    p = _PRICE[fam]
    idx = 0 if peak else 1          # 元组顺序 = (峰时, 空闲)；不能用 peak 直接当下标
    hit = min(max(int(cache_hit or 0), 0), max(int(prompt or 0), 0))
    miss = max(int(prompt or 0) - hit, 0)
    cost = (
        miss / 1e6 * p["in_miss"][idx]
        + hit / 1e6 * p["in_hit"][idx]
        + int(completion or 0) / 1e6 * p["out"][idx]
    )
    return round(cost, 6), peak


def _log_usage(user_id: int, model: str, caller: str, usage: dict) -> None:
    """把一次成功调用的 usage 记入 llm_usage_log。软失败：任何异常只记日志不上抛。"""
    try:
        prompt = int(usage.get("prompt_tokens") or 0)
        completion = int(usage.get("completion_tokens") or 0)
        cache_hit = int(usage.get("prompt_cache_hit_tokens") or 0)
        cost, peak = _est_cost_yuan(model, prompt, completion, cache_hit)
        conn = get_conn()
        try:
            conn.execute(
                "INSERT INTO llm_usage_log (user_id, model, caller, prompt_tokens,"
                " completion_tokens, cache_hit_tokens, peak, est_cost_yuan)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (user_id, model, caller or "unknown", prompt, completion,
                 cache_hit, peak, cost),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001 —— 台账绝不能拖垮业务调用
        logger.warning("[LLM] usage 落库失败（不影响调用）: %s", type(e).__name__)


class LLMError(Exception):
    """LLM 调用异常"""


# ============================================================
# Fernet 加密
# ============================================================

def _fernet() -> Fernet:
    if not LLM_ENC_KEY:
        raise LLMError(
            "LLM_ENC_KEY 未配置，无法加解密 API Key。请在 backend/.env 设置 "
            "（生成: python -c \"from cryptography.fernet import Fernet;"
            "print(Fernet.generate_key().decode())\"）"
        )
    return Fernet(LLM_ENC_KEY.encode())


def _encrypt(plain: str) -> str:
    return _fernet().encrypt(plain.encode("utf-8")).decode("utf-8")


def _decrypt(token: str) -> str:
    return _fernet().decrypt(token.encode("utf-8")).decode("utf-8")


# ============================================================
# per-user 配置读写
# ============================================================

def _load_config(user_id: int) -> dict:
    """读取某用户的 LLM 配置：DB 优先，fallback 到环境变量。"""
    cfg = dict(_ENV_CFG)  # 复制兜底
    conn = get_conn()
    try:
        try:
            row = conn.execute(
                "SELECT api_key_enc, base_url, model, updated_at, preset_id "
                "FROM user_llm_config WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        except sqlite3.OperationalError:
            # 老库尚未迁移 preset_id 列（重启前）→ 降级读取
            row = conn.execute(
                "SELECT api_key_enc, base_url, model, updated_at "
                "FROM user_llm_config WHERE user_id = ?",
                (user_id,),
            ).fetchone()
    finally:
        conn.close()
    if row is not None:
        try:
            cfg["api_key"] = _decrypt(row["api_key_enc"])
        except Exception:
            cfg["api_key"] = ""  # 解密失败视为未配置
        cfg["base_url"] = row["base_url"].rstrip("/")
        cfg["model"] = row["model"]
        try:
            cfg["preset_id"] = row["preset_id"]
        except (IndexError, KeyError):
            cfg["preset_id"] = None
        cfg["_source"] = "user"
        cfg["_updated_at"] = row["updated_at"]
    else:
        cfg["_source"] = "env"
        cfg["_updated_at"] = None
        cfg["preset_id"] = None
    return cfg


def save_config(user_id: int, api_key: str, base_url: str, model: str,
                preset_id: int | None = None) -> None:
    """持久化某用户的 LLM 配置（API Key 加密存储）。

    2026-09-01 修复：api_key 为空表示「保留原 Key 不变」——设置页文案承诺"留空不变"
    但原实现无条件覆盖（空字符串加密入库 = 配置被清空）。

    preset_id：来源渠道 id（手动改配置时传 None，表示不再绑定某个渠道）。
    """
    base_url = (base_url or "https://api.deepseek.com/v1").strip().rstrip("/")
    model = (model or "deepseek-chat").strip()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_conn()
    try:
        if api_key and api_key.strip():
            enc = _encrypt(api_key.strip())
            conn.execute(
                "INSERT INTO user_llm_config "
                "(user_id, api_key_enc, base_url, model, updated_at, preset_id) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET "
                "api_key_enc=excluded.api_key_enc, base_url=excluded.base_url, "
                "model=excluded.model, updated_at=excluded.updated_at, "
                "preset_id=excluded.preset_id",
                (user_id, enc, base_url, model, now, preset_id),
            )
        else:
            # 保留原 Key：仅更新 base_url/model/preset_id（无原配置则回退默认 key 占位）
            row = conn.execute(
                "SELECT api_key_enc FROM user_llm_config WHERE user_id=?", (user_id,)).fetchone()
            enc = row["api_key_enc"] if row else _encrypt("")
            conn.execute(
                "INSERT INTO user_llm_config "
                "(user_id, api_key_enc, base_url, model, updated_at, preset_id) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET "
                "base_url=excluded.base_url, model=excluded.model, "
                "updated_at=excluded.updated_at, preset_id=excluded.preset_id",
                (user_id, enc, base_url, model, now, preset_id),
            )
        conn.commit()
    finally:
        conn.close()


def is_configured(user_id: int) -> bool:
    """是否已配置 API Key（per-user 或环境变量兜底）。"""
    return bool(_load_config(user_id)["api_key"])


def resolve_llm_user_id(user_id: int) -> int | None:
    """返回有可用 key 的 user_id：本人优先，未配置时 fallback 到 admin(user1)。

    用于家人版：部分家庭成员没配 key 时，静默复用 admin 的 key 完成 AI 研判
    （只读，不落库到他人配置）。两者都不可用返回 None。
    """
    if is_configured(user_id):
        return user_id
    if user_id != 1 and is_configured(1):
        return 1
    return None


def get_config_info(user_id: int) -> dict:
    """返回当前配置概要（API Key 脱敏），供前端展示。

    安全：非 user1 用户若只是走环境变量兜底，不回显任何 Key 片段，
    避免把服务器全局 Key 的掩码泄露给普通用户。
    """
    cfg = _load_config(user_id)
    key = cfg["api_key"]
    source = cfg.get("_source", "env")
    own_key = source == "user"
    if key and (own_key or user_id == 1):
        masked = key[:6] + "***" + key[-4:] if len(key) > 10 else "***"
    else:
        masked = ""
    preset_id = cfg.get("preset_id")
    preset_name = None
    provider = None
    if preset_id:
        conn = get_conn()
        try:
            row = conn.execute(
                "SELECT name, provider FROM llm_presets WHERE id = ? AND user_id = ?",
                (preset_id, user_id),
            ).fetchone()
        finally:
            conn.close()
        if row is not None:
            preset_name = row["name"]
            provider = row["provider"]
    return {
        "api_key_masked": masked,
        "api_key_set": bool(key) and (own_key or user_id == 1),
        "base_url": cfg["base_url"],
        "model": cfg["model"],
        "updated_at": cfg.get("_updated_at"),
        "source": source,
        "server_default": source == "env",
        "preset_id": preset_id,
        "preset_name": preset_name,
        "provider": provider,
        # user1 是全局任务（扫描/精析/蒸馏/推送）使用的账号
        "server_scope": user_id == 1,
    }


# ============================================================
# 多套渠道（llm_presets）
# ============================================================

_MASK_KEEP = 6


def _mask_key(key: str) -> str:
    if not key:
        return ""
    return key[:_MASK_KEEP] + "***" + key[-4:] if len(key) > _MASK_KEEP + 4 else "***"


def _norm_base_url(url: str) -> str:
    u = (url or "").strip().rstrip("/")
    parsed = urlparse(u)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise LLMError("Base URL 必须是 http(s) 地址")
    if parsed.username or parsed.password:
        raise LLMError("Base URL 不能包含账号密码")
    return u


def _infer_provider(base_url: str) -> str:
    u = (base_url or "").lower()
    for key, host in (
        ("deepseek", "deepseek"),
        ("openai", "openai.com"),
        ("kimi", "moonshot"),
        ("zhipu", "bigmodel"),
        ("qwen", "dashscope"),
        ("siliconflow", "siliconflow"),
    ):
        if host in u:
            return key
    return "custom"


def _preset_row(user_id: int, preset_id: int):
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT id, user_id, name, provider, base_url, model, api_key_enc, updated_at "
            "FROM llm_presets WHERE id = ? AND user_id = ?",
            (preset_id, user_id),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        raise LLMError("渠道不存在或不属于当前用户")
    return row

def list_presets(user_id: int) -> list[dict]:
    """列出某用户的全部渠道（Key 脱敏），并标出当前生效的那个。"""
    active_id = _load_config(user_id).get("preset_id")
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT id, name, provider, base_url, model, api_key_enc, updated_at "
            "FROM llm_presets WHERE user_id = ? ORDER BY id ASC",
            (user_id,),
        ).fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        try:
            key = _decrypt(r["api_key_enc"])
        except Exception:
            key = ""
        out.append({
            "id": r["id"],
            "name": r["name"],
            "provider": r["provider"],
            "base_url": r["base_url"],
            "model": r["model"],
            "api_key_masked": _mask_key(key),
            "api_key_set": bool(key),
            "active": r["id"] == active_id,
            "updated_at": r["updated_at"],
        })
    return out


def upsert_preset(user_id: int, preset_id: int | None, name: str, provider: str,
                  base_url: str, model: str, api_key: str) -> int:
    """新建或更新渠道。api_key 留空 = 保留原 Key（更新时）。"""
    name = (name or "").strip()
    provider = (provider or "custom").strip()[:40] or "custom"
    model = (model or "").strip()
    if not name:
        raise LLMError("渠道名不能为空")
    if len(name) > 40:
        raise LLMError("渠道名最长 40 个字符")
    if not model:
        raise LLMError("模型名不能为空")
    if len(model) > 120:
        raise LLMError("模型名过长")
    base_url = _norm_base_url(base_url)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    new_key = (api_key or "").strip()

    conn = get_conn()
    try:
        if preset_id:
            row = conn.execute(
                "SELECT api_key_enc FROM llm_presets WHERE id = ? AND user_id = ?",
                (preset_id, user_id),
            ).fetchone()
            if row is None:
                raise LLMError("渠道不存在或不属于当前用户")
            enc = _encrypt(new_key) if new_key else row["api_key_enc"]
            conn.execute(
                "UPDATE llm_presets SET name=?, provider=?, base_url=?, model=?, "
                "api_key_enc=?, updated_at=? WHERE id=? AND user_id=?",
                (name, provider, base_url, model, enc, now, preset_id, user_id),
            )
        else:
            if not new_key:
                raise LLMError("新建渠道必须填写 API Key")
            cur = conn.execute(
                "INSERT INTO llm_presets "
                "(user_id, name, provider, base_url, model, api_key_enc, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (user_id, name, provider, base_url, model, _encrypt(new_key), now),
            )
            preset_id = int(cur.lastrowid)
        conn.commit()
    except sqlite3.IntegrityError:
        conn.rollback()
        raise LLMError("渠道名已存在，请换一个名字")
    finally:
        conn.close()

    # 如果改的正是生效中的渠道，立即把新 Key/地址/模型同步到当前配置
    if _load_config(user_id).get("preset_id") == preset_id:
        plain = new_key or _decrypt(_preset_row(user_id, preset_id)["api_key_enc"])
        save_config(user_id, plain, base_url, model, preset_id=preset_id)
    return preset_id


def delete_preset(user_id: int, preset_id: int) -> None:
    conn = get_conn()
    try:
        cur = conn.execute(
            "DELETE FROM llm_presets WHERE id = ? AND user_id = ?", (preset_id, user_id))
        if cur.rowcount == 0:
            raise LLMError("渠道不存在或不属于当前用户")
        # 生效中的渠道被删：保留当前 Key，仅解除绑定
        conn.execute(
            "UPDATE user_llm_config SET preset_id = NULL "
            "WHERE user_id = ? AND preset_id = ?",
            (user_id, preset_id),
        )
        conn.commit()
    finally:
        conn.close()


def clear_arena_config() -> dict:
    """移除 arena 共享渠道文件，让它回退到 .env 里的 provider。"""
    path = Path(ARENA_LLM_FILE)
    try:
        if path.exists():
            path.unlink()
            logger.info("[LLM] 已移除 arena 共享渠道，回退 env provider")
            return {"ok": True, "cleared": True}
        return {"ok": True, "cleared": False, "skipped": True}
    except Exception as e:  # noqa: BLE001
        logger.warning("[LLM] 移除 arena 渠道失败: %s", e)
        return {"ok": False, "error": str(e)[:200]}


def activate_preset(user_id: int, preset_id: int, global_apply: bool = False) -> dict:
    """把渠道写入当前配置（热生效）；管理员可同时同步股票后台 + 股林大会。"""
    row = _preset_row(user_id, preset_id)
    try:
        key = _decrypt(row["api_key_enc"])
    except Exception:
        raise LLMError("渠道 Key 解密失败，请重新保存该渠道")
    if not key:
        raise LLMError("该渠道没有可用的 API Key")
    save_config(user_id, key, row["base_url"], row["model"], preset_id=row["id"])
    arena = {"ok": False, "skipped": True}
    if global_apply:
        if user_id != 1:
            # user1 是全局任务账号；跨用户应用时不绑定 preset_id（避免悬空引用）
            save_config(1, key, row["base_url"], row["model"], preset_id=None)
        arena = sync_arena_config(
            row["provider"], row["base_url"], row["model"], key,
        )
    elif user_id == 1:
        # 服务器账号主动取消同步：移除 arena 文件，回退它自己的 env provider
        arena = clear_arena_config()
    return {
        "ok": True,
        "applied_global": bool(global_apply or user_id == 1),
        "arena": arena,
    }


def ensure_default_preset(user_id: int) -> list[dict]:
    """首次进入渠道页时，把已有配置落成一个渠道，避免空白页。

    只从该用户自己的 DB 配置播种，不读取环境变量兜底——否则会把服务器的
    全局 Key 复制成普通用户的渠道。
    """
    items = list_presets(user_id)
    if items:
        return items
    cfg = _load_config(user_id)
    if cfg.get("_source") != "user" or not cfg.get("api_key"):
        return []
    try:
        pid = upsert_preset(
            user_id, None, "当前配置", _infer_provider(cfg["base_url"]),
            cfg["base_url"], cfg["model"], cfg["api_key"],
        )
        save_config(user_id, cfg["api_key"], cfg["base_url"], cfg["model"], preset_id=pid)
    except LLMError:
        return list_presets(user_id)
    return list_presets(user_id)


def get_preset_api_key(user_id: int, preset_id: int) -> str:
    row = _preset_row(user_id, preset_id)
    try:
        return _decrypt(row["api_key_enc"])
    except Exception:
        return ""


def get_active_api_key(user_id: int) -> str:
    """当前生效配置的明文 Key（仅后端测试用，不返回前端）。"""
    return _load_config(user_id).get("api_key", "")


def sync_arena_config(provider: str, base_url: str, model: str, api_key: str) -> dict:
    """把生效渠道原子写入 arena 共享文件（mode 600）。

    arena 的 engine/config.py 每次调用前读取该文件，把渠道放在 provider
    列表最前；失败只记日志，不影响股票系统自身的启用结果。
    """
    path = Path(ARENA_LLM_FILE)
    payload = {
        "provider": provider or "stock-active",
        "base_url": base_url,
        "model": model,
        "api_key": api_key,
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except Exception:
            pass
        os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
        except Exception:
            pass
        return {"ok": True, "path": str(path)}
    except Exception as e:  # noqa: BLE001 —— 同步失败不能拖垮启用
        logger.warning("[LLM] arena 渠道同步失败: %s", e)
        return {"ok": False, "error": str(e)[:200]}


# ============================================================
# LLM 调用
# ============================================================

def _chat_completion_raw(
    cfg: dict,
    system_prompt: str,
    user_prompt: str,
    *,
    temperature: float = 0.3,
    max_tokens: int = 1200,
    json_mode: bool = False,
    user_id: int | None = None,
    caller: str = "",
    max_retries: int | None = None,
) -> str:
    """执行一次 chat completion。user_id=None 表示测试调用，不写成本台账。

    max_retries：本次调用的重试次数；None = 用全局 MAX_RETRIES。
    多渠道故障转移时传 0 —— 单渠道一次超时/报错就立刻切下一条，不把时间耗在重试上。
    """
    retries = MAX_RETRIES if max_retries is None else max(0, int(max_retries))
    if not cfg.get("api_key"):
        raise LLMError("未配置 API Key，请在「设置」tab 配置你的大模型")

    headers = {
        "Authorization": f"Bearer {cfg['api_key']}",
        "Content-Type": "application/json",
    }
    payload: dict[str, Any] = {
        "model": cfg["model"],
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}

    url = f"{cfg['base_url']}/chat/completions"
    last_err: Exception | None = None
    t0 = time.time()

    for attempt in range(retries + 1):
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=REQUEST_TIMEOUT)
            if resp.status_code == 429:
                # 限流：等待后重试
                if attempt < retries:
                    time.sleep(2 ** attempt)
                    continue
                raise LLMError("LLM 限流 (429)，请稍后重试")
            if resp.status_code >= 400:
                # 5xx 重试，4xx 直接抛
                if resp.status_code >= 500 and attempt < retries:
                    time.sleep(2 ** attempt)
                    continue
                raise LLMError(f"LLM API 错误 {resp.status_code}: {resp.text[:300]}")

            try:
                data = resp.json()
                choices = data.get("choices") or []
                if not choices:
                    raise LLMError(f"LLM 返回空 choices: {json.dumps(data, ensure_ascii=False)[:300]}")
                content = choices[0].get("message", {}).get("content", "")
            except (ValueError, IndexError, AttributeError) as e:
                raise LLMError(f"LLM 响应解析失败: {e}") from e
            if not content:
                raise LLMError(f"LLM 返回空内容: {json.dumps(data, ensure_ascii=False)[:300]}")
            # 成本台账（ADR-079）：软失败不影响调用；测试调用不记账
            if user_id is not None:
                _log_usage(user_id, cfg["model"], caller, data.get("usage") or {})
            logger.info(
                "[LLM] %s ok len=%d 耗时 %.1fs (max_tokens=%d)",
                cfg["model"], len(content), time.time() - t0, max_tokens,
            )
            return content.strip()

        except requests.RequestException as e:
            last_err = e
            if attempt < retries:
                time.sleep(2 ** attempt)
                continue
            raise LLMError(f"LLM 网络错误: {e}") from e

    # 理论上不会到达
    raise LLMError(f"LLM 调用失败: {last_err}")


def _record_llm_failure(user_id: int, cfg: dict, caller: str, error: str) -> None:
    """把最终失败写进 llm_failures（软失败，不影响原异常上抛）。"""
    try:
        conn = get_conn()
        try:
            conn.execute(
                "INSERT INTO llm_failures (user_id, model, caller, error) VALUES (?,?,?,?)",
                (user_id, cfg.get("model"), caller or "unknown", (error or "")[:500]),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001
        logger.warning("[LLM] 失败台账写入失败: %s", type(e).__name__)


def _channel_key(user_id: int, ch: dict) -> tuple:
    """渠道身份（冷却用）：已保存渠道按 preset_id；env/临时配置按地址+模型+Key 指纹。"""
    if ch.get("preset_id"):
        return ("preset", int(ch["preset_id"]))
    return ("cfg", user_id, ch.get("base_url", ""), ch.get("model", ""),
            (ch.get("api_key") or "")[-8:])


def _build_channel_chain(user_id: int) -> list[dict]:
    """本次调用可尝试的渠道顺序：当前生效 → 渠道列表（按 id）→ 环境变量兜底。

    - 列表里的备用渠道 = 设置页「模型渠道」当前用户保存的全部渠道。
    - 冷却中的渠道排到最后而不是删除：全部渠道都失败过时仍会再试一遍。
    - 环境变量兜底只给 user1（服务器全局任务账号），普通用户不会消耗服务器 Key。
    """
    active = _load_config(user_id)
    chain: list[dict] = []

    def add(name: str, base_url: str, model: str, api_key: str,
            preset_id: int | None = None, is_active: bool = False) -> None:
        base_url = (base_url or "").strip().rstrip("/")
        model = (model or "").strip()
        if not api_key or not base_url or not model:
            return
        chain.append({
            "name": name or "未命名渠道",
            "base_url": base_url,
            "model": model,
            "api_key": api_key,
            "preset_id": preset_id,
            "is_active": is_active,
        })

    add("当前配置", active.get("base_url", ""), active.get("model", ""),
        active.get("api_key", ""), active.get("preset_id"), True)

    active_pid = active.get("preset_id")
    try:
        conn = get_conn()
        try:
            rows = conn.execute(
                "SELECT id, name, base_url, model, api_key_enc FROM llm_presets "
                "WHERE user_id = ? ORDER BY id ASC",
                (user_id,),
            ).fetchall()
        finally:
            conn.close()
        for r in rows:
            if active_pid and int(r["id"]) == int(active_pid):
                if chain:
                    chain[0]["name"] = r["name"]  # 用渠道真实名字，便于日志定位
                continue
            try:
                key = _decrypt(r["api_key_enc"])
            except Exception:
                key = ""
            add(r["name"], r["base_url"], r["model"], key, int(r["id"]))
    except Exception as e:  # noqa: BLE001 —— 列表读取失败不影响主渠道调用
        logger.warning("[LLM] 读取备用渠道失败（仅用当前配置）: %s", type(e).__name__)

    if user_id == 1 and _ENV_CFG.get("api_key"):
        add("环境变量兜底", _ENV_CFG.get("base_url", ""),
            _ENV_CFG.get("model", ""), _ENV_CFG.get("api_key", ""))

    # 去重：同地址+同模型+同 Key 只留最靠前的一条
    seen: set[tuple] = set()
    uniq: list[dict] = []
    for ch in chain:
        sig = (ch["base_url"], ch["model"], ch["api_key"])
        if sig in seen:
            continue
        seen.add(sig)
        uniq.append(ch)

    now = time.monotonic()
    ready = [c for c in uniq
             if _CHANNEL_COOLDOWN_UNTIL.get(_channel_key(user_id, c), 0) <= now]
    cooling = [c for c in uniq
               if _CHANNEL_COOLDOWN_UNTIL.get(_channel_key(user_id, c), 0) > now]
    return ready + cooling


def chat(
    user_id: int,
    system_prompt: str,
    user_prompt: str,
    *,
    temperature: float = 0.3,
    max_tokens: int = 1200,
    json_mode: bool = False,
    caller: str = "",
) -> str:
    """调用 LLM，主渠道超时/报错时自动按渠道列表切备用，返回 assistant 文本。

    caller：调用方标签（如 精析/审股/蒸馏/持仓评估/研判/对话），仅用于成本台账。
    """
    chain = _build_channel_chain(user_id)
    if not chain:
        raise LLMError("未配置 API Key，请在「设置」tab 配置你的大模型")

    # 多渠道时每条只试一次：超时/4xx/5xx 立刻切下一条，保证故障时能快速继续；
    # 只有一条渠道时保留原有重试，避免偶发网络抖动直接失败。
    retries = MAX_RETRIES if len(chain) == 1 else 0
    errors: list[str] = []
    for idx, ch in enumerate(chain):
        try:
            content = _chat_completion_raw(
                ch, system_prompt, user_prompt,
                temperature=temperature, max_tokens=max_tokens,
                json_mode=json_mode, user_id=user_id, caller=caller,
                max_retries=retries,
            )
        except LLMError as e:
            _CHANNEL_COOLDOWN_UNTIL[_channel_key(user_id, ch)] = (
                time.monotonic() + CHANNEL_COOLDOWN
            )
            errors.append(f"{ch['name']}({ch['model']}): {e}")
            logger.warning(
                "[LLM] 渠道「%s」调用失败（%s）: %s",
                ch["name"], "主渠道" if idx == 0 else "备用", e,
            )
            continue
        _CHANNEL_COOLDOWN_UNTIL.pop(_channel_key(user_id, ch), None)
        if idx > 0:
            logger.warning(
                "[LLM] 主渠道不可用，本次已切换到备用渠道「%s」(%s / %s)",
                ch["name"], ch["base_url"], ch["model"],
            )
        return content

    # 所有渠道都失败：记一次失败台账 + 微信告警（每天最多 1 条），再上抛
    err = "所有渠道均失败 | " + " ; ".join(errors)
    _record_llm_failure(user_id, chain[0], caller, err)
    try:
        from app.services.push import push_llm_failure
        models = ", ".join(dict.fromkeys(c["model"] for c in chain))
        push_llm_failure(
            model=models[:120],
            base_url=chain[0].get("base_url", ""),
            caller=caller or "unknown",
            error=err,
        )
    except Exception as pe:  # noqa: BLE001 —— 告警失败不能盖住原错误
        logger.warning("[LLM] 失败告警发送失败: %s", type(pe).__name__)
    raise LLMError(err)


def chat_json(
    user_id: int,
    system_prompt: str,
    user_prompt: str,
    *,
    temperature: float = 0.3,
    max_tokens: int = CHAT_JSON_MAX_TOKENS,
    caller: str = "",
) -> dict:
    """调用 LLM 并解析为 JSON dict。

    优先使用 json_mode 保证结构；同时做容错解析（去掉 ```json 包裹）。
    默认 max_tokens=4000：AI 研判 reasoning 较长，1200 会在中途截断导致 JSON 不完整。
    caller：调用方标签，透传给 chat() 记成本台账。
    """
    last_err = None
    for attempt in range(2):  # 偶发截断/非 JSON：重试 1 次
        raw = chat(user_id, system_prompt, user_prompt, temperature=temperature,
                   max_tokens=max_tokens, json_mode=True, caller=caller)
        # 容错：模型偶尔仍会包裹 ```json ... ```
        text = raw.strip()
        if text.startswith("```"):
            # 去掉首行 ```json/```，去掉末尾 ```
            lines = text.splitlines()
            if lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            text = "\n".join(lines).strip()
        try:
            result = json.loads(text)
            if attempt > 0:
                logger.warning("[LLM] chat_json 第 %d 次重试成功", attempt + 1)
            logger.info("[LLM] chat_json OK len=%d", len(text))
            return result
        except json.JSONDecodeError as e:
            last_err = e
            if attempt == 0:
                # 记录原始响应供诊断（截断到 800 字，含截断位置提示）
                logger.warning(
                    "[LLM] chat_json 解析失败(将重试) err=%s · 响应长度=%d · 原文(前800): %s",
                    e, len(text), text[:800],
                )
    # 重试仍失败
    logger.error(
        "[LLM] chat_json 解析失败(重试后仍失败) err=%s · 原文(前400): %s",
        last_err, raw[:400],
    )
    raise LLMError(f"LLM 返回非合法 JSON: {last_err}; 原文: {raw[:400]}") from last_err


def test_config_direct(api_key: str, base_url: str, model: str) -> dict:
    """用一组显式配置发最小请求（不落库、不记成本台账）。"""
    key = (api_key or "").strip()
    model = (model or "").strip()
    if not key:
        return {"ok": False, "error": "API Key 未配置"}
    if not model:
        return {"ok": False, "error": "模型名不能为空"}
    try:
        base = _norm_base_url(base_url)
    except LLMError as e:
        return {"ok": False, "error": str(e)}
    cfg = {"api_key": key, "base_url": base, "model": model}
    try:
        t0 = time.time()
        resp = _chat_completion_raw(
            cfg,
            system_prompt="你是测试助手。",
            user_prompt="回复两个字：正常",
            temperature=0,
            # 推理型模型（如商汤 deepseek-flash）会先花 token 输出 reasoning，
            # 100 会在 reasoning 中途被截断、content 为空 → 误判连接失败。
            # 给足预算，确保最终文本能产出。
            max_tokens=1024,
            json_mode=False,
            user_id=None,
        )
        return {
            "ok": True,
            "elapsed_ms": round((time.time() - t0) * 1000),
            "model": model,
            "base_url": base,
            "response": resp[:100],
        }
    except LLMError as e:
        return {"ok": False, "error": str(e), "model": model, "base_url": base}


def test_connection(user_id: int) -> dict:
    """快速测试当前生效配置是否能调通 LLM。"""
    cfg = _load_config(user_id)
    return test_config_direct(cfg["api_key"], cfg["base_url"], cfg["model"])


def test_preset(user_id: int, preset_id: int) -> dict:
    """测试某个渠道（不切换、不落库）。"""
    row = _preset_row(user_id, preset_id)
    try:
        key = _decrypt(row["api_key_enc"])
    except Exception:
        key = ""
    return test_config_direct(key, row["base_url"], row["model"])


def _selfcheck() -> int:
    """计价与峰谷判定回归（纯函数，不碰网络/DB）。契约：rc 0 全过。"""
    cases = fails = 0

    def chk(name: str, cond: bool) -> None:
        nonlocal cases, fails
        cases += 1
        if not cond:
            fails += 1
            print("  FAIL:", name)

    # 峰时判定：工作日 9-12 / 14-18
    chk("周三 10:00 峰时", _is_peak(datetime(2026, 10, 21, 10, 0)) is True)
    chk("周三 13:00 空闲", _is_peak(datetime(2026, 10, 21, 13, 0)) is False)
    chk("周三 15:00 峰时", _is_peak(datetime(2026, 10, 21, 15, 0)) is True)
    chk("周三 18:00 空闲(右开)", _is_peak(datetime(2026, 10, 21, 18, 0)) is False)
    chk("周六 10:00 空闲", _is_peak(datetime(2026, 10, 24, 10, 0)) is False)

    # 模型家族
    chk("v4-pro → pro", _price_family("deepseek-v4-pro") == "pro")
    chk("deepseek-chat → flash", _price_family("deepseek-chat") == "flash")

    # 费用：pro 峰时 1M 输入(未命中)+1M 输出 = 9.0 + 27.0 = 36 元
    c, peak = _est_cost_yuan("deepseek-v4-pro", 1_000_000, 1_000_000, 0,
                             datetime(2026, 10, 21, 10, 0))
    chk("pro 峰时 1M+1M = ¥36", abs(c - 36.0) < 1e-6 and peak == 1)
    # 空闲半价
    c2, peak2 = _est_cost_yuan("deepseek-v4-pro", 1_000_000, 1_000_000, 0,
                               datetime(2026, 10, 21, 22, 0))
    chk("pro 空闲 1M+1M = ¥18", abs(c2 - 18.0) < 1e-6 and peak2 == 0)
    # 缓存命中：1M 全命中 → 仅命中价
    c3, _ = _est_cost_yuan("deepseek-v4-pro", 1_000_000, 0, 1_000_000,
                           datetime(2026, 10, 21, 10, 0))
    chk("pro 峰时 1M 全缓存命中 = ¥0.30", abs(c3 - 0.30) < 1e-6)
    # 命中数不得超过 prompt
    c4, _ = _est_cost_yuan("deepseek-v4-pro", 0, 0, 999)
    chk("命中数超 prompt 不产生负值", c4 >= 0)
    # flash 价格
    c5, _ = _est_cost_yuan("deepseek-chat", 1_000_000, 1_000_000, 0,
                           datetime(2026, 10, 21, 10, 0))
    chk("flash 峰时 1M+1M = ¥10", abs(c5 - 10.0) < 1e-6)

    print("[SELFTEST] SUMMARY cases=%d failures=%d" % (cases, fails))
    return 0 if fails == 0 else 1


if __name__ == "__main__":
    import sys
    sys.exit(_selfcheck() if "--selfcheck" in sys.argv else 0)
