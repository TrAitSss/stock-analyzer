"""新闻情绪分析 API - 抓取个股新闻，关键词法做情绪分析"""
from __future__ import annotations

import re
import time
from datetime import datetime, timedelta

import akshare as ak
import pandas as pd
from fastapi import APIRouter, Query

from app.core.config import CACHE_DIR

router = APIRouter(prefix="/api", tags=["news"])

# ============================================================
# 中文金融情绪词典
# ============================================================
POSITIVE_WORDS = [
    # 涨跌类
    "涨停", "大涨", "上涨", "暴涨", "飙升", "走高", "翻红", "反弹", "回暖", "止跌",
    "创新高", "新高", "拉升", "走强", "走牛", "牛市", "强势", "活跃",
    # 业绩类
    "增长", "大增", "暴增", "猛增", "高增长", "超预期", "亮眼", "强劲", "亮眼表现",
    "盈利", "扭亏", "减亏", "增利", "丰收", "创记录", "创纪录", "突破", "历史新高",
    "分红", "派息", "回购", "增持", "加仓", "买入", "推荐", "买入评级", "上调评级",
    "目标价上调", "业绩预增", "预增", "预盈", "预喜",
    # 事件类
    "利好", "好消息", "获批", "中标", "签约", "合作", "收购", "并购",
    "订单", "新业务", "新产品", "量产", "投产", "达产", "上线", "落地",
    "入选", "纳入", "名单", "MSCI", "沪深港通", "沪股通", "深股通",
    "政策利好", "扶持", "补贴", "减税", "降费", "刺激", "振兴",
    # 机构类
    "看好", "点赞", "力挺", "青睐", "追捧", "抢筹", "资金流入", "主力流入", "北向流入",
    "机构调研", "机构看好", "分析师看好", "上调", "增持评级", "强推",
]

NEGATIVE_WORDS = [
    # 涨跌类
    "跌停", "大跌", "下跌", "暴跌", "跳水", "重挫", "走低", "翻绿", "创新低", "新低",
    "走弱", "走熊", "熊市", "阴跌", "盘跌", "下挫", "回落", "疲软", "低迷",
    # 业绩类
    "亏损", "巨亏", "预亏", "下滑", "下降", "减少", "腰斩", "缩水",
    "业绩变脸", "业绩不及预期", "不及预期", "预警", "预减", "减利", "减盈",
    "商誉减值", "计提", "坏账", "核销", "资产减值",
    # 事件类
    "利空", "坏消息", "终止", "失败", "违约", "爆雷", "踩雷", "退市", "ST", "*ST",
    "处罚", "罚款", "立案", "调查", "违规", "警示", "监管", "问询", "函件",
    "减持", "清仓", "套现", "抛售", "砸盘", "出逃", "资金流出", "主力流出", "北向流出",
    "停牌", "核查", "风险提示", "特别处理", "暂停上市", "终止上市",
    # 风险类
    "风险", "高风险", "危机", "崩盘", "断崖", "黑天鹅", "灰犀牛",
    "高估值", "泡沫", "过热", "炒作", "游资", "操纵", "异动",
    "下调评级", "卖出评级", "减持评级", "目标价下调", "看空", "做空", "空头",
    "质押", "平仓", "爆仓", "强制平仓", "补充质押", "被动减持",
    "诉讼", "仲裁", "纠纷", "败诉", "赔偿", "冻结", "查封",
]

# 预编译正则用于高效匹配（按长度降序，优先匹配长词；set 去重避免重复计数）
_POS_PATTERN = re.compile("|".join(re.escape(w) for w in sorted(set(POSITIVE_WORDS), key=len, reverse=True)))
_NEG_PATTERN = re.compile("|".join(re.escape(w) for w in sorted(set(NEGATIVE_WORDS), key=len, reverse=True)))

# 否定词：出现在关键词前会反转情绪极性
NEGATION_WORDS = ("不", "没", "未", "无", "非", "难", "莫", "勿")
# 假否定：含"不"但并非否定，而是程度/延续
FALSE_NEGATION = ("不断", "不仅", "不止", "不菲", "不妨", "不懈")
# 程度副词：放大
AMPLIFIERS = ("大幅", "暴", "猛", "剧", "狂", "显著", "强劲", "急剧", "飞速", "急速", "高速", "不断", "持续", "继续", "超")
# 程度副词：减弱
DAMPENERS = ("微", "小幅", "略", "稍", "微幅", "略微")


def _context_weight(text: str, end: int) -> tuple[bool, float]:
    """检查关键词前文修饰词，返回 (是否反转极性, 权重)

    - 否定词（不/未/没...）反转极性：先查（窗口 6 字符），避免"不能持续增长"
      这种"程度词在前、否定词更前"的组合被程度词抢先判成强正面
    - 程度副词调整权重：放大×1.5、减弱×0.5（如"大涨"vs"微涨"）
    """
    prefix = text[max(0, end - 3):end]
    neg_prefix = text[max(0, end - 6):end]
    # 先判否定（排除假否定：不断/不仅/不止...）
    has_neg = any(neg in neg_prefix for neg in NEGATION_WORDS) and not any(fn in neg_prefix for fn in FALSE_NEGATION)
    if has_neg:
        # 否定 + 程度词并存时（"大幅不及预期"），反转并加重
        if any(a in neg_prefix for a in AMPLIFIERS):
            return True, 1.5
        return True, 1.0
    # 无否定：程度副词
    if any(a in prefix for a in AMPLIFIERS):
        return False, 1.5
    if any(d in prefix for d in DAMPENERS):
        return False, 0.5
    return False, 1.0


def _analyze_sentiment(text: str) -> dict:
    """对单条文本做情绪分析，返回 {score, pos, neg, pos_hits, neg_hits}

    支持否定词反转（"不增长"→负面）与程度副词加权（"大涨"vs"微涨"）。
    """
    if not text or not isinstance(text, str):
        return {"score": 0.0, "pos": 0, "neg": 0, "pos_hits": [], "neg_hits": []}

    pos_hits = []
    neg_hits = []
    pos_weight = 0.0
    neg_weight = 0.0

    for m in _POS_PATTERN.finditer(text):
        flip, w = _context_weight(text, m.start())
        if flip:
            neg_weight += w
            neg_hits.append(m.group())
        else:
            pos_weight += w
            pos_hits.append(m.group())

    for m in _NEG_PATTERN.finditer(text):
        flip, w = _context_weight(text, m.start())
        if flip:
            pos_weight += w
            pos_hits.append(m.group())
        else:
            neg_weight += w
            neg_hits.append(m.group())

    total = pos_weight + neg_weight
    score = (pos_weight - neg_weight) / total if total > 0 else 0.0

    return {
        "score": round(score, 3),
        "pos": len(pos_hits),
        "neg": len(neg_hits),
        "pos_hits": list(dict.fromkeys(pos_hits))[:5],
        "neg_hits": list(dict.fromkeys(neg_hits))[:5],
    }


def _fetch_news(symbol: str, limit: int = 20) -> pd.DataFrame:
    """用 akshare 抓取个股新闻（带重试）"""
    last_err = None
    for attempt in range(3):
        try:
            df = ak.stock_news_em(symbol=symbol)
            if df is not None and not df.empty:
                return df.head(limit)
        except Exception as e:
            last_err = e
            time.sleep(1.5)
    if last_err:
        raise last_err
    return pd.DataFrame()


@router.get("/news")
def get_news(
    symbol: str = Query(..., description="股票代码，如 000001"),
    limit: int = Query(20, ge=5, le=50, description="新闻条数"),
):
    """获取个股新闻 + 情绪分析"""
    try:
        df = _fetch_news(symbol, limit)
    except Exception as e:
        return {"error": f"获取新闻失败: {e}", "symbol": symbol, "news": [], "sentiment": {"score": 0, "label": "中性"}}

    if df.empty:
        return {
            "symbol": symbol,
            "news": [],
            "sentiment": {"score": 0.0, "label": "无数据", "detail": "暂无新闻"},
            "summary": "未获取到相关新闻",
        }

    # 逐条分析情绪
    news_list = []
    scores = []
    for _, row in df.iterrows():
        title = str(row.get("新闻标题", ""))
        content = str(row.get("新闻内容", ""))[:500]  # 只取前500字分析
        full_text = title + " " + content

        result = _analyze_sentiment(full_text)

        # 标题权重更高
        title_result = _analyze_sentiment(title)
        combined_score = result["score"] * 0.6 + title_result["score"] * 0.4

        scores.append(combined_score)

        news_list.append({
            "title": title,
            "source": str(row.get("文章来源", "")),
            "time": str(row.get("发布时间", "")),
            "url": str(row.get("新闻链接", "")),
            "content": content,
            "sentiment": round(combined_score, 3),
            "label": _score_to_label(combined_score),
        })

    # 整体情绪
    avg_score = sum(scores) / len(scores) if scores else 0.0
    pos_count = sum(1 for s in scores if s > 0.1)
    neg_count = sum(1 for s in scores if s < -0.1)
    neu_count = len(scores) - pos_count - neg_count

    # 时间加权（越近的新闻权重越高）
    if scores:
        weights = [max(0.3, 1 - i * 0.05) for i in range(len(scores))]
        weighted_score = sum(s * w for s, w in zip(scores, weights)) / sum(weights)
    else:
        weighted_score = 0.0

    sentiment = {
        "score": round(weighted_score, 3),
        "label": _score_to_label(weighted_score),
        "detail": _sentiment_detail(weighted_score, pos_count, neg_count, neu_count),
        "stats": {"positive": pos_count, "negative": neg_count, "neutral": neu_count, "total": len(scores)},
    }

    # 大白话总结
    summary = _build_news_summary(weighted_score, pos_count, neg_count, len(scores))

    return {
        "symbol": symbol,
        "news": news_list,
        "sentiment": sentiment,
        "summary": summary,
    }


def _score_to_label(score: float) -> str:
    if score > 0.15:
        return "偏多"
    elif score < -0.15:
        return "偏空"
    else:
        return "中性"


def _sentiment_detail(score: float, pos: int, neg: int, neu: int) -> str:
    total = pos + neg + neu
    if total == 0:
        return "无新闻数据"
    if score > 0.15:
        return f"近期{total}条新闻中，{pos}条偏正面、{neg}条偏负面，整体舆论偏多"
    elif score < -0.15:
        return f"近期{total}条新闻中，{neg}条偏负面、{pos}条偏正面，整体舆论偏空，注意风险"
    else:
        return f"近期{total}条新闻多空交织（{pos}正/{neg}负/{neu}中性），舆论中性"


def _build_news_summary(score: float, pos: int, neg: int, total: int) -> str:
    if total == 0:
        return "暂无新闻数据"
    if score > 0.15:
        return f"📰 近期新闻面偏暖（{pos}正/{neg}负），市场对该股关注度较高，情绪积极。"
    elif score < -0.15:
        return f"📰 近期新闻面偏冷（{neg}负/{pos}正），需关注负面消息对股价的影响。"
    else:
        return f"📰 近期新闻面多空交织（{pos}正/{neg}负/{total - pos - neg}中性），无明显方向。"
