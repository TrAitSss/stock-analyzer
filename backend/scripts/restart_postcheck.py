#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每日 03:30 重启后的探活（2026-10-17 ADR-078 P0-4，蜂群运维官 P0-3）。

背景：03:30 systemctl restart 是全系统唯一的进程级自愈动作（解内存泄漏 +
ADR-074 挂死线程回收的前提），但此前只是裸 restart——成败无人验证。若
init_db() 因磁盘满/DB 损坏抛错，进程退出后无人知道，直到有人打开网站。

本脚本 03:35 跑，两项断言：
  ① systemctl is-active == active
  ② 本机 8002 的鉴权路由返回 401（= 服务已起且鉴权生效；与 stock-server-ops
     SKILL 的就绪判据一致——本项目无 /health 路由）
失败 → 推微信告警（含失败细节）；成功 → 静默（不制造噪音，心跳由
learning_monitor 每日负责）。纯标准库 + 只读，无副作用。
"""
import json
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

BE = '/www/wwwroot/stock-analyzer-backend'
READY_URL = 'http://127.0.0.1:8002/api/dca/signal'


def _push(title, desp):
    """Server酱投递（读 backend 根目录 monitor_alerts.json 的 sendkey）。"""
    try:
        with open(BE + '/monitor_alerts.json', encoding='utf-8') as f:
            key = (json.load(f).get('serverchan_sendkey') or '').strip()
        if not key:
            return False, 'sendkey 为空'
        data = urllib.parse.urlencode({'title': title, 'desp': desp}).encode('utf-8')
        req = urllib.request.Request('https://sctapi.ftqq.com/%s.send' % key, data=data)
        with urllib.request.urlopen(req, timeout=15) as r:
            return True, 'HTTP %d' % r.status
    except Exception as e:
        # 不回传原始异常文本：urllib 异常常含完整 URL，URL 内嵌 sendkey；
        # 打印到 stdout 会进宝塔任务日志（持久文件）→ 明文凭据落盘（2026-10-18 蜂群安全审查）
        return False, type(e).__name__


def main():
    problems = []
    st = '?'
    try:
        o = subprocess.run(['systemctl', 'is-active', 'stock-analyzer.service'],
                           capture_output=True, text=True, timeout=10)
        st = (o.stdout or '').strip() or (o.stderr or '').strip()
        if st != 'active':
            problems.append('systemctl is-active = %r（应为 active）' % st)
    except Exception as e:
        problems.append('systemctl 检查异常: %s' % e)

    code = None
    try:
        try:
            urllib.request.urlopen(urllib.request.Request(READY_URL), timeout=8)
            code = 200   # 未鉴权就返回 200 = 鉴权被绕过，异常
        except urllib.error.HTTPError as he:
            code = he.code
        except Exception:
            code = 0     # 连不上
        if code != 401:
            problems.append('就绪判据 %s 返回 %s（应为 401；0=连不上）' % (READY_URL, code))
    except Exception as e:
        problems.append('就绪探测异常: %s' % e)

    print('POSTCHECK: service=%s http=%s problems=%s' % (st, code, problems or '无'))
    if not problems:
        return 0
    ok, msg = _push('🚑 03:30 重启后探活失败（%d 项）' % len(problems),
                    '\n'.join('- ' + p for p in problems) +
                    '\n\n建议：ssh 上机看 journalctl -u stock-analyzer --since "10 min ago"')
    print('PUSH: %s（%s）' % ('sent' if ok else 'failed', msg))
    return 1


if __name__ == '__main__':
    sys.exit(main())
