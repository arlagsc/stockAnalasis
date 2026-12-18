# -*- coding: utf-8 -*-
"""第一层全球局势情报采集引擎 (MacroIntelService) 隔离单元测试"""

import json
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from app.core.database import db_manager, MacroEvent, MacroTrendReport
from app.data.fetcher import data_fetcher
from app.ai.llm_client import llm_client
from app.services.macro_intel_service import macro_intel_service


@pytest.fixture()
def isolated_db(tmp_path):
    """绑定临时独立 SQLite 数据库，绝不触碰根目录 stock_ai.db"""
    old_uri = db_manager.db_uri
    test_db = tmp_path / "test_macro_intel.db"
    db_manager.rebind_database(f"sqlite:///{test_db}")
    try:
        yield test_db
    finally:
        db_manager.rebind_database(old_uri)


def test_title_dedup_and_noise_filter(isolated_db):
    """验证标题规范化 MD5 去重与短线噪音过滤"""
    h1 = macro_intel_service.normalize_and_hash_title("【财联社】美联储 宣布维持利率不变！")
    h2 = macro_intel_service.normalize_and_hash_title("美联储宣布维持利率不变")
    assert h1 == h2

    assert macro_intel_service.is_short_term_noise("今日龙虎榜机构净买入前十复盘") is True
    assert macro_intel_service.is_short_term_noise("美联储议息会议释放鸽派降息信号") is False

    cat, imp = macro_intel_service.classify_event("突发：中东红海航道冲突升级，国际原油大涨")
    assert cat in ("地缘政治", "能源与大宗商品")
    assert imp == 5


def test_collect_news_isolation_and_manual_priority(isolated_db):
    """验证多源隔离降级、幂等去重以及人工录入最高权重置顶"""
    cls_news = [
        {"title": "美联储释放降息预期", "summary": "CPI 回落推动美元走弱", "published_at": datetime.now(), "source": "cls"},
        {"title": "今日首板涨停复盘", "summary": "短线连板情绪高涨", "published_at": datetime.now(), "source": "cls"},
    ]

    with patch.object(data_fetcher, "fetch_cls_global_news", return_value=cls_news), \
         patch.object(data_fetcher, "fetch_sina_global_news", side_effect=RuntimeError("Sina timeout")), \
         patch.object(data_fetcher, "fetch_akshare_macro_news", return_value=[]):
        res1 = macro_intel_service.collect_global_news()
        assert res1["success"] is True
        assert res1["added_count"] == 1
        assert res1["filtered_noise"] == 1

        # 重复采集应幂等去重
        res2 = macro_intel_service.collect_global_news()
        assert res2["added_count"] == 0

    # 人工录入事件默认 importance=5 且在滚动窗口置顶
    manual_ev = macro_intel_service.add_manual_event(
        title="海外半导体设备出口管制进一步收紧",
        summary="加速国内半导体设备自主可控进程",
        category="科技与产业周期",
    )
    assert manual_ev["source"] == "manual"
    assert manual_ev["importance"] == 5

    recent = macro_intel_service.get_recent_events(days=14, min_importance=2)
    assert len(recent) == 2
    assert recent[0]["source"] == "manual"


def test_generate_macro_report_and_fallback(isolated_db):
    """验证宏观研报生成与 LLM 异常时沿用上期有效研报（不编造假结论）"""
    macro_intel_service.add_manual_event(
        title="全球央行持续增持黄金储备",
        summary="地缘避险需求推升贵金属中枢",
        category="能源与大宗商品",
    )

    valid_json = json.dumps({
        "macro_regime": "避险防御与自主可控",
        "key_drivers": ["全球央行购金与地缘风险", "算力与半导体供应链自主可控"],
        "summary_markdown": "未来 3 至 12 个月建议关注黄金资源与半导体国产替代主线。",
    }, ensure_ascii=False)

    with patch.object(llm_client, "chat_complete", return_value=valid_json):
        r1 = macro_intel_service.generate_macro_report()
        assert r1 is not None
        assert r1["fallback_used"] is False
        assert r1["macro_regime"] == "避险防御与自主可控"

    # 若后续 LLM 返回非法内容，必须沿用上一期有效研报
    with patch.object(llm_client, "chat_complete", return_value="invalid text without json"):
        r2 = macro_intel_service.generate_macro_report()
        assert r2 is not None
        assert r2["fallback_used"] is True
        assert r2["macro_regime"] == "避险防御与自主可控"
