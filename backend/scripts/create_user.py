"""用户管理 CLI —— 引导首个管理员 & 日常建号

用法：
  # 首次引导（数据库无用户时，自动设为管理员）：
  python scripts/create_user.py admin <用户名>
  # 然后交互输入密码

  # 普通建号（需已有管理员，但其实 CLI 直连 DB 不校验，由运维在服务器执行）：
  python scripts/create_user.py <用户名>
  # 普通用户，is_admin=0

  # 指定管理员：
  python scripts/create_user.py --admin <用户名>

  # 重置密码：
  python scripts/create_user.py --reset <用户名>

  # 重新生成同步令牌：
  python scripts/create_user.py --new-token <用户名>

  # 列出用户：
  python scripts/create_user.py --list

注意：在服务器 backend/ 目录下运行（确保 .env 已配置 JWT_SECRET/LLM_ENC_KEY）。
"""
from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

# 确保能 import app.*（脚本从 backend/ 运行）
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.auth import generate_sync_token, hash_password, verify_password  # noqa: E402
from app.db import get_conn, init_db  # noqa: E402


def user_count(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]


def create(username: str, is_admin: bool) -> None:
    pwd = getpass.getpass(f"为 {username} 设置密码: ")
    if len(pwd) < 6:
        print("密码至少 6 位")
        sys.exit(1)
    pwd2 = getpass.getpass("确认密码: ")
    if pwd != pwd2:
        print("两次密码不一致")
        sys.exit(1)

    conn = get_conn()
    try:
        if conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
            print(f"用户名 {username} 已存在")
            sys.exit(1)
        # 数据库无任何用户时，首个自动为管理员
        auto_admin = user_count(conn) == 0
        final_admin = is_admin or auto_admin
        conn.execute(
            "INSERT INTO users (username, password_hash, is_admin, sync_token) "
            "VALUES (?, ?, ?, ?)",
            (username, hash_password(pwd), 1 if final_admin else 0, generate_sync_token()),
        )
        conn.commit()
        kind = "管理员" if final_admin else "普通用户"
        print(f"\n✓ 已创建{kind}：{username}")
        row = conn.execute(
            "SELECT sync_token FROM users WHERE username = ?", (username,)
        ).fetchone()
        print(f"  券商同步令牌(sync_token): {row['sync_token']}")
        print("  （小软件 broker_sync/.env 的 BROKER_SYNC_TOKEN 填此值）")
    finally:
        conn.close()


def reset_password(username: str) -> None:
    pwd = getpass.getpass(f"为 {username} 设置新密码: ")
    if len(pwd) < 6:
        print("密码至少 6 位")
        sys.exit(1)
    conn = get_conn()
    try:
        cur = conn.execute(
            "UPDATE users SET password_hash = ? WHERE username = ?",
            (hash_password(pwd), username),
        )
        conn.commit()
        if cur.rowcount == 0:
            print(f"用户 {username} 不存在")
            sys.exit(1)
        print(f"✓ 已重置 {username} 的密码")
    finally:
        conn.close()


def new_token(username: str) -> None:
    token = generate_sync_token()
    conn = get_conn()
    try:
        cur = conn.execute(
            "UPDATE users SET sync_token = ? WHERE username = ?", (token, username)
        )
        conn.commit()
        if cur.rowcount == 0:
            print(f"用户 {username} 不存在")
            sys.exit(1)
        print(f"✓ {username} 的新同步令牌: {token}")
    finally:
        conn.close()


def list_users() -> None:
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT id, username, is_admin, sync_token, created_at FROM users ORDER BY id"
        ).fetchall()
    finally:
        conn.close()
    if not rows:
        print("（无用户，首个创建的将自动成为管理员）")
        return
    print(f"{'ID':<4} {'用户名':<16} {'角色':<6} {'同步令牌':<28} {'创建时间'}")
    for r in rows:
        print(
            f"{r['id']:<4} {r['username']:<16} "
            f"{'管理员' if r['is_admin'] else '普通':<6} "
            f"{r['sync_token']:<28} {r['created_at']}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="用户管理 CLI")
    parser.add_argument("--admin", action="store_true", help="创建为管理员")
    parser.add_argument("--reset", metavar="USERNAME", help="重置密码")
    parser.add_argument("--new-token", metavar="USERNAME", help="重新生成同步令牌")
    parser.add_argument("--list", action="store_true", help="列出所有用户")
    parser.add_argument("username", nargs="?", help="要创建的用户名")
    args = parser.parse_args()

    init_db()

    if args.list:
        list_users()
        return
    if args.reset:
        reset_password(args.reset)
        return
    if args.new_token:
        new_token(args.new_token)
        return
    if not args.username:
        parser.error("需要用户名，或使用 --list/--reset/--new-token")
    create(args.username, args.admin)


if __name__ == "__main__":
    main()
