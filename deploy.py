"""一键部署 stock-analyzer 多用户版到生产服务器（宝塔 + systemd）

凭据从环境变量读取（与 yami-portal/deploy.py 同风格）：
  SERVER_HOST  服务器 IP（默认 191.40.37.246）
  SERVER_USER  SSH 用户（默认 root）
  SERVER_PWD   SSH 密码（必填）

用法：
  $env:SERVER_PWD="xxxxx"; python deploy.py

本脚本做以下事（全部非交互）：
  1. SFTP 上传 app/（排除 __pycache__/cache/ml_models/watchlist.db）、scripts/、requirements.txt、frontend/dist/
  2. 追加 .env 多用户段（JWT_SECRET/LLM_ENC_KEY/CORS_ORIGINS/AUTH_COOKIE_MAX_AGE，幂等：已存在则跳过）
  3. 停服 → 备份并删 app/watchlist.db → .venv pip install -r requirements.txt → 启服
  4. 清 nginx proxy_cache 并 reload
  5. 验证服务状态 + 401 + 前端可达

注：首个 admin 账号需人工建（create_user.py 用 getpass 需 tty），脚本末尾打印命令。
"""
import os
import sys
import paramiko

HOST = os.environ.get("SERVER_HOST", "191.40.37.246")
USER = os.environ.get("SERVER_USER", "root")
PWD = os.environ.get("SERVER_PWD")
if not PWD:
    print("[err] 请设置环境变量 SERVER_PWD（SSH 密码）"); sys.exit(1)

LOCAL_ROOT = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.join(LOCAL_ROOT, "backend")
FRONTEND_DIST = os.path.join(LOCAL_ROOT, "frontend", "dist")

REMOTE_BACKEND = "/www/wwwroot/stock-analyzer-backend"
REMOTE_FRONTEND = "/www/wwwroot/stock-analyzer"
VENV_PIP = f"{REMOTE_BACKEND}/.venv/bin/pip"
VENV_PY = f"{REMOTE_BACKEND}/.venv/bin/python"

# app/ 下不上传的项（运行时数据/缓存/编译产物/本地 db）
APP_EXCLUDE_DIRS = {"__pycache__", "cache", "ml_models"}
APP_EXCLUDE_FILES = {"watchlist.db"}

# 多用户 .env 追加段（与本地 backend/.env 一致，DEEPSEEK_API_KEY 服务器已有不覆盖）
ENV_MULTIUSER = """
# ============ 多用户认证配置 ============
# JWT 签名密钥
JWT_SECRET=XZTXODSv_K7vYPFrPvyj3fA8gG3Wrj6_wElYAXmMevMKnIMTbkrr_8wMkN1zfnkb
# LLM API Key 加密密钥（Fernet）
LLM_ENC_KEY=H4DhxfynBthqgzav42Qd1By89QQa9n_RxROOhHnGuwQ=
# 允许的前端来源
CORS_ORIGINS=https://stock.yami.ink,http://localhost:3001
# Cookie 有效期（天）
AUTH_COOKIE_MAX_AGE=7
"""


def run(ssh, cmd, timeout=300):
    _, out, err = ssh.exec_command(cmd, timeout=timeout)
    return out.channel.recv_exit_status(), out.read().decode("utf-8", "replace"), err.read().decode("utf-8", "replace")


def sftp_mkdirs(sftp, remote_dir):
    """逐级创建远程目录（已存在则跳过）。"""
    parts = remote_dir.strip("/").split("/")
    cur = ""
    for p in parts:
        cur += "/" + p
        try:
            sftp.stat(cur)
        except FileNotFoundError:
            sftp.mkdir(cur)


def sftp_put_tree(sftp, local_dir, remote_dir, exclude_dirs=(), exclude_files=()):
    """递归上传本地目录到远程，返回上传文件计数。"""
    count = 0
    sftp_mkdirs(sftp, remote_dir)
    for root, dirs, files in os.walk(local_dir):
        dirs[:] = [d for d in dirs if d not in exclude_dirs]
        rel = os.path.relpath(root, local_dir).replace("\\", "/")
        rdir = remote_dir if rel == "." else f"{remote_dir}/{rel}"
        if rel != ".":
            sftp_mkdirs(sftp, rdir)
        for f in files:
            if f in exclude_files:
                continue
            lp = os.path.join(root, f)
            rp = f"{rdir}/{f}"
            sftp.put(lp, rp)
            count += 1
    return count


def main():
    print("=== 连接服务器 ===")
    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    ssh.connect(HOST, username=USER, password=PWD, timeout=15)
    sftp = ssh.open_sftp()
    print(f"  已连接 {USER}@{HOST}")

    # ---------- 1. 上传文件 ----------
    print("\n=== 1. 上传文件 ===")
    n = sftp_put_tree(sftp, os.path.join(BACKEND, "app"),
                      f"{REMOTE_BACKEND}/app",
                      exclude_dirs=APP_EXCLUDE_DIRS, exclude_files=APP_EXCLUDE_FILES)
    print(f"  app/     -> {n} 文件")

    n = sftp_put_tree(sftp, os.path.join(BACKEND, "scripts"),
                      f"{REMOTE_BACKEND}/scripts")
    print(f"  scripts/ -> {n} 文件")

    sftp.put(os.path.join(BACKEND, "requirements.txt"),
             f"{REMOTE_BACKEND}/requirements.txt")
    print("  requirements.txt -> ok")

    # 前端 dist：先清远程 assets/ 旧文件再上传，避免残留旧 hash 文件
    print("  清理远程前端 assets/ ...")
    run(ssh, f"rm -rf {REMOTE_FRONTEND}/assets && mkdir -p {REMOTE_FRONTEND}/assets")
    n = sftp_put_tree(sftp, FRONTEND_DIST, REMOTE_FRONTEND)
    print(f"  dist/    -> {n} 文件")

    # ---------- 2. 追加 .env 多用户段 ----------
    print("\n=== 2. 同步 .env 多用户段 ===")
    rc, cur_env, _ = run(ssh, f"cat {REMOTE_BACKEND}/.env 2>/dev/null")
    if "JWT_SECRET=" in cur_env:
        print("  服务器 .env 已含 JWT_SECRET，跳过")
    else:
        # 备份后用 SFTP 直接写回（避免 shell 转义问题）
        run(ssh, f"cp {REMOTE_BACKEND}/.env {REMOTE_BACKEND}/.env.bak-multiuser")
        new_env = cur_env
        if not new_env.endswith("\n"):
            new_env += "\n"
        new_env += ENV_MULTIUSER
        with sftp.open(f"{REMOTE_BACKEND}/.env", "w") as f:
            f.write(new_env)
        rc, chk, _ = run(ssh, f"cat {REMOTE_BACKEND}/.env")
        has = all(k in chk for k in ("JWT_SECRET=", "LLM_ENC_KEY=", "CORS_ORIGINS=", "AUTH_COOKIE_MAX_AGE="))
        print(f"  已追加多用户段，校验：{'OK' if has else 'FAIL'}")
        if not has:
            print(chk); sys.exit(1)

    sftp.close()

    # ---------- 3. 停服 → 备份删库 → pip install → 启服 ----------
    print("\n=== 3. 停服 ===")
    rc, o, _ = run(ssh, "systemctl stop stock-analyzer.service && echo stopped")
    print(f"  {o.strip()}")

    print("=== 4. 备份并删除 app/watchlist.db ===")
    rc, o, _ = run(ssh,
        f"cd {REMOTE_BACKEND}/app && "
        "if [ -f watchlist.db ]; then "
        "cp watchlist.db watchlist.db.bak-$(date +%Y%m%d_%H%M%S) && rm -f watchlist.db && echo 'backed up + removed'; "
        "else echo 'no db, skip'; fi")
    print(f"  {o.strip()}")

    print("=== 5. .venv pip install -r requirements.txt ===")
    rc, o, e = run(ssh, f"cd {REMOTE_BACKEND} && {VENV_PIP} install -r requirements.txt 2>&1 | tail -8", timeout=600)
    print(o.strip())
    if rc != 0:
        print(f"[err] pip install 失败 rc={rc}: {e[:300]}"); sys.exit(1)

    print("\n=== 6. 启服 ===")
    rc, o, _ = run(ssh, "systemctl start stock-analyzer.service && echo started")
    print(f"  {o.strip()}")
    run(ssh, "sleep 3", timeout=8)

    # ---------- 7. 清 nginx 缓存 ----------
    print("\n=== 7. 清 nginx proxy_cache + reload ===")
    rc, o, _ = run(ssh, "rm -rf /www/server/nginx/proxy_cache_dir/* && nginx -s reload && echo cache-cleared")
    print(f"  {o.strip()}")

    # ---------- 8. 验证 ----------
    print("\n=== 8. 验证 ===")
    rc, o, _ = run(ssh, "systemctl is-active stock-analyzer.service")
    print(f"  service active: {o.strip()}")

    rc, o, _ = run(ssh, "curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8002/api/auth/me")
    print(f"  localhost:8002/api/auth/me (未登录) -> {o.strip()} (期望 401)")

    rc, o, _ = run(ssh, "curl -s -o /dev/null -w '%{http_code}' https://stock.yami.ink/")
    print(f"  https://stock.yami.ink/ (前端) -> {o.strip()} (期望 200)")

    rc, o, _ = run(ssh, "curl -s -o /dev/null -w '%{http_code}' https://stock.yami.ink/api/auth/me")
    print(f"  https://stock.yami.ink/api/auth/me (未登录) -> {o.strip()} (期望 401)")

    print("\n=== journalctl 最近 30 行 ===")
    rc, o, _ = run(ssh, "journalctl -u stock-analyzer.service -n 30 --no-pager")
    print(o)

    ssh.close()

    # ---------- 9. 引导手动建 admin ----------
    print("\n=== 9. 接下来：手动创建首个 admin ===")
    print("create_user.py 用 getpass 需 tty，请在你的终端 SSH 进服务器手动跑：\n")
    print("  ssh root@191.40.37.246")
    print(f"  cd {REMOTE_BACKEND}")
    print("  .venv/bin/python scripts/create_user.py <你的用户名>")
    print("  # 然后输入两次密码（首个用户自动成为管理员）\n")
    print("建好后告诉我，我来验证登录。")


if __name__ == "__main__":
    main()
