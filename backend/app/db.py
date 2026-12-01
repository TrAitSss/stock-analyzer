"""数据库连接与 schema 统一管理（多用户版）

所有表的 schema 集中在此声明，业务模块通过 get_conn() 获取连接，
避免各模块分散 CREATE TABLE 导致 schema 漂移。

多用户隔离：所有业务表均带 user_id 外键引用 users.id。
broker_balance 由原来的单行表(id=1)改为按 user_id 一行。
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager

from app.core.config import DB_PATH


def get_conn() -> sqlite3.Connection:
    """获取 SQLite 连接（row_factory 已启用）。调用方负责 close。

    启用 WAL + busy_timeout：避免多用户/多线程并发写时抛 database is locked。
    """
    db = sqlite3.connect(str(DB_PATH), timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    try:
        db.execute("PRAGMA journal_mode = WAL")
        db.execute("PRAGMA busy_timeout = 5000")
    except sqlite3.Error:
        pass
    return db


@contextmanager
def db_cursor():
    """便捷上下文管理器：自动 commit/commit/关闭连接。"""
    conn = get_conn()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# 公告栏种子数据（仅首次建表为空时插入）：系统的更新优化与重大事项，家人可读的非技术表述
_ANNOUNCE_SEEDS = [
    (
        "2026-09-14 10:00:00", "update", "推荐成绩账本修复完成",
        "系统每天都会记录自己推荐的股票，并在 5 个交易日后对照真实涨跌自动打分。"
        "此前有 87 条历史记录的「事后成绩」缺失，现已全部补齐，另外 13 条到期后会自动补上。"
        "从今往后，每一条推荐都有据可查。",
    ),
    (
        "2026-09-14 12:00:00", "update", "微信推送精简为每天 3 条",
        "之前新旧两套推送并存，一天最多收 5 条、内容还重复。现已统一为三条："
        "早上 9:45 盘前简报（今日审股 + 选股）、17:00 持仓评估、"
        "17:15 收市日报（当天亮点 + 推荐战绩 + 学习心得）。只看推送也能掌握全局。",
    ),
    (
        "2026-09-14 14:00:00", "update", "推荐收益新增「开盘买入」口径",
        "原来统计推荐收益用的是推荐当天的收盘价，但实际是第二天开盘按推送买入的，"
        "两者有差距。现在两种口径并列展示，能看到按真实买入成本计算的收益，"
        "不高估、也不低估系统的成绩。",
    ),
    (
        "2026-09-14 16:10:00", "event", "服务器优化：释放约 600MB 内存",
        "下线了一个闲置的合同审查服务（rent-guard），释放约 600MB 内存，"
        "股票系统运行更从容。Minecraft 服务器按需求保留，不受影响。",
    ),
    (
        "2026-09-14 16:30:00", "event", "公告栏上线",
        "以后系统的每次更新优化、重大事项都会在这里发布，家人登录后都能看到。"
        "有新公告时，「公告」标签上会出现红点提醒。",
    ),
]


def init_db() -> None:
    """创建所有表（IF NOT EXISTS，幂等，启动时安全调用）。

    注意：若从旧版单用户 DB 升级，旧表无 user_id 列，IF NOT EXISTS 不会改造它们。
    请先运行 scripts/migrate_to_multiuser.py（清空重来）或删除 watchlist.db 后重启。
    """
    conn = get_conn()
    try:
        # ===== 用户与认证 =====
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                is_admin INTEGER NOT NULL DEFAULT 0,
                sync_token TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_users_sync_token ON users(sync_token)")

        # ===== per-user LLM 配置 =====
        conn.execute("""
            CREATE TABLE IF NOT EXISTS user_llm_config (
                user_id INTEGER PRIMARY KEY,
                api_key_enc TEXT NOT NULL,
                base_url TEXT NOT NULL DEFAULT 'https://api.deepseek.com/v1',
                model TEXT NOT NULL DEFAULT 'deepseek-chat',
                updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)

        # ===== 多套模型渠道（加密保存，可一键切换） =====
        conn.execute("""
            CREATE TABLE IF NOT EXISTS llm_presets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                provider TEXT NOT NULL DEFAULT 'custom',
                base_url TEXT NOT NULL,
                model TEXT NOT NULL,
                api_key_enc TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                UNIQUE(user_id, name),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_llm_presets_user ON llm_presets(user_id)"
        )
        # 幂等迁移：记录当前生效渠道（老库没这列）
        try:
            _ucols = [r[1] for r in conn.execute(
                "PRAGMA table_info(user_llm_config)").fetchall()]
            if "preset_id" not in _ucols:
                conn.execute("ALTER TABLE user_llm_config ADD COLUMN preset_id INTEGER")
        except Exception:
            pass

        # ===== AI 研判历史（per-user） =====
        conn.execute("""
            CREATE TABLE IF NOT EXISTS ai_research_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                symbol TEXT NOT NULL,
                verdict TEXT,
                confidence INTEGER,
                result_json TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_ai_history_user_time "
            "ON ai_research_history(user_id, created_at DESC)"
        )

        # ===== 自选股（per-user） =====
        conn.execute("""
            CREATE TABLE IF NOT EXISTS watchlist (
                user_id INTEGER NOT NULL,
                symbol TEXT NOT NULL,
                name TEXT NOT NULL,
                added_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                PRIMARY KEY (user_id, symbol),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)

        # ===== 券商持仓（per-user） =====
        conn.execute("""
            CREATE TABLE IF NOT EXISTS broker_positions (
                user_id INTEGER NOT NULL,
                symbol TEXT NOT NULL,
                name TEXT,
                volume INTEGER NOT NULL,
                can_sell INTEGER DEFAULT 0,
                cost REAL,
                current_price REAL,
                pnl REAL,
                pnl_pct REAL,
                synced_at TEXT NOT NULL,
                PRIMARY KEY (user_id, symbol, synced_at),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)

        # ===== 券商委托（per-user） =====
        conn.execute("""
            CREATE TABLE IF NOT EXISTS broker_orders (
                user_id INTEGER NOT NULL,
                order_id TEXT,
                symbol TEXT NOT NULL,
                name TEXT,
                side TEXT,
                price REAL,
                volume INTEGER,
                filled_volume INTEGER,
                status TEXT,
                time TEXT,
                synced_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_broker_orders_user_time "
            "ON broker_orders(user_id, synced_at, time)"
        )

        # ===== 券商资金（per-user，每用户一行） =====
        conn.execute("""
            CREATE TABLE IF NOT EXISTS broker_balance (
                user_id INTEGER PRIMARY KEY,
                total_asset REAL,
                available REAL,
                frozen REAL,
                market_value REAL,
                pnl_today REAL,
                synced_at TEXT NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)

        # ===== 同步日志（per-user） =====
        conn.execute("""
            CREATE TABLE IF NOT EXISTS broker_sync_log (
                user_id INTEGER NOT NULL,
                synced_at TEXT NOT NULL,
                source TEXT DEFAULT 'ths',
                position_count INTEGER,
                total_pnl REAL,
                raw_payload TEXT,
                PRIMARY KEY (user_id, synced_at),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)

        # ===== 手动持仓记录（per-user，AI 对话记录） =====
        # 用户通过「AI 对话记录持仓」输入自然语言（买入/卖出/加仓/登记成本），
        # 由 LLM 解析后落到这张表；与券商同步的 broker_positions 相互独立。
        conn.execute("""
            CREATE TABLE IF NOT EXISTS manual_positions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                symbol TEXT NOT NULL,
                name TEXT NOT NULL DEFAULT '',
                volume INTEGER NOT NULL DEFAULT 0,
                cost REAL,
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_manual_positions_user "
            "ON manual_positions(user_id, symbol)"
        )

        # ===== AI 对话存档（per-user，记录每次对话及解析结果） =====
        conn.execute("""
            CREATE TABLE IF NOT EXISTS portfolio_chat (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                message TEXT NOT NULL,
                parsed_json TEXT,
                reply TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)

        # ===== 预测记录（自我学习 · 经验账本） =====
        # 每次诊股/选股/ML预测/AI研判都落一条；target_date 到期后由后台任务
        # 拉真实行情回填 actual_return_pct / hit，形成"预测→验证"闭环。
        # user_id 可空：未登录也能诊股，匿名预测同样参与全站经验统计。
        # market_regime：预测时的市场状态（trend_up/range/trend_down），
        #   用于按市场分组统计命中率 → 权重随市场环境自适应。
        conn.execute("""
            CREATE TABLE IF NOT EXISTS prediction_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                symbol TEXT NOT NULL,
                source TEXT NOT NULL,
                direction TEXT NOT NULL,
                prob_up REAL,
                score REAL,
                confidence REAL,
                predict_date TEXT NOT NULL,
                target_date TEXT NOT NULL,
                entry_close REAL,
                market_regime TEXT,
                actual_return_pct REAL,
                hit INTEGER,
                verified_at TEXT,
                expired_at TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)
        # 兼容迁移：旧表无 market_regime 列 → 补列（历史记录归 NULL，按 'all' 统计）
        pred_cols = [r[1] for r in conn.execute("PRAGMA table_info(prediction_records)").fetchall()]
        if pred_cols and "market_regime" not in pred_cols:
            try:
                conn.execute("ALTER TABLE prediction_records ADD COLUMN market_regime TEXT")
            except Exception:
                pass
        # E1 经验归因（2026-09-08）：AI 研判落库时带上注入 prompt 的经验洞察 id 列表（JSON 数组），
        # 事后验证即可按"模式"统计命中率——蒸馏闭环从"源级"升级到"模式级"的锚点
        if pred_cols and "insight_ids" not in pred_cols:
            try:
                conn.execute("ALTER TABLE prediction_records ADD COLUMN insight_ids TEXT")
            except Exception:
                pass
        # 死账终态（2026-10-14，ADR-073 附带）：到期超 10 天仍无法验证的记录（target_date 落假期
        # 永无当日 bar / 长期停牌退市 / 行情事故期）标记 expired_at 退出验证队列。
        # 不写 hit/actual_return（保持 NULL，本就不进命中率分母）；不删行（保留审计痕迹）。
        # 防的二次故障：verify 主查询按 target_date ASC LIMIT 200，死账若涨过 200 条会
        # **永远占满批次**，新记录进不了队列（learning.py 的标记逻辑挂在 verify_pending 里每轮自愈）
        if pred_cols and "expired_at" not in pred_cols:
            try:
                conn.execute("ALTER TABLE prediction_records ADD COLUMN expired_at TEXT")
            except Exception:
                pass
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_pred_verify "
            "ON prediction_records(target_date, verified_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_pred_source "
            "ON prediction_records(source, predict_date)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_pred_symbol "
            "ON prediction_records(symbol, predict_date)"
        )

        # ===== 评分权重（自我学习 · 自适应） =====
        # 由后台任务按"市场状态 × 历史命中率"自动校准；recommend.py 读这里而非硬编码。
        # regime: 市场状态（trend_up / range / trend_down / all=全市场）
        conn.execute("""
            CREATE TABLE IF NOT EXISTS score_weights (
                regime TEXT NOT NULL DEFAULT 'all',
                source TEXT NOT NULL,
                weight REAL NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (regime, source)
            )
        """)
        # 兼容迁移：旧版表无 regime 列 → 重建并把旧数据归到 'all'
        cols = [r[1] for r in conn.execute("PRAGMA table_info(score_weights)").fetchall()]
        if cols and "regime" not in cols:
            try:
                conn.execute("ALTER TABLE score_weights RENAME TO score_weights_legacy")
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS score_weights (
                        regime TEXT NOT NULL DEFAULT 'all',
                        source TEXT NOT NULL,
                        weight REAL NOT NULL,
                        updated_at TEXT NOT NULL,
                        PRIMARY KEY (regime, source)
                    )
                """)
                conn.execute(
                    "INSERT INTO score_weights (regime, source, weight, updated_at) "
                    "SELECT 'all', source, weight, updated_at FROM score_weights_legacy"
                )
                conn.execute("DROP TABLE score_weights_legacy")
            except Exception:
                pass

        # ===== 开市前自动 AI 审股（全局共享，非 per-user） =====
        # 每天 9:00 定时任务生成当日 5 支 AI 深度研判，所有登录用户可读。
        # status：running / done / partial / none
        conn.execute("""
            CREATE TABLE IF NOT EXISTS market_research_status (
                date TEXT PRIMARY KEY,
                status TEXT NOT NULL DEFAULT 'running',
                started_at TEXT,
                finished_at TEXT,
                pool_json TEXT,
                errors TEXT,
                generated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS market_research_daily (
                date TEXT NOT NULL,
                symbol TEXT NOT NULL,
                name TEXT NOT NULL DEFAULT '',
                verdict TEXT,
                confidence INTEGER,
                target_price REAL,
                stop_loss REAL,
                reasoning TEXT,
                risk_factors TEXT,
                catalysts TEXT,
                action_advice TEXT,
                close REAL,
                pct_change REAL,
                screen_score REAL,
                ai_ok INTEGER NOT NULL DEFAULT 0,
                result_json TEXT,
                generated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                PRIMARY KEY (date, symbol)
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_market_research_date "
            "ON market_research_daily(date)"
        )

        # ===== 学习引擎 2.0：全市场扫描 + 因子经验系统 =====
        # 全市场股票池（含退市股，防幸存者偏差：退市股历史保留参与统计）
        conn.execute("""
            CREATE TABLE IF NOT EXISTS stock_universe (
                symbol TEXT PRIMARY KEY,
                name TEXT NOT NULL DEFAULT '',
                list_date TEXT,
                is_st INTEGER NOT NULL DEFAULT 0,
                delisted INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            )
        """)
        # 回填跳过表（2026-11-09）：语义与 delisted 分离——
        # delisted=1 表示「真退市/永久终止交易」；backfill_skip 表示「不要回填」。
        # 覆盖非股票代码（810 定转）、转板后的旧代码、待上市、长期停牌等。
        # 回填队列与夜间重试均以本表为排除依据（只排除本表命中行，不动历史数据）。
        conn.execute("""
            CREATE TABLE IF NOT EXISTS backfill_skip (
                symbol TEXT PRIMARY KEY,
                reason TEXT NOT NULL,
                marked_at TEXT NOT NULL,
                note TEXT
            )
        """)
        # 全市场日线历史（含上证指数 symbol='000001IDX'），因子计算的 point-in-time 数据源
        conn.execute("""
            CREATE TABLE IF NOT EXISTS stock_daily_history (
                symbol TEXT NOT NULL,
                date TEXT NOT NULL,
                open REAL, high REAL, low REAL, close REAL,
                volume REAL, amount REAL, turnover REAL, pct_chg REAL,
                PRIMARY KEY (symbol, date)
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_hist_date ON stock_daily_history(date)"
        )
        # 每日全市场扫描状态
        conn.execute("""
            CREATE TABLE IF NOT EXISTS scan_status (
                date TEXT PRIMARY KEY,
                status TEXT NOT NULL DEFAULT 'running',
                universe INTEGER,
                scanned INTEGER,
                backfilled INTEGER,
                deep_done INTEGER,
                errors TEXT,
                meta_json TEXT,
                updated_at TEXT NOT NULL
            )
        """)
        # 每日全市场因子综合分与排名
        conn.execute("""
            CREATE TABLE IF NOT EXISTS scan_results (
                date TEXT NOT NULL,
                symbol TEXT NOT NULL,
                score REAL,
                rank INTEGER,
                regime TEXT,
                PRIMARY KEY (date, symbol)
            )
        """)
        # Top 截面的因子原始值（供 IC 统计与 LLM 精析 prompt）
        conn.execute("""
            CREATE TABLE IF NOT EXISTS factor_scores (
                date TEXT NOT NULL,
                symbol TEXT NOT NULL,
                factor_name TEXT NOT NULL,
                value REAL,
                PRIMARY KEY (date, symbol, factor_name)
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_factor_scores_factor "
            "ON factor_scores(factor_name, date)"
        )
        # 因子日度 IC（spearman：因子值 vs 未来5日收益）
        conn.execute("""
            CREATE TABLE IF NOT EXISTS factor_ic_stats (
                stat_date TEXT NOT NULL,
                factor_name TEXT NOT NULL,
                regime TEXT,
                ic REAL,
                n INTEGER,
                PRIMARY KEY (stat_date, factor_name)
            )
        """)
        # 经验洞察库（每晚 LLM 蒸馏的结构化模式，注入后续诊股/选股 prompt）
        conn.execute("""
            CREATE TABLE IF NOT EXISTS insights (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                regime TEXT,
                pattern TEXT NOT NULL,
                evidence TEXT,
                confidence REAL,
                status TEXT NOT NULL DEFAULT 'active',
                created_at TEXT NOT NULL
            )
        """)
        # 收市日报（每日扫描流水线末尾自动聚合生成，供看板展示）
        conn.execute("""
            CREATE TABLE IF NOT EXISTS scan_reports (
                date TEXT PRIMARY KEY,
                regime TEXT,
                universe INTEGER,
                scanned INTEGER,
                deep_done INTEGER,
                top10_json TEXT,
                insights_json TEXT,
                verify_json TEXT,
                created_at TEXT NOT NULL
            )
        """)
        # 现实性加固：预测记录补基准收益列（沪深300 同期），支持超额评估
        pred_cols2 = [r[1] for r in conn.execute("PRAGMA table_info(prediction_records)").fetchall()]
        if pred_cols2 and "benchmark_return_pct" not in pred_cols2:
            try:
                conn.execute("ALTER TABLE prediction_records ADD COLUMN benchmark_return_pct REAL")
            except Exception:
                pass

        # 多 horizon 验证（2026-09-08 P0）：预测记录补 T+1/T+3/T+10 前向收益与命中列，
        # 供半衰期加权统计与混合 horizon 命中分（原仅 T+5 单一 horizon，反馈周期长、信息单一）
        pred_cols3 = [r[1] for r in conn.execute("PRAGMA table_info(prediction_records)").fetchall()]
        _pred_alters = {
            "fwd_1d": "REAL", "hit_1d": "INTEGER",
            "fwd_3d": "REAL", "hit_3d": "INTEGER",
            "fwd_10d": "REAL", "hit_10d": "INTEGER",
        }
        for _c, _t in _pred_alters.items():
            if _c not in pred_cols3:
                try:
                    conn.execute(f"ALTER TABLE prediction_records ADD COLUMN {_c} {_t}")
                except Exception:
                    pass

        # 推荐战绩跟踪（2026-09-01 Phase1）：market_research_daily 补前向收益/超额/命中列，
        # 让「每天推的股票后来表现如何」可回填可展示（避免产出形同虚设）
        mr_cols = [r[1] for r in conn.execute("PRAGMA table_info(market_research_daily)").fetchall()]
        _mr_alters = {
            "fwd_1d": "REAL", "fwd_5d": "REAL", "fwd_20d": "REAL",
            "vs_benchmark": "REAL", "hit": "INTEGER", "tracked_at": "TEXT",
            # 双口径（2026-09-14）：open_fwd_* 以推荐日开盘价入场（推送后第一个可交易价），
            # fwd_* 以推荐日收盘价入场。用户 9:45 按推送买入的真实成本更接近开盘价口径
            # （追涨股盘中冲高，收盘口径会高估真实收益）。两口径并列展示
            "open_fwd_1d": "REAL", "open_fwd_5d": "REAL",
            # 买入指引（2026-09-21）：`_build_buy_guidance` 是全仓唯一算「买入价格区间 + 单只
            # 仓位上限」的实现，但原先只在内存里算完就被 `_save` 丢掉（INSERT 列里没有它）——
            # 家人因此失去「什么价位买、买多少」。这里落库供推送与网页展示
            "price_low": "REAL", "price_high": "REAL", "position_pct": "INTEGER",
        }
        for _c, _t in _mr_alters.items():
            if _c not in mr_cols:
                try:
                    conn.execute(f"ALTER TABLE market_research_daily ADD COLUMN {_c} {_t}")
                except Exception:
                    pass

        # 持仓动作闭环（2026-09-01 Phase2）：manual_positions 标注来源，
        # 让「照系统推荐的建仓」可识别、可在持仓页展示推荐后表现
        mp_cols = [r[1] for r in conn.execute("PRAGMA table_info(manual_positions)").fetchall()]
        if "source" not in mp_cols:
            try:
                conn.execute("ALTER TABLE manual_positions ADD COLUMN source TEXT DEFAULT 'manual'")
            except Exception:
                pass
        if "recommend_date" not in mp_cols:
            try:
                conn.execute("ALTER TABLE manual_positions ADD COLUMN recommend_date TEXT")
            except Exception:
                pass

        # ===== 公告栏（2026-09-14）：全局共享表，系统更新优化与重大事项，管理员发布全员可见。
        # 种子在首次建表后仅空表时插入（幂等），部署即生效，无需额外 SQL 步骤 =====
        conn.execute("""
            CREATE TABLE IF NOT EXISTS announcements (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                body TEXT NOT NULL,
                tag TEXT NOT NULL DEFAULT 'update',
                author TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
            )
        """)
        if not conn.execute("SELECT 1 FROM announcements LIMIT 1").fetchone():
            for created_at, tag, title, body in _ANNOUNCE_SEEDS:
                conn.execute(
                    "INSERT INTO announcements (created_at, tag, title, body, author) "
                    "VALUES (?, ?, ?, ?, '系统')",
                    (created_at, tag, title, body),
                )

        # ===== 指数估值（2026-09-16 定投信号）：沪深300 滚动PE 近10年百分位每日快照，
        # dca_advisor 刷新写入 / 推送·页面·LLM 三处读库消费。按 (symbol, date) 幂等 upsert =====
        conn.execute("""
            CREATE TABLE IF NOT EXISTS index_valuation (
                date TEXT NOT NULL,
                symbol TEXT NOT NULL,
                name TEXT,
                pe REAL,
                percentile REAL,
                window TEXT,
                PRIMARY KEY (symbol, date)
            )
        """)
        # 推送留痕（2026-09-19 修 BUG）：此前 push.py 只记 sent/msg，正文零留痕，
        # 事后无法核对"推给家人的到底是什么内容"。正文全量落库，便于回溯与内容审计。
        conn.execute("""
            CREATE TABLE IF NOT EXISTS push_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL,
                kind TEXT,
                title TEXT NOT NULL,
                body TEXT,
                ok INTEGER NOT NULL DEFAULT 0,
                msg TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_push_history_date ON push_history(date)"
        )

        # ===== LLM 用量与成本台账（2026-10-23 ADR-079：用户要求成本可追踪）=====
        # 每次成功的 chat 调用记一行：调用方/模型/token 明细/峰谷/估算费用。
        # 计价常量在 llm.py（_PRICE_*），此处只落库；写失败绝不影响调用主流程。
        conn.execute("""
            CREATE TABLE IF NOT EXISTS llm_usage_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                user_id INTEGER,
                model TEXT,
                caller TEXT,
                prompt_tokens INTEGER NOT NULL DEFAULT 0,
                completion_tokens INTEGER NOT NULL DEFAULT 0,
                cache_hit_tokens INTEGER NOT NULL DEFAULT 0,
                peak INTEGER NOT NULL DEFAULT 0,
                est_cost_yuan REAL NOT NULL DEFAULT 0
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_llm_usage_ts ON llm_usage_log(ts)"
        )

        # ===== LLM 失败台账（2026-11-18：用户要求模型失效时告警）=====
        # 每次最终失败记一行；微信只推当天第一条，其余进日报计数。
        conn.execute("""
            CREATE TABLE IF NOT EXISTS llm_failures (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
                user_id INTEGER,
                model TEXT,
                caller TEXT,
                error TEXT
            )
        """)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_llm_failures_ts ON llm_failures(ts)"
        )

        conn.commit()
    finally:
        conn.close()
