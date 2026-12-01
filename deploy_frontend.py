"""仅部署前端 dist/ - 使用 SFTP 避免 stdin 管道在大文件时断连"""
import os
import sys
import io
import tarfile
import paramiko
from pathlib import Path

HOST = "191.40.37.246"
USER = "root"
PWD = os.environ.get("SERVER_PWD", "")
if not PWD:
    print("ERROR: 请先设置 $env:SERVER_PWD"); sys.exit(1)

PROJECT = Path(__file__).parent
FRONTEND_DIST = PROJECT / "frontend" / "dist"
REMOTE_FRONTEND = "/www/wwwroot/stock-analyzer"
NGINX_PORT = 8080
BACKEND_PORT = 8002


def make_tar(local: Path) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for item in local.iterdir():
            tar.add(str(item), arcname=item.name)
    return buf.getvalue()


def main():
    print(f"=== 仅部署前端到 {HOST} (SFTP 模式) ===")
    c = paramiko.SSHClient()
    c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    c.connect(HOST, username=USER, password=PWD, timeout=20)
    c.get_transport().set_keepalive(10)
    print("[0] 已连接")

    # 清空前端目录
    print("[1] 清空前端目录...")
    _i, o, e = c.exec_command(f"rm -rf {REMOTE_FRONTEND} && mkdir -p {REMOTE_FRONTEND}", timeout=30)
    o.read(); e.read()
    print("    已清空")

    # 打包前端
    print("[2] 打包前端 dist/...")
    data = make_tar(FRONTEND_DIST)
    print(f"    打包: {len(data)//1024}KB")

    # SFTP 上传 tar 到 /tmp
    print("[3] SFTP 上传 tar 到 /tmp/frontend.tar.gz...")
    sftp = c.open_sftp()
    remote_tar = "/tmp/frontend.tar.gz"
    # 分块写入 SFTP 文件
    with sftp.file(remote_tar, "wb") as f:
        chunk_size = 64 * 1024
        for i in range(0, len(data), chunk_size):
            f.write(data[i:i + chunk_size])
            if (i // chunk_size) % 10 == 0:
                print(f"    已上传 {i//1024}KB / {len(data)//1024}KB")
    sftp.close()
    print(f"    SFTP 上传完成: {len(data)//1024}KB")

    # SSH 解压
    print("[4] 服务器端解压...")
    _i, o, e = c.exec_command(
        f"cd {REMOTE_FRONTEND} && tar xzf {remote_tar} && rm {remote_tar} && echo DONE",
        timeout=60,
    )
    out = o.read().decode(); err = e.read().decode()
    print(f"    解压: {out.strip()}")
    if err.strip():
        print(f"    WARN: {err.strip()}")

    # 检查后端服务状态（之前已部署后端）
    print("[5] 检查后端服务状态...")
    _i, o, e = c.exec_command("systemctl is-active stock-analyzer.service", timeout=10)
    status = o.read().decode().strip()
    print(f"    stock-analyzer.service: {status}")
    if status != "active":
        print("    尝试重启...")
        _i, o, e = c.exec_command("systemctl restart stock-analyzer.service && sleep 3 && systemctl is-active stock-analyzer.service", timeout=30)
        print(f"    重启后: {o.read().decode().strip()}")

    # nginx reload (配置应该还在)
    print("[6] nginx reload...")
    _i, o, e = c.exec_command("nginx -t 2>&1 && nginx -s reload && echo OK", timeout=15)
    print(f"    {o.read().decode().strip()}")

    # 验证
    print("[7] 验证...")
    _i, o, e = c.exec_command(f"ss -lntp | grep -E ':{BACKEND_PORT}|:{NGINX_PORT}'")
    print(f"    端口:\n{o.read().decode().strip()}")
    _i, o, e = c.exec_command(f"curl -s -o /dev/null -w '%{{http_code}}' http://127.0.0.1:{NGINX_PORT}/")
    print(f"    前端首页: HTTP {o.read().decode().strip()}")
    _i, o, e = c.exec_command(f"curl -s -o /dev/null -w '%{{http_code}}' http://127.0.0.1:{NGINX_PORT}/api/broker/positions")
    print(f"    /api/broker/positions: HTTP {o.read().decode().strip()}")

    c.close()
    print(f"\n=== 前端部署完成! 访问: http://{HOST}:{NGINX_PORT} ===")


if __name__ == "__main__":
    main()
