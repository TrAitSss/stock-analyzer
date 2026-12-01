"""应用配置"""
import os
import socket
from pathlib import Path

from dotenv import load_dotenv

# 全局 socket 兜底超时（60s）：akshare 内部 requests 多数无 timeout 参数，
# 海外服务器访问东财被掐时会永久挂起（线程/任务吊死）。此设置对整个进程生效。
socket.setdefaulttimeout(60)

BASE_DIR = Path(__file__).resolve().parent.parent  # backend/app

# 加载 backend/.env（JWT_SECRET / LLM_ENC_KEY / CORS_ORIGINS / DeepSeek 等均在此）
# .env 位于 backend/（即 BASE_DIR 的上一级）
load_dotenv(BASE_DIR.parent / ".env")
CACHE_DIR = BASE_DIR / "cache"
CACHE_DIR.mkdir(exist_ok=True)

# 数据缓存有效期（天）
CACHE_TTL_DAYS = 1

# API 配置
API_HOST = os.getenv("API_HOST", "0.0.0.0")
API_PORT = int(os.getenv("API_PORT", "8000"))

# ============ 多用户认证 ============
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)
# SQLite 单文件（与旧版位置一致：backend/app/watchlist.db）；可用 DB_PATH 环境变量覆盖
DB_PATH = Path(os.getenv("DB_PATH", str(BASE_DIR / "watchlist.db")))

JWT_SECRET = os.getenv("JWT_SECRET", "")
JWT_ALGORITHM = "HS256"
AUTH_COOKIE_NAME = "stock_auth"
AUTH_COOKIE_MAX_AGE = int(os.getenv("AUTH_COOKIE_MAX_AGE", "7")) * 86400  # 秒

# LLM API Key 对称加密密钥（Fernet）
LLM_ENC_KEY = os.getenv("LLM_ENC_KEY", "")

# 股票后台「同步到服务器」时写给 arena 的共享渠道文件（arena 热读取）
ARENA_LLM_FILE = Path(
    os.getenv("ARENA_LLM_FILE", str(DATA_DIR / "llm_active.json"))
)

# 股林大会静态数据目录（只读）：生产 /www/wwwroot/arena/site/data，本地不存在时容错
ARENA_SITE_DATA = Path(
    os.getenv("ARENA_SITE_DATA", "/www/wwwroot/arena/site/data")
)

# CORS 允许来源（httpOnly Cookie 必须指定具体 origin，逗号分隔）
CORS_ORIGINS = [
    o.strip() for o in os.getenv("CORS_ORIGINS", "https://stock.yami.ink").split(",")
    if o.strip()
]
