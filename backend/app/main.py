"""FastAPI 主入口"""
import asyncio
import logging
import sys
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from app.api import auth, data, recommend, news, fundamental, risk, watchlist, ai, broker, info_edge, learning, portfolio_chat, market_research, announcements, dca, school, arena
from app.core.config import CORS_ORIGINS
from app.core.limiter import limiter
from app.db import get_conn, init_db

# 配置 app 命名空间日志：挂 StreamHandler 输出到 stdout（uvicorn/journalctl 可见）
_log_handler = logging.StreamHandler(sys.stdout)
_log_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
logging.getLogger("app").addHandler(_log_handler)
logging.getLogger("app").setLevel(logging.INFO)

logger = logging.getLogger("app.main")

# ============================================================
# 自我学习后台任务
# ============================================================
VERIFY_INTERVAL_SEC = 6 * 3600      # 事后验证回填周期


async def _periodic_verify() -> None:
    """每 6 小时：扫描到期预测记录，拉真实行情回填命中 + 自适应调权。"""
    await asyncio.sleep(30)  # 启动后先验证一轮
    while True:
        try:
            await asyncio.to_thread(_verify_and_recalibrate)
        except Exception as e:
            logger.exception("[学习] 周期验证异常: %s", e)
        await asyncio.sleep(VERIFY_INTERVAL_SEC)


def _verify_and_recalibrate() -> None:
    from app.services.learning import backfill_horizons, recalibrate_weights, verify_pending
    stats = verify_pending(max_rows=200)
    # 多 horizon 回填（P0-1）：T+1/T+3/T+10 尽早落库，加速调权反馈
    hf = backfill_horizons(max_rows=300)
    if stats.get("verified") or hf.get("filled"):
        recalibrate_weights()
        # 因子 IC 回填（有新验证数据时刷新因子有效性统计）
        try:
            from app.services.market_scanner import update_factor_ic
            update_factor_ic()
        except Exception as e:
            logger.warning("[因子IC] 更新失败: %s", e)


# ============================================================
# 学习引擎 2.0：全市场扫描（17:00 收盘后：因子扫描 → IC → LLM精析 → 蒸馏）
# ============================================================
SCAN_CHECK_INTERVAL_SEC = 1800  # 扫描检查周期（30 分钟，窗口 17:00-20:00 内补跑）
SCAN_HOUR = 17
_scan_timeout_log_date: str | None = None  # 2026-11-16：数据源读超时每天只打一次完整堆栈


async def _periodic_scan() -> None:
    """每交易日 17:00 后触发一次全市场扫描流水线（原子标记防重复，多 worker 安全）。"""
    while True:
        try:
            if _is_scan_time():
                await asyncio.to_thread(_run_scan_pipeline)
            # 2026-10-14（ADR-073）指数滞后补偿：不受 17:00-20:00 窗口限制——
            # 新浪源当日 bar 常滞后到 20:54+，窗口结束后的轮询仍要能补（10-13 事故根治）。
            # 正常态仅两次 MAX 查询即返回，零拉取开销。
            await asyncio.to_thread(_index_lag_fix_once)
            # 2026-11-04：回填夜间重试——一次网络抖动触发 30 连败熔断后，整晚不再补。
            await asyncio.to_thread(_backfill_retry_once)
        except Exception as e:
            # 2026-11-16：数据源读超时（东财限流 → 新浪 30s 超时）是海外常态。11-13 实测
            # 17:00/17:30 两轮 ReadTimeout 把 ERROR 刷满，且把扫描顺延到 18:13 → 日报漏推。
            # 降为 WARNING 避免噪音；但每天保留第一次的完整 traceback，不丢现场。
            import requests as _rq
            if isinstance(e, _rq.exceptions.ReadTimeout):
                # 2026-11-25 修：这里缺 from datetime import datetime，except 块自身抛
                # NameError 且无人捕获 → _periodic_scan task 直接终结，后续 30 分钟轮询
                # 全部消失（11-24 事故：17:00 ReadTimeout 后再无重试、无日志，同进程的
                # _periodic_push 仍正常，故 19:00 告警发得出去）。
                from datetime import datetime
                global _scan_timeout_log_date
                _today_s = datetime.now().strftime("%Y-%m-%d")
                if _scan_timeout_log_date != _today_s:
                    _scan_timeout_log_date = _today_s
                    logger.exception("[扫描] 数据源读超时（本轮放弃，下轮重试；今日首次完整堆栈）")
                else:
                    logger.warning("[扫描] 数据源读超时（本轮放弃，下轮重试）")
            else:
                logger.exception("[扫描] 周期任务异常: %s", e)
        await asyncio.sleep(SCAN_CHECK_INTERVAL_SEC)


def _index_lag_fix_once() -> None:
    """指数滞后补偿单次检查（ADR-073）：个股 max > 指数 max 且已过收盘 → 幂等补写 + 顺手补 IC。

    源自 2026-10-13 事故：指数源 17:01 尚无当日 bar → 只提示不否决（正确），但指数入库
    只有流水线开头一次机会、无重试 → 当晚永远缺（次日 03:10 告警才发现）。现挂到
    30 分钟轮询上，判据与动作全在 market_scanner.refresh_index_history_if_lag。
    """
    try:
        from app.services.market_scanner import refresh_index_history_if_lag
        r = refresh_index_history_if_lag()
        if r and r.get("ok"):
            logger.info("[扫描] 指数滞后补偿: %s",
                        {k: r.get(k) for k in ("written", "idx_max", "stock_max", "ic")})
    except Exception as e:
        logger.warning("[扫描] 指数滞后补偿失败: %s", e)


def _backfill_retry_once() -> None:
    """回填夜间重试（2026-11-04）：一次网络抖动会让 30 连败熔断，整晚不再补。

    11-03 实测：17:02 回填连续 30 只失败（13 秒）→ 本轮放弃，127 只整晚没补。
    这里在 18:00-21:59 的 30 分钟轮询里补机会：当日扫描 backfilled 为空/0 且队列仍有
    缺口时重试；每小时最多一次，成功也继续（直到队列为空或过 21:59）。
    """
    try:
        from datetime import datetime, timedelta
        from pathlib import Path
        import os

        from app.core.config import CACHE_DIR
        from app.db import get_conn
        from app.services.market_research import beijing_now, is_trading_day
        from app.services.market_scanner import FACTOR_WINDOW, _backfill_history

        now = beijing_now()
        if not is_trading_day() or not (18 <= now.hour <= 21):
            return
        date = now.strftime("%Y-%m-%d")
        conn = get_conn()
        try:
            row = conn.execute(
                "SELECT backfilled FROM scan_status WHERE date = ?", (date,)).fetchone()
            if not row:
                return
            cutoff = (datetime.now() - timedelta(days=60)).strftime("%Y-%m-%d")
            queued = conn.execute(
                "SELECT COUNT(*) FROM (SELECT u.symbol, MAX(h.date) AS last_date, COUNT(h.date) AS n "
                "FROM stock_universe u LEFT JOIN stock_daily_history h ON h.symbol = u.symbol "
                "WHERE u.is_st = 0 AND u.delisted = 0 "
                "AND NOT EXISTS (SELECT 1 FROM backfill_skip s WHERE s.symbol = u.symbol) "
                "GROUP BY u.symbol "
                "HAVING (last_date IS NULL OR last_date < ?) OR n < ?)",
                (cutoff, FACTOR_WINDOW)).fetchone()[0]
        finally:
            conn.close()
        if not queued:
            return
        marker = Path(CACHE_DIR) / f"_backfill_retry_{date}_{now.hour}"
        try:
            fd = os.open(str(marker), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            os.close(fd)
        except FileExistsError:
            return
        n = _backfill_history([])
        logger.info("[扫描] 回填夜间重试：队列 %d 只，本次完成 %d 只", queued, n)
        if n:
            c2 = get_conn()
            try:
                c2.execute(
                    "UPDATE scan_status SET backfilled = ?, updated_at = ? WHERE date = ?",
                    (n, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), date))
                c2.commit()
            finally:
                c2.close()
    except Exception as e:
        logger.warning("[扫描] 回填夜间重试失败（不影响其他任务）: %s", e)


def _is_scan_time() -> bool:
    """窗口判断：北京时间 17:00-20:00 且为交易日。标记抢占在 run_daily_scan 内部一次。"""
    from app.services.market_research import beijing_now, is_trading_day
    now = beijing_now()
    if not is_trading_day():
        return False
    return SCAN_HOUR <= now.hour < 20


def _run_scan_pipeline() -> None:
    """全市场扫描流水线：因子扫描 → 因子IC → LLM 精析 Top50 → 经验蒸馏 → 收市日报 → 推荐战绩回填。"""
    from app.services.market_scanner import (
        distill_insights, generate_daily_report, run_daily_scan, run_scan_deep, update_factor_ic,
    )
    r1 = run_daily_scan()
    if r1.get("skipped"):
        logger.info("[扫描] 跳过: %s", r1.get("reason"))
        return
    update_factor_ic()
    r3 = run_scan_deep()
    r4 = distill_insights()
    r5 = generate_daily_report()
    # 推荐战绩回填：今日收盘后，历史推荐的 1/5/20 日前向收益、超额、命中可更新（Phase1）
    try:
        from app.services.recommend_track import backfill_recommend_track
        r6 = backfill_recommend_track()
    except Exception as e:
        logger.warning("[推荐跟踪] 回填异常: %s", e)
        r6 = {"error": str(e)}
    logger.info("[扫描] 流水线完成: scan=%s deep=%s distill=%s report=%s track=%s",
                {k: r1.get(k) for k in ("universe", "scanned", "backfilled")},
                r3.get("deep"), r4.get("insights"),
                "skipped" if r5.get("skipped") else "generated",
                {k: r6.get(k) for k in ("checked", "tracked", "pending")})


def _reset_zombie_scan_status() -> None:
    """启动时重置僵尸扫描标记：date < 今日却停在 'running' 的 scan_status 置为 'aborted'。

    扫描线程挂死或服务重启会让 'running' 永久残留（2026-09-29/30 各一行），
    导致 stock_pool 回落到更早日期、前端学习页展示异常。扫描窗口 17:00-20:00 与
    03:30 每日重启不重叠，启动时存在的非当日 running 必为僵尸。
    """
    from datetime import datetime
    from app.db import get_conn
    conn = get_conn()
    try:
        cur = conn.execute(
            "UPDATE scan_status SET status = 'aborted' WHERE status = 'running' AND date < ?",
            (datetime.now().strftime("%Y-%m-%d"),))
        conn.commit()
        if cur.rowcount:
            logger.warning("[扫描] 重置 %d 条僵尸 running 标记为 aborted", cur.rowcount)
    except Exception as e:
        logger.warning("[扫描] 僵尸标记重置失败: %s", e)
    finally:
        conn.close()


# ============================================================
# 开市前自动 AI 审股后台任务
# ============================================================
PREMARKET_CHECK_INTERVAL_SEC = 60   # 开市前审股检查周期
PREMARKET_HOUR = 9
# 单轮审股最长等待（2026-10-15 事故，ADR-074）：2026-11 实测正常已到 15 分钟（抓取 9min + LLM 5.5min），
# 原 15 分钟阈值会在完成前 12 秒误判「挂死」（11-04 实测）→ 放宽到 25 分钟；真挂死仍由下一轮中止重跑。
PREMARKET_RUN_TIMEOUT_SEC = 25 * 60


async def _periodic_premarket() -> None:
    """每交易日 9:00-9:40 窗口内触发一次开市前 AI 审股（原子标记防重复）。

    2026-10-15 事故根治（ADR-074）：原 `await asyncio.to_thread(_run_premarket)`
    在审股线程无限阻塞时 **await 永不返回 → 整个 while 循环卡死**，60s 轮询、
    marker 释放、重试机会全部失效（marker 残留挡住一切），当日审股与 9:45 推送
    永久缺失。改为 wait_for 超时放弃等待（挂死线程泄漏，由 03:30 每日重启回收），
    循环继续 → 下一轮 _run_premarket 内的 abort_stuck_premarket() 会中止残留
    状态并释放 marker → 正常重跑。时序：09:00 挂死 → 09:25 超时 → 09:26 中止
    重跑（窗口内仅剩 ~1 次机会；故 25 分钟是「防误判」与「留重试」的折中）。
    """
    while True:
        try:
            if _is_premarket_time():
                await asyncio.wait_for(
                    asyncio.to_thread(_run_premarket),
                    timeout=PREMARKET_RUN_TIMEOUT_SEC,
                )
        except asyncio.TimeoutError:
            logger.warning("[审股] 单轮审股超 %d 分钟未完成，放弃等待"
                           "（挂死线程待 03:30 每日重启回收），下轮将中止状态并重试",
                           PREMARKET_RUN_TIMEOUT_SEC // 60)
        except Exception as e:
            logger.exception("[审股] 开市前审股异常: %s", e)
        await asyncio.sleep(PREMARKET_CHECK_INTERVAL_SEC)


def _is_premarket_time() -> bool:
    """窗口判断：只判断「北京时间 9:00-9:40 且为交易日」，不抢占标记。

    关键：标记抢占只能发生在 run_premarket 内部一次。原实现在这里先 claim 了
    标记，run_premarket 内部再 claim 必然 FileExistsError → 返回 None →
    被误判为「今日已生成」直接跳过，审股永远不会真正执行。
    """
    from app.services.market_research import is_trading_day, beijing_now
    now = beijing_now()  # 用北京时间判断窗口，不依赖服务器系统时区
    if not is_trading_day():
        return False
    # 窗口：9:00 <= now < 9:40（服务在窗口内重启也能补跑）
    return now.hour == PREMARKET_HOUR and now.minute < 40


def _run_premarket() -> None:
    from app.services.market_research import abort_stuck_premarket, run_premarket
    # 挂死残留自愈（ADR-074）：wait_for 超时后旧线程泄漏，但 status=running +
    # marker 残留会挡住重试。先检测：running 超 15 分钟 → 置 aborted + 释放 marker，
    # 然后本轮立即重跑（不必等下一轮 60s）。
    abort_stuck_premarket()
    result = run_premarket()
    logger.info("[审股] 开市前审股完成: %s", result)


def _reset_zombie_research_status() -> None:
    """启动时重置审股僵尸状态：date < 今日却停在 running 的置 aborted（ADR-074）。

    挂死线程随旧进程消亡（03:30 每日重启 / 部署重启），但 market_research_status
    的 running 状态会永久残留（实测 10-12 那条挂了 3 天没人清——与 scan_status 的
    僵尸清理是同构盲区，那个在 2026-09-29 已修，这个漏了）。
    """
    from datetime import datetime
    from app.db import get_conn
    conn = get_conn()
    try:
        cur = conn.execute(
            "UPDATE market_research_status SET status='aborted', "
            "errors=COALESCE(errors,'') || '；进程重启时仍在 running，判僵尸置 aborted' "
            "WHERE status='running' AND date < ?",
            (datetime.now().strftime("%Y-%m-%d"),))
        conn.commit()
        if cur.rowcount:
            logger.warning("[审股] 重置 %d 条僵尸 running 审股状态为 aborted", cur.rowcount)
    except Exception as e:
        logger.warning("[审股] 僵尸审股状态重置失败: %s", e)
    finally:
        conn.close()


# ============================================================
# 微信推送后台任务（Phase2：9:45 审股摘要 + 17:15 收市日报）
# ============================================================
PUSH_CHECK_INTERVAL_SEC = 120


async def _periodic_push() -> None:
    """每交易日推送：9:45-10:00 推今日审股摘要；17:15-18:00 推收市日报。marker 防重复。"""
    while True:
        try:
            from app.services.market_research import beijing_now, is_trading_day
            now = beijing_now()
            if is_trading_day():
                from app.services.push import push_daily_recommend, push_daily_report
                if now.hour == 9 and 45 <= now.minute < 60:
                    r = await asyncio.to_thread(push_daily_recommend)
                    if not r.get("skipped"):
                        logger.info("[推送] 审股摘要: %s", r)
                # 2026-11-16：窗口从 17:15-18:00 延长到 17:15-20:59。
                # 11-13 数据源 ReadTimeout 使扫描顺延、日报 18:11 才生成 → 永久漏推。
                # 历史上 scan_reports 最晚生成 20:03，21:00 前覆盖全部；再晚用户已休息。
                if (now.hour == 17 and now.minute >= 15) or (18 <= now.hour <= 20):
                    r = await asyncio.to_thread(push_daily_report)
                    if not r.get("skipped"):
                        logger.info("[推送] 收市日报: %s", r)
                # 2026-11-16：19:00 仍无当日 scan_reports → 数据源/流水线可能连续失败，
                # 主动推 ALERT（此前这种情况完全静默，只有次日 03:10 才可能发现）。
                if now.hour == 19 and now.minute < 5:
                    from app.services.push import _claim, _claimed, _send
                    _d = now.strftime("%Y-%m-%d")
                    if not _claimed("scan_missing", _d):
                        _c = get_conn()
                        try:
                            _has = _c.execute("SELECT 1 FROM scan_reports WHERE date = ?", (_d,)).fetchone()
                        finally:
                            _c.close()
                        if not _has:
                            _send(f"⚠️ 扫描日报缺失 {_d}",
                                  "19:00 仍无 scan_reports，数据源或扫描流水线可能连续失败", kind="alert")
                            _claim("scan_missing", _d)
        except Exception as e:
            logger.exception("[推送] 周期任务异常: %s", e)
        await asyncio.sleep(PUSH_CHECK_INTERVAL_SEC)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动：建表 + 拉起自我学习后台任务（验证回填 / 开市前审股 / 全市场扫描 / 微信推送）。"""
    init_db()
    _reset_zombie_scan_status()
    _reset_zombie_research_status()
    tasks = [
        asyncio.create_task(_periodic_verify()),
        asyncio.create_task(_periodic_premarket()),
        asyncio.create_task(_periodic_scan()),
        asyncio.create_task(_periodic_push()),
    ]
    logger.info("[学习] 后台任务已启动：验证回填 + 开市前审股 + 全市场扫描 + 微信推送")
    try:
        yield
    finally:
        # 优雅退出：给 in-flight 的 to_thread 任务留时间，避免半写模型/缓存文件（L2 修复）
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

app = FastAPI(title="A股智能分析平台", version="0.6.0", lifespan=lifespan)

# slowapi 限流器：LLM 类重端点按用户限并发，防止刷爆 DeepSeek 配额
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# httpOnly Cookie 鉴权：必须指定具体 origin，不能用 *
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(data.router)
app.include_router(recommend.router)
app.include_router(news.router)
app.include_router(fundamental.router)
app.include_router(risk.router)
app.include_router(watchlist.router)
app.include_router(ai.router)
app.include_router(broker.router)
app.include_router(info_edge.router)
app.include_router(learning.router)
app.include_router(portfolio_chat.router)
app.include_router(market_research.router)
app.include_router(announcements.router)
app.include_router(dca.router)
app.include_router(school.router)
app.include_router(arena.router)


@app.middleware("http")
async def log_requests(request: Request, call_next):
    """全局请求日志：方法/路径/状态码/耗时，异常打 Traceback，方便定位任意端点问题。"""
    start = time.monotonic()
    try:
        response = await call_next(request)
        logger.info("[API] %s %s -> %d %.2fs", request.method, request.url.path, response.status_code, time.monotonic() - start)
        return response
    except Exception as e:
        logger.exception("[API] %s %s 异常: %s", request.method, request.url.path, e)
        raise


@app.get("/")
def root():
    return {"status": "ok", "service": "stock-analyzer"}
