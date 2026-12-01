#!/usr/bin/env bash
# 多用户化部署脚本（在服务器上运行）
#
# 用途：把单用户版升级到多用户版。清空旧 watchlist.db（旧表无 user_id 列，
#       IF NOT EXISTS 不会改造），安装新依赖，引导首个 admin，重启服务。
#
# 运行方式（在服务器 backend/ 目录）：
#   bash scripts/deploy_multiuser.sh [admin用户名]
#
# 前置：SFTP 已上传新的 backend/app/ + scripts/ + requirements.txt，
#       且 backend/.env 已含 JWT_SECRET / LLM_ENC_KEY / CORS_ORIGINS / AUTH_COOKIE_MAX_AGE。
#
# 数据迁移策略：清空重来（用户决策）。旧 watchlist.db 会备份为 .bak.时间戳。
set -euo pipefail

ADMIN_USER="${1:-admin}"
HERE="$(cd "$(dirname "$0")" && pwd)"
BACKEND_DIR="$(cd "$HERE/.." && pwd)"
cd "$BACKEND_DIR"

SERVICE_NAME="stock-analyzer"
DB_PATH="app/watchlist.db"
VENV_PY="${VENV_PY:-.venv/bin/python}"   # 服务器 venv python；无 venv 则用 python3
NGINX_CACHE_DIR="/www/server/nginx/proxy_cache_dir"

echo "=== 多用户化部署 ==="
echo "backend dir : $BACKEND_DIR"
echo "admin 用户  : $ADMIN_USER"
echo "venv python : $VENV_PY"
echo

# ---- 1. 校验 .env 关键变量 ----
echo "[1/6] 校验 .env..."
if [ ! -f .env ]; then
  echo "✗ 未找到 backend/.env，请先上传含 JWT_SECRET/LLM_ENC_KEY/CORS_ORIGINS 的 .env" >&2
  exit 1
fi
for var in JWT_SECRET LLM_ENC_KEY CORS_ORIGINS AUTH_COOKIE_MAX_AGE; do
  if ! grep -q "^${var}=" .env; then
    echo "✗ .env 缺少 ${var}" >&2
    exit 1
  fi
done
echo "  ✓ .env 关键变量齐全"

# ---- 2. 停服务 ----
echo "[2/6] 停止服务 $SERVICE_NAME..."
systemctl stop "$SERVICE_NAME" 2>/dev/null || echo "  (服务未运行或不存在，忽略)"

# ---- 3. 备份并清空旧 DB（清空重来） ----
echo "[3/6] 备份并清空旧 watchlist.db..."
if [ -f "$DB_PATH" ]; then
  BAK="${DB_PATH}.bak.$(date +%Y%m%d%H%M%S)"
  mv "$DB_PATH" "$BAK"
  echo "  ✓ 旧库已备份为 $BAK"
else
  echo "  (无旧库，跳过)"
fi

# ---- 4. 安装新依赖 ----
echo "[4/6] 安装依赖（pyjwt/bcrypt/cryptography/slowapi）..."
if [ -x "$VENV_PY" ]; then
  "$VENV_PY" -m pip install -r requirements.txt
else
  echo "  (未找到 $VENV_PY，回退到 python3)"
  python3 -m pip install -r requirements.txt
fi
echo "  ✓ 依赖安装完成"

# ---- 5. 引导首个 admin（交互） ----
echo "[5/6] 创建首个管理员..."
echo "  ────────────────────────────────────────────"
echo "  请在下方提示输入 $ADMIN_USER 的密码（至少6位）"
echo "  ────────────────────────────────────────────"
if [ -x "$VENV_PY" ]; then
  "$VENV_PY" scripts/create_user.py "$ADMIN_USER"
else
  python3 scripts/create_user.py "$ADMIN_USER"
fi
echo "  ✓ 首个管理员已创建"
echo
echo "  记住：每位家人需在自己的 broker_sync/.env 里把 BROKER_SYNC_TOKEN"
echo "  改成「设置」页显示的自己的同步令牌（per-user）。"
echo

# ---- 6. 启动服务 + 清 nginx 缓存 ----
echo "[6/6] 启动服务并刷新 nginx..."
systemctl start "$SERVICE_NAME"
sleep 2
systemctl status "$SERVICE_NAME" --no-pager | head -5 || true

if [ -d "$NGINX_CACHE_DIR" ]; then
  rm -rf "${NGINX_CACHE_DIR:?}"/*
  nginx -s reload 2>/dev/null || echo "  (nginx reload 跳过)"
  echo "  ✓ nginx 缓存已清并 reload"
else
  echo "  (未找到 $NGINX_CACHE_DIR，跳过缓存清理)"
fi

echo
echo "=== 部署完成 ==="
echo "前端: https://stock.yami.ink"
echo "后端: http://127.0.0.1:8002 (本地)"
echo "用 $ADMIN_USER 登录后，到「设置」tab 管理用户/重置同步令牌。"
