# -*- coding: utf-8 -*-
"""Server酱 微信推送（2026-09-01 Phase2 · 2026-10-23 ADR-079 每日两条制）

- push_daily_recommend()：每日 9:45 盘前简报 = 市场环境 + 今日 AI 审股（带数据）+ 周内位置 + 定投
- push_daily_report()：  每日 17:30 收市日报 = 市场 + 持仓评估（合并进来，原 17:00
  portfolio_report 独立推送退役）+ 扫描 + 战绩 + 学习 + 系统状态 + LLM 成本

额度背景（ADR-079）：Server酱免费档每天 5 条。原三条固定推送 + 学习心跳（周一）
= 4~5 条/天，贴死限额，真告警会被挤掉。现固定 2 条，心跳融进日报「系统状态」——
日报本身就是送达证明；哪天日报没来，用户自然会察觉监控死没死。

配置：monitor_alerts.json 的 serverchan_sendkey（与持仓评估推送同源）。
纯 DB 聚合，零 LLM 成本；文件 marker 防重复（每日期种一个）。
"""
import json
import logging
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

from app.core.config import CACHE_DIR
from app.services.player_view import views_for
from app.db import get_conn
from app.services.weekday_effect import weekday_push_lines, weekday_warn_line
from app.services.dca_advisor import dca_push_lines

logger = logging.getLogger("app.services.push")

# 配置路径：生产在 backend 根目录（与 portfolio_report.py 同），本地开发兜底当前目录
_CONFIG_FILES = [
    Path("/www/wwwroot/stock-analyzer-backend/monitor_alerts.json"),
    Path("monitor_alerts.json"),
]

_VERDICT_ICON = {"BUY": "🟢 建议关注", "HOLD": "🟡 持有观望", "SELL": "🔴 注意风险"}

_SOURCE_NAMES = {"ml": "机器学习", "combined": "综合诊断", "tech": "技术面",
                 "news": "新闻面", "fund": "基本面", "ai": "AI研判", "pick": "每日选股"}


def _load_sendkey() -> str:
    for p in _CONFIG_FILES:
        try:
            if p.exists():
                d = json.loads(p.read_text(encoding="utf-8"))
                return d.get("serverchan_sendkey") or ""
        except Exception:
            pass
    return ""


def record_push(title: str, body: str, ok: bool, msg: str, kind: str = "") -> None:
    """推送留痕（2026-09-19 修 BUG-1）：标题+正文全量落 push_history。

    此前只记 sent/msg，正文零留痕 —— 导致「周四五弱势 banner / BUY 警告行 / 定投块」
    这类内容事后一律无法核对，发错了也追不回。留痕失败不抛异常（不阻断推送主流程）。
    """
    try:
        conn = get_conn()
        try:
            conn.execute(
                "INSERT INTO push_history (date, kind, title, body, ok, msg) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (datetime.now().strftime("%Y-%m-%d"), kind, title, body,
                 1 if ok else 0, (msg or "")[:200]),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception as e:
        logger.warning("[推送] 留痕写入失败（不影响推送）: %s", e)


def _post(title: str, body: str) -> tuple[bool, str]:
    """实际投递（Server 酱）。与留痕解耦，便于 _send 统一记录成败。"""
    key = _load_sendkey()
    if not key:
        return False, "Server酱 SendKey 未配置"
    data = urllib.parse.urlencode({"title": title, "desp": body}).encode()
    url = f"https://sctapi.ftqq.com/{key}.send"
    try:
        resp = urllib.request.urlopen(
            urllib.request.Request(url, data=data), timeout=15
        ).read().decode("utf-8", "replace")
        ok = '"code":0' in resp
        return ok, ("OK" if ok else resp[:120])
    except Exception as e:
        return False, str(e)


def _send(title: str, body: str, kind: str = "") -> tuple[bool, str]:
    """投递 + 留痕（正文落 push_history，成败均记）。"""
    ok, msg = _post(title, body)
    record_push(title, body, ok, msg, kind)
    return ok, msg


def _marker(kind: str, date: str) -> Path:
    return CACHE_DIR / f"push_{kind}_{date}.done"


def _claim(kind: str, date: str) -> None:
    try:
        _marker(kind, date).parent.mkdir(parents=True, exist_ok=True)
        _marker(kind, date).write_text(datetime.now().strftime("%Y-%m-%d %H:%M:%S"), encoding="utf-8")
    except Exception:
        pass


def _claimed(kind: str, date: str) -> bool:
    return _marker(kind, date).exists()


def _market_section(conn, asof_today: bool = True) -> list[str]:
    """市场环境（ADR-079 新板块）：上证/沪深300 最新涨跌 + 连续下跌天数 + 趋势。

    asof_today=True 取 ≤今日最新（盘前简报 = 昨收盘）；False 同义（预留）。
    软失败：任何查询异常返回空列表，整块不展示。
    """
    try:
        lines = ["■ 市场环境"]
        for sym, label in (("000001IDX", "上证"), ("000300IDX", "沪深300")):
            row = conn.execute(
                "SELECT date, close, pct_chg FROM stock_daily_history "
                "WHERE symbol=? AND date<=? ORDER BY date DESC LIMIT 2",
                (sym, datetime.now().strftime("%Y-%m-%d")),
            ).fetchall()
            if not row:
                continue
            cur = row[0]
            pct = cur["pct_chg"]
            if pct is None and len(row) > 1 and row[1]["close"]:
                pct = (cur["close"] / row[1]["close"] - 1) * 100
            pct_s = f"{pct:+.2f}%" if pct is not None else "—"
            lines.append(f"{label} {cur['close']:.2f}（{pct_s} · {cur['date'][5:]}）")
        # 连续下跌天数（上证）：连续 pct_chg<0 的根数
        down = 0
        for r in conn.execute(
                "SELECT pct_chg FROM stock_daily_history WHERE symbol='000001IDX' "
                "AND pct_chg IS NOT NULL ORDER BY date DESC LIMIT 10"):
            if r["pct_chg"] < 0:
                down += 1
            else:
                break
        if down >= 3:
            lines.append(f"⚠ 连续第 {down} 日下跌，注意仓位")
        # 趋势（最近扫描众数）
        tr = conn.execute(
            "SELECT regime FROM scan_results WHERE date="
            "(SELECT MAX(date) FROM scan_results) AND regime IS NOT NULL LIMIT 100"
        ).fetchall()
        if tr:
            regime = max((r["regime"] for r in tr), key=lambda g: [x["regime"] for x in tr].count(g))
            m = {"trend_up": "上涨趋势", "range": "震荡整理", "trend_down": "下跌趋势"}
            lines.append(f"趋势：{m.get(regime, regime)}")
        return lines if len(lines) > 1 else []
    except Exception as e:
        logger.warning("[推送] 市场环境构建失败（跳过该板块）: %s", type(e).__name__)
        return []


def _llm_usage_line(conn, date: str) -> list[str]:
    """单行 LLM 用量（盘前简报用）：次数 / 入出 token / 失败数。"""
    try:
        r = conn.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(prompt_tokens),0) p, "
            "COALESCE(SUM(completion_tokens),0) c "
            "FROM llm_usage_log WHERE date(ts)=?", (date,),
        ).fetchone()
        try:
            f = conn.execute(
                "SELECT COUNT(*) n FROM llm_failures WHERE date(ts)=?", (date,)).fetchone()
            f_n = int(f["n"] or 0)
        except Exception:
            f_n = 0
        n = int(r["n"] or 0) if r else 0
        if not n:
            return [f"💰 LLM {date[5:]}：无成功调用" + (f" · 失败 {f_n} 次" if f_n else "")]
        line = (f"💰 LLM {date[5:]}：{n} 次 · 入{int(r['p']) / 1e4:.1f}万/"
                f"出{int(r['c']) / 1e4:.1f}万 tok")
        if f_n:
            line += f" · 失败 {f_n} 次"
        return [line]
    except Exception:
        return []


def _llm_cost_section(conn, today: str) -> list[str]:
    """LLM 成本（ADR-079）：今日调用/ token/ 估算费用 + 本月累计 + 失败次数。

    数据源 = llm_usage_log（成功）+ llm_failures（失败）。
    """
    try:
        f_n = 0
        last = None
        try:
            f_row = conn.execute(
                "SELECT COUNT(*) n FROM llm_failures WHERE date(ts)=?",
                (today,)).fetchone()
            f_n = int(f_row["n"] or 0) if f_row else 0
            if f_n:
                last = conn.execute(
                    "SELECT ts, caller, model, error FROM llm_failures "
                    "WHERE date(ts)=? ORDER BY id DESC LIMIT 1", (today,),
                ).fetchone()
        except Exception:
            f_n = 0

        rows = conn.execute(
            "SELECT caller, COUNT(*) n, SUM(prompt_tokens) p, SUM(completion_tokens) c, "
            "SUM(est_cost_yuan) cost FROM llm_usage_log "
            "WHERE date(ts)=? GROUP BY caller ORDER BY SUM(est_cost_yuan) DESC", (today,)
        ).fetchall()
        if not rows:
            if f_n:
                lines = [f"💰 今日 LLM：0 次成功 · 失败 {f_n} 次"]
                if last is not None:
                    lines.append(
                        f"最近：{last['ts'][11:16]} {last['caller']} · "
                        f"{(last['error'] or '')[:60]}")
                return lines
            return ["💰 今日 LLM：0 次调用（台账未启用或无调用）"]

        lines = ["💰 今日 LLM"]
        tot_cost = tot_n = tot_p = tot_c = 0
        for r in rows:
            lines.append(f"{r['caller']} {r['n']}次 · 入{int(r['p'] or 0) / 1e4:.1f}万/出{int(r['c'] or 0) / 1e4:.1f}万tok")
            tot_n += r["n"]; tot_p += int(r["p"] or 0); tot_c += int(r["c"] or 0)
            tot_cost += float(r["cost"] or 0)
        m = conn.execute(
            "SELECT COUNT(*) n, SUM(est_cost_yuan) cost FROM llm_usage_log "
            "WHERE strftime('%Y-%m', ts)=strftime('%Y-%m', ?)", (today,)).fetchone()
        lines.append(f"合计 {tot_n} 次 · 入{tot_p / 1e4:.1f}万/出{tot_c / 1e4:.1f}万 tok ≈ ¥{tot_cost:.2f}"
                     + (f" ｜ 本月 ¥{float(m['cost'] or 0):.0f}" if m and m["n"] else ""))
        if f_n:
            detail = ""
            if last is not None:
                detail = (f" · {last['ts'][11:16]} {last['caller']}："
                          f"{(last['error'] or '')[:60]}")
            lines.append(f"⚠ 失败 {f_n} 次{detail}")
        else:
            lines.append("失败 0 次")
        return lines
    except Exception:
        return ["💰 今日 LLM：台账未启用"]


def push_llm_failure(model: str, base_url: str, caller: str, error: str) -> dict:
    """大模型最终失败告警（每日最多 1 条，避免挤占 Server酱 5 条/日额度）。"""
    today = datetime.now().strftime("%Y-%m-%d")
    if _claimed("llm_fail", today):
        return {"skipped": True, "reason": "今日已告警"}
    n = 1
    usage = None
    try:
        conn = get_conn()
        try:
            try:
                f = conn.execute(
                    "SELECT COUNT(*) n FROM llm_failures WHERE date(ts)=?",
                    (today,)).fetchone()
                n = int(f["n"] or 0) if f else 1
            except Exception:
                n = 1
            try:
                usage = conn.execute(
                    "SELECT COUNT(*) n, COALESCE(SUM(prompt_tokens),0) p, "
                    "COALESCE(SUM(completion_tokens),0) c "
                    "FROM llm_usage_log WHERE date(ts)=?", (today,)).fetchone()
            except Exception:
                usage = None
        finally:
            conn.close()
    except Exception:
        pass

    lines = [
        f"⚠️ 大模型调用失败 · {caller}",
        "",
        f"模型：{model or '—'}",
        f"地址：{base_url or '—'}",
        f"错误：{(error or '')[:240]}",
        f"今日失败：{n} 次",
    ]
    if usage and int(usage["n"] or 0) > 0:
        lines.append(
            f"今日成功：{int(usage['n'])} 次 · "
            f"入{int(usage['p'])/1e4:.2f}万/出{int(usage['c'])/1e4:.2f}万 tok")
    lines += ["", "请到 stock.yami.ink → 设置 → 模型渠道 检查 Key / 额度 / 模型名。"]
    ok, msg = _send("⚠️ 大模型调用失败", "\n".join(lines), kind="llm_fail")
    if ok:
        _claim("llm_fail", today)
    logger.warning("[推送] LLM 失败告警: sent=%s msg=%s caller=%s", ok, msg, caller)
    return {"sent": ok, "msg": msg, "count": n}


def _system_section(conn, today: str) -> list[str]:
    """系统状态（ADR-079 新板块，替代独立心跳）：

    ① 昨夜体检（learning_health.log 末行：无 ALERT = OK）
    ② 调度对账（manifest_check.log 末行：findings=0 = OK）
    ③ arena 排行快照（nav 最新日前三名 + factor 对比）
    纪律：全部软失败——监控挂了不能拖垮日报；但"取不到"要如实说，不能装 OK。
    """
    lines = ["■ 系统状态"]
    last = None
    # ① 学习体检
    try:
        log = Path("/www/wwwroot/stock-analyzer-backend/learning_health.log")
        if not log.exists():
            log = Path(__file__).resolve().parent.parent.parent / "learning_health.log"
        last = json.loads(log.read_text(encoding="utf-8").strip().splitlines()[-1])
        n_alert = len(last.get("alerts") or [])
        hard = [a for a in (last.get("alerts") or []) if a.startswith("ALERT")]
        lines.append(("❌ 体检 %s：%d 条 ALERT" % (last["date"], n_alert)) if hard
                     else ("✅ 体检 %s 正常（WARN %d 条）" % (last["date"], n_alert - len(hard))))
    except Exception:
        lines.append("⚠ 体检日志读取失败")
    # ①b 数据新鲜度（2026-11-23）：OOS 裁决与影子比对都吃行情/因子，须让读者看到"数据到哪天"。
    # 软失败：取不到就不显示，不猜。
    try:
        f = (last or {}).get("data_freshness") or {}
        if f.get("market_max"):
            if f.get("factor_lag_td") and f["factor_lag_td"] >= 2:
                lines.append("❌ 因子表落后 %s 个交易日（行情 %s / 因子 %s）"
                             % (f["factor_lag_td"], f.get("market_max"),
                                f.get("factor_scores_max")))
            else:
                s = "✅ 数据：行情 %s · 因子 %s" % (
                    f.get("market_max"), f.get("factor_scores_max") or "?")
                if f.get("recent_stale"):
                    s += " · 陈旧票 %d 只" % f["recent_stale"]
                lines.append(s)
    except Exception:
        pass
    # ② 调度对账
    try:
        log = Path("/www/wwwroot/stock-analyzer-backend/logs/manifest_check.log")
        if not log.exists():
            log = Path(__file__).resolve().parent.parent.parent / "logs" / "manifest_check.log"
        tail = log.read_text(encoding="utf-8").strip().splitlines()
        done = [x for x in tail if "findings=" in x]
        if done:
            n = int(done[-1].rsplit("findings=", 1)[1].split()[0])
            lines.append("✅ 调度对账一致" if n == 0 else f"❌ 调度对账 {n} 项差异")
        else:
            lines.append("⚠ 调度对账无记录")
    except Exception:
        lines.append("⚠ 对账日志读取失败")
    # ③ arena 快照（软失败：arena.db 与主库分离，缺了整块跳过）
    try:
        import sqlite3
        ap = Path("/www/wwwroot/arena/arena.db")
        if ap.exists():
            ac = sqlite3.connect(f"file:{ap}?mode=ro", uri=True)
            ac.row_factory = sqlite3.Row
            d = ac.execute("SELECT MAX(date) d FROM nav_history").fetchone()["d"]
            top3 = ac.execute(
                "SELECT player_id, ROUND((nav/1000000.0-1)*100,2) pct FROM nav_history "
                "WHERE date=? ORDER BY nav DESC LIMIT 3", (d,)).fetchall()
            fac = ac.execute(
                "SELECT ROUND((nav/1000000.0-1)*100,2) pct FROM nav_history "
                "WHERE date=? AND player_id='factor'", (d,)).fetchone()
            if top3:
                names = {r["id"]: r["name"] for r in ac.execute(
                    "SELECT id, name FROM players").fetchall()}
                s = " · ".join(f"{names.get(t['player_id'], t['player_id'])} {t['pct']:+.1f}%" for t in top3)
                extra = f"（因子信徒 {fac['pct']:+.1f}%）" if fac else ""
                lines.append(f"🎮 arena {d[5:]}：{s}{extra}")
            ac.close()
    except Exception:
        pass
    return lines


def _pick_section(today: str) -> list[str]:
    """每日选股清单（移植自 daily_report.build_pick_section 精简版）。

    读 pick_stocks 缓存：BUY 清单带买入区间/仓位/目标/止损，其余候选简列。
    """
    lines = ["【每日选股】"]
    pick_dir = CACHE_DIR / "pick_stocks"
    pick_file = pick_dir / f"pick_{today}.json"
    # 2026-09-20 修复：原实现在当日文件缺失时会回退到「最近一次」的 pick_*.json 并照样展示，
    # 但该缓存**已无生产者**（原 api/recommend.pick_stocks 路由已不存在，全仓无写入方）→
    # 家人会收到任意旧日期的买入区间/仓位/目标/止损（看起来可直接下单，风险高）。
    # 现改为：没有当日数据就整块不展示；「目录为空」也不再误报成"数据源异常"。
    if not pick_file.exists():
        return []

    try:
        data = json.loads(pick_file.read_text(encoding="utf-8"))
    except Exception as e:
        lines.append(f"选股缓存读取失败: {e}")
        return lines

    cands = data.get("candidates", [])
    pool = data.get("pool", {})
    lines.append(f"候选池 {pool.get('total', 0)} 只"
                 f"（涨幅 {pool.get('gainers_count', 0)} + 龙虎 {pool.get('lhb_count', 0)}"
                 f" + 北向 {pool.get('northbound_count', 0)}）")

    buys = [c for c in cands if (c.get("verdict") or "").upper() == "BUY"]
    if not buys:
        lines.append("今日无明确 BUY 建议（震荡观望为主）")
    for c in buys[:4]:
        g = c.get("buy_guidance") or {}
        lines.append(f"🟢 {c.get('symbol')} {c.get('name') or ''} 评分{c.get('combined_score')}")
        lines.append(f"　买入 ¥{g.get('price_low')}~¥{g.get('price_high')}"
                     f" · 仓位≤{g.get('position_pct')}%"
                     f" · 目标 ¥{g.get('target_price')} · 止损 ¥{g.get('stop_loss')}")
    others = [c for c in cands if (c.get("verdict") or "").upper() != "BUY"][:3]
    if others:
        lines.append("其余候选：" + "、".join(
            f"{c.get('symbol')}{c.get('name') or ''}[{c.get('verdict')}]" for c in others))
    # 周内弱势日（四五）BUY 警告（2026-09-14）：系统后半周 BUY 5 日平均 -1.77% vs 前半周 +1.62%，
    # 警告行紧跟 BUY 清单，比顶部周内位置块更不容易被划过
    if buys:
        warn = weekday_warn_line()
        if warn:
            lines.append(warn)
    return lines


def _track_section(conn, today: str) -> list[str]:
    """推荐战绩（2026-09-14 新增）：近 14 日已满 5 日的推荐按 verdict 分组。

    双口径并列：fwd_5d（收盘价入场）/ open_fwd_5d（推荐日开盘价入场，
    更接近 9:45 按推送买入的真实成本）。这是推荐→追踪反馈回路第一次进推送。
    """
    lines = ["【推荐战绩 · 近14日 5日涨幅】"]
    rows = conn.execute(
        "SELECT verdict, COUNT(*) n, ROUND(AVG(fwd_5d), 2) c5, "
        "ROUND(AVG(open_fwd_5d), 2) o5, ROUND(AVG(vs_benchmark), 2) vs, "
        "SUM(hit) h, COUNT(hit) hc FROM market_research_daily "
        "WHERE date >= date(?, '-13 days') AND fwd_5d IS NOT NULL "
        "GROUP BY verdict "
        "ORDER BY CASE verdict WHEN 'BUY' THEN 0 WHEN 'HOLD' THEN 1 ELSE 2 END",
        (today,),
    ).fetchall()
    if not rows:
        lines.append("暂无已满 5 日的追踪数据")
        return lines
    icon = {"BUY": "🟢", "HOLD": "🟡", "SELL": "🔴"}
    for r in rows:
        o5 = f" / 开盘 {r['o5']}%" if r["o5"] is not None else ""
        vs = f" · vs基准 {r['vs']}%" if r["vs"] is not None else ""
        hit = f" · 命中 {int(r['h'] or 0)}/{r['hc']}" if r["hc"] else ""
        lines.append(f"{icon.get(r['verdict'], '⚪')} {r['verdict']} {r['n']} 支："
                     f"收盘入场 {r['c5']}%{o5}{vs}{hit}")
    return lines


def _learning_section(conn, today: str) -> list[str]:
    """学习情况（移植自 daily_report.build_learning_section 精简版）。

    市场状态 / 今日新增 / 累计命中率 / 各源命中率 / 经验权重。
    """
    lines = ["【学习情况】"]
    regime_map = {"trend_up": "上涨趋势", "range": "震荡整理", "trend_down": "下跌趋势"}
    regimes = [regime_map.get(r["regime"], r["regime"])
               for r in conn.execute("SELECT DISTINCT regime FROM score_weights")
               if r["regime"] != "all"]

    today_n = conn.execute(
        "SELECT COUNT(*) c FROM prediction_records WHERE predict_date = ?",
        (today,)).fetchone()["c"]
    total_n = conn.execute("SELECT COUNT(*) c FROM prediction_records").fetchone()["c"]
    v = conn.execute(
        "SELECT COUNT(*) c, SUM(hit) h FROM prediction_records WHERE hit IS NOT NULL"
    ).fetchone()
    vv_n, h_n = int(v["c"] or 0), int(v["h"] or 0)
    hit_rate = f"{h_n / vv_n * 100:.0f}%" if vv_n else "—"

    if regimes:
        lines.append(f"市场状态：{'、'.join(regimes)}")
    lines.append(f"今日新增预测 {today_n} 条 · 累计 {total_n} 条")
    lines.append(f"已验证 {vv_n} 条 · 累计命中率 {hit_rate}")

    rows = conn.execute(
        "SELECT source, COUNT(*) c, SUM(hit) h FROM prediction_records "
        "WHERE hit IS NOT NULL GROUP BY source"
    ).fetchall()
    if rows:
        parts = [f"{_SOURCE_NAMES.get(r['source'], r['source'])} {int(r['h'] or 0)}/{r['c']}"
                 f"（{int(r['h'] or 0) / r['c'] * 100:.0f}%）" for r in rows if r["c"]]
        if parts:
            lines.append("各源命中率：" + " ".join(parts))

    w_rows = conn.execute(
        "SELECT source, weight FROM score_weights WHERE regime = 'all'"
    ).fetchall()
    if w_rows:
        w_map = {r["source"]: r["weight"] for r in w_rows}
        w_str = " / ".join(
            f"{_SOURCE_NAMES.get(s, s)}{(w_map.get(s) or d) * 100:.0f}%"
            for s, d in (("tech", 0.4), ("news", 0.3), ("fund", 0.3)))
        lines.append(f"经验权重：{w_str}")
    return lines


def push_daily_recommend(today: str | None = None) -> dict:
    """盘前简报推送（9:45 后）：今日 AI 审股 + 每日选股清单。

    marker 防重复，失败可次日窗口重试。
    """
    if today is None:
        today = datetime.now().strftime("%Y-%m-%d")
    if _claimed("recommend", today):
        return {"skipped": True, "reason": "今日已推送"}
    pv = {"gate": {}, "items": {}}
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT symbol, name, verdict, confidence, target_price, stop_loss, action_advice, screen_score "
            "FROM market_research_daily WHERE date = ? ORDER BY screen_score DESC",
            (today,),
        ).fetchall()
        # 买入指引（2026-09-21）：原先 `_build_buy_guidance` 算完就被丢弃，家人因此看不到
        # 「什么价位买、买多少」。这里单独查这三列并**容错**——旧库可能还没 ALTER 出来，
        # 缺列不能让整条盘前简报推送失败（主查询保持不变）。
        bg_map: dict = {}
        try:
            bg_map = {r["symbol"]: dict(r) for r in conn.execute(
                "SELECT symbol, price_low, price_high, position_pct FROM market_research_daily "
                "WHERE date = ?", (today,)).fetchall()}
        except Exception as e:
            logger.warning("[推送] 读取买入指引失败（不影响简报主体）: %s", e)
        # 数据支撑行（ADR-079：建议理由加数据）：只取**审股这 10 只**的昨日涨跌 + 近5日涨幅。
        # ⚠ 刻意不带全市场综合分/排名：审股候选来自涨幅榜/龙虎榜 150 只池，与全市场综合分
        #   是两套口径；并排会出现「建议关注 综合20分(第4961)」这种自相矛盾
        #   （2026-10-23 干跑实测抓到），比不展示更误导。
        data_map: dict = {}
        try:
            syms = [r["symbol"] for r in rows]
            prev = conn.execute(
                "SELECT MAX(date) d FROM stock_daily_history WHERE date<?", (today,)).fetchone()["d"]
            if syms and prev:
                q = ",".join("?" * len(syms))
                for rr in conn.execute(
                        f"SELECT symbol, pct_chg FROM stock_daily_history "
                        f"WHERE date=? AND symbol IN ({q})", [prev] + syms):
                    data_map[rr["symbol"]] = {"pct": rr["pct_chg"], "f5": None}
                hist = {}
                for rr in conn.execute(
                        f"SELECT symbol, date, close FROM stock_daily_history "
                        f"WHERE symbol IN ({q}) AND date<=? ORDER BY symbol, date DESC",
                        syms + [prev]):
                    hist.setdefault(rr["symbol"], []).append(rr["close"])
                for s, arr in hist.items():
                    # 降序：arr[0]=prev；5日涨幅 = arr[0]/arr[5]-1
                    if len(arr) >= 6 and arr[0] and arr[5]:
                        if s in data_map:
                            data_map[s]["f5"] = (arr[0] / arr[5] - 1) * 100
        except Exception as e:
            logger.warning("[推送] 数据支撑行构建失败（不影响简报主体）: %s", type(e).__name__)
        # 选手规则复核（2026-11-18）：审股池与综合分 Top10 是两套口径，
        # 这里只给「按选手规则会不会买」的结论，不并排展示综合分排名数字。
        try:
            pv = views_for(conn, today, [
                {"symbol": r["symbol"], "verdict": r["verdict"]} for r in rows])
        except Exception as e:
            logger.warning("[推送] 选手视角计算失败（不影响简报主体）: %s", type(e).__name__)
    finally:
        conn.close()
    if not rows:
        return {"skipped": True, "reason": "今日审股为空"}

    # 周几中文
    wd_cn = "一二三四五六日"[datetime.now().weekday()]

    lines = [f"📈 盘前简报 {today} 周{wd_cn}", ""]
    # ■ 市场环境（ADR-079）
    conn = get_conn()
    try:
        mk = _market_section(conn)
    finally:
        conn.close()
    if mk:
        lines += mk + [""]
    # 今日至今 LLM 用量（盘前审股 9:00-9:40 已经跑过一轮）
    conn = get_conn()
    try:
        llm_line = _llm_usage_line(conn, today)
    finally:
        conn.close()
    if llm_line:
        lines += llm_line + [""]
    lines.append(f"■ 今日审股 {len(rows)} 只")
    _gate = (pv.get("gate") or {})
    if _gate:
        _gt = (f"熔断中 t={_gate.get('t_nw4')}，不开新仓" if _gate.get("closed")
               else f"未熔断 t={_gate.get('t_nw4')}")
        lines.append(f"   选手视角：守门员 {_gt} · 因子看综合分 Top10")
    for r in rows:
        icon = _VERDICT_ICON.get(r["verdict"], "⚪ 观望")
        conf = r["confidence"] if r["confidence"] is not None else "--"
        lines.append(f"{icon} {r['symbol']} {r['name']} 置信{conf}%")
        tp = f"目标{r['target_price']}" if r["target_price"] else ""
        sl = f"止损{r['stop_loss']}" if r["stop_loss"] else ""
        if tp or sl:
            lines.append(f"   {tp}　{sl}")
        _bg = bg_map.get(r["symbol"]) or {}
        if ((r["verdict"] or "").upper() == "BUY" and _bg.get("price_low") and _bg.get("price_high")):
            lines.append(f"   买入 ¥{_bg['price_low']}~¥{_bg['price_high']}"
                         f" · 本股上限 {_bg.get('position_pct')}%")
        # 数据支撑行（ADR-079）：只放**与审股同口径**的数据。
        # ⚠ 刻意不显示全市场综合分/排名：审股候选来自涨幅榜/龙虎榜 150 只池，
        #   与全市场综合分是两套口径。并排展示会出现「建议关注 综合20分(第4961)」
        #   这种自相矛盾（2026-10-23 干跑实测抓到），比不展示更误导。
        d = data_map.get(r["symbol"])
        if d:
            parts = []
            if d.get("pct") is not None:
                parts.append(f"昨{d['pct']:+.1f}%")
            if d.get("f5") is not None:
                parts.append(f"近5日{d['f5']:+.1f}%")
            if parts:
                lines.append("   " + " · ".join(parts))
        advice = (r["action_advice"] or "").strip()[:80]
        if advice:
            lines.append(f"   → {advice}")
        _p = (pv.get("items") or {}).get(r["symbol"]) or {}
        if _p:
            _yes = [lb for k, lb in (("gatekeeper", "守门员"), ("factorv2", "因子修士"),
                                     ("factor", "因子信徒"), ("picker", "审股信徒"))
                    if (_p.get(k) or {}).get("buy")]
            lines.append(("   ★ " + " ".join(_yes) + " 会买") if _yes
                         else "   ○ 选手全不买")
        lines.append("")

    # 周内位置 + 定投
    wd_lines = weekday_push_lines()
    if wd_lines:
        lines += wd_lines + [""]
    dca_lines = dca_push_lines()
    if dca_lines:
        lines += dca_lines
    lines += ["", "详情 stock.yami.ink"]

    ok, msg = _send(f"📈 盘前简报 {today}", "\n".join(lines).strip(), kind="recommend")
    if ok:
        _claim("recommend", today)
    logger.info("[推送] 盘前简报: sent=%s msg=%s stocks=%d", ok, msg, len(rows))
    return {"sent": ok, "msg": msg, "count": len(rows)}


def _portfolio_section(conn, today: str) -> list[str]:
    """持仓评估板块（ADR-079：从 17:00 独立推送合并进收市日报）。

    数据源 = portfolio_report.build_report() 的产物。为避免循环依赖与重复 LLM 调用，
    本函数读 portfolio_report 落盘的 JSON 中间产物（app/cache/portfolio_report_<date>.json）；
    文件不存在时调用一次 build_report() 生成（同一天幂等，marker 由 portfolio_report 管）。
    """
    try:
        cache_f = CACHE_DIR / f"portfolio_report_{today}.json"
        data = None
        if cache_f.exists():
            try:
                data = json.loads(cache_f.read_text(encoding="utf-8"))
            except Exception:
                data = None
        if data is None:
            from portfolio_report import build_report_data
            data = build_report_data(today)  # → {"results": [...], "counts": {...}}
            try:
                cache_f.parent.mkdir(parents=True, exist_ok=True)
                cache_f.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass
        res = data.get("results") or []
        if not res:
            return ["■ 持仓", "当前无持仓数据"]
        counts = data.get("counts") or {}
        lines = [f"■ 持仓 {len(res)} 只"
                 f"（持有 {counts.get('hold', 0)} · 减仓 {counts.get('reduce', 0)} · 清仓 {counts.get('clear', 0)}）"]
        for r in res:
            if r.get("error"):
                lines.append(f"⚠ {r['symbol']} {r.get('name') or ''}：{r['error']}")
                continue
            act = r.get("action", "hold")
            icon = {"clear": "🔴", "reduce": "🟠", "hold": "🟢"}.get(act, "⚪")
            act_cn = {"clear": "CLEAR", "reduce": "REDUCE", "hold": "HOLD"}[act]
            extra = f" 减{r.get('reduce_pct')}%" if act == "reduce" and r.get("reduce_pct") else ""
            lines.append(f"{icon} {r['symbol']} {r.get('name') or ''} → {act_cn}{extra}"
                         f" 置信{r.get('confidence')}%")
            price = r.get("current_price")
            cost = r.get("cost")
            if price is not None and cost:
                try:
                    pnl = (float(price) / float(cost) - 1) * 100
                    lines.append(f"   现价¥{price} 成本¥{cost} 浮盈{pnl:+.1f}% 占比{r.get('weight_pct')}%")
                except Exception:
                    pass
            tgt = f"目标¥{r.get('target_price')}" if r.get("target_price") else ""
            sl = f"止损¥{r.get('stop_loss')}" if r.get("stop_loss") else ""
            if tgt or sl:
                lines.append(f"   {tgt} {sl}")
            reason = str(r.get("reasoning") or "")[:70]
            if reason:
                lines.append(f"   {reason}")
            if r.get("alternatives"):
                alts = "、".join(f"{a.get('name')}({a.get('symbol')})" for a in r.get("alternatives", [])[:2])
                lines.append(f"   替代：{alts}")
        return lines
    except Exception as e:
        return ["■ 持仓", f"⚠ 评估不可用（{type(e).__name__}）"]


def push_daily_report(today: str | None = None) -> dict:
    """收市日报推送（17:30 后）：市场 + 持仓 + 扫描 + 战绩 + 学习 + 系统状态 + LLM 成本。

    复用 scan_reports 已聚合数据；持仓板块零新增 LLM（读 portfolio_report 中间产物）。
    """
    if today is None:
        today = datetime.now().strftime("%Y-%m-%d")
    if _claimed("report", today):
        return {"skipped": True, "reason": "今日已推送"}
    conn = get_conn()
    try:
        r = conn.execute(
            "SELECT date, regime, universe, scanned, deep_done, top10_json, insights_json, verify_json "
            "FROM scan_reports WHERE date = ?",
            (today,),
        ).fetchone()
        if not r:
            return {"skipped": True, "reason": "今日日报未生成"}

        def _load(s):
            try:
                return json.loads(s) if s else []
            except Exception:
                return []

        top10 = _load(r["top10_json"])
        insights = _load(r["insights_json"])
        verify = _load(r["verify_json"]) if r["verify_json"] else {}
        regime_map = {"trend_up": "上涨趋势", "range": "震荡整理", "trend_down": "下跌趋势"}

        lines = [f"📊 收市日报 {today}（{regime_map.get(r['regime'], r['regime'] or '--')}）", ""]
        # ■ 市场
        mk = _market_section(conn)
        if mk:
            lines += mk + [""]
        # ■ 持仓（原 17:00 独立推送，ADR-079 合并）
        lines += _portfolio_section(conn, today) + [""]
        # ■ 扫描
        lines.append("■ 扫描")
        lines.append(f"{r['scanned'] or 0}/{r['universe'] or 0} · 精析 {r['deep_done'] or 0} · 新洞察 {len(insights)}")
        if isinstance(verify, dict):
            lines.append(f"今日验证 {verify.get('verified_today', 0)} 条 · 命中 {verify.get('hits_today', 0)}")
        if top10:
            t3 = " · ".join(f"{it.get('name') or it.get('symbol')}"
                            f"({it.get('score') if it.get('score') is not None else it.get('direction', '')})"
                            for it in top10[:3])
            lines.append(f"Top3：{t3}")
        # ■ 推荐战绩
        lines += [""] + _track_section(conn, today)
        # ■ 学习
        lines += [""] + _learning_section(conn, today)
        # ■ 明日
        wd = weekday_push_lines(peek_next=True)
        if wd:
            lines += [""] + wd
        # ■ 系统状态（替代独立心跳）
        lines += [""] + _system_section(conn, today)
        # ■ LLM 成本
        lines += [""] + _llm_cost_section(conn, today)
        lines += ["", "详情 stock.yami.ink"]
    finally:
        conn.close()

    ok, msg = _send(f"📊 收市日报 {today}", "\n".join(lines).strip(), kind="report")
    if ok:
        _claim("report", today)
    logger.info("[推送] 收市日报: sent=%s msg=%s", ok, msg)
    return {"sent": ok, "msg": msg}
