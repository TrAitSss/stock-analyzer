"""客户端配置（PyInstaller 打包时由 build_exe.py 生成，可被 .env 环境变量覆盖）

优先级：环境变量（SYNC_SERVER_URL / SYNC_TOKEN / XIADAN_PATH）> 本文件。

同步令牌请勿硬编码为固定值：每用户在网页「设置」页有独立的随机令牌，
打包 exe 时用 --sync-token 传入（见 build_exe.py），运行期也可用环境变量覆盖。
"""
import os

# 默认 https（生产反代），避免持仓/令牌走明文 http
SERVER_URL = os.environ.get("SYNC_SERVER_URL", "https://stock.yami.ink")
# 留空则运行时报错提示获取（见 sync.py upload 前的校验）
SYNC_TOKEN = os.environ.get("SYNC_TOKEN", "")
XIADAN_PATH = os.environ.get("XIADAN_PATH", "C:\\同花顺\\xiadan.exe")
