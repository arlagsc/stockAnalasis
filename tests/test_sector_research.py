# -*- coding: utf-8 -*-
"""第二层板块主线推演引擎与标准龙头词典 (SectorResearchService) 隔离单元测试"""

import json
from unittest.mock import patch

import pandas as pd
import pytest

from app.core.database import db_manager, StockBasic, MacroTrendReport, SectorThesis
from app.data.fetcher import data_fetcher
from app.ai.llm_client import llm_client
from app.services.sector_research_service import sector_research_service


@pytest.fixture()
def isolated_db(tmp_path):
    old_uri = db_manager.db_uri
    test_db = tmp_path / "test_sector_research.db"
    db_manager.rebind_database(f"sqlite:///{test_db}")
    try:
        yield test_db
    finally:
        db_manager.rebind_database(old_uri)


def test_sector_catalog_integrity():
    """验证 sector_catalog.json 28 个标准赛道与 6 位龙头代码完整性"""
    catalog = sector_research_service.get_catalog(force_reload=True)
    assert len(catalog) == 28
    names = sector_research_service.get_standard_sector_names()
    assert len(set(names)) == 28
    for sec in catalog:
        leaders = sec.get("leaders", [])
        assert len(leaders) >= 10
        for ld in leaders:
            sym = str(ld["symbol"])
            assert len(sym) == 6 and sym.isdigit()


def test_sync_industry_mapping_idempotent(isolated_db):
    """验证行业分类回填对 stock_basic.industry 的幂等更新"""
    session = db_manager.get_session()
    try:
        session.add_all([
            StockBasic(symbol="600547", name="山东黄金", industry="常规板块"),
            StockBasic(symbol="002371", name="北方华创", industry="常规板块"),
            StockBasic(symbol="600519", name="贵州茅台", industry="常规板块"),
        ])
        session.commit()
    finally:
        session.close()

    updated = sector_research_service.sync_industry_mapping()
    assert updated == 3
    # 二次同步幂等应返回 0
    assert sector_research_service.sync_industry_mapping() == 0

    session = db_manager.get_session()
    try:
        row = session.query(StockBasic).filter_by(symbol="600547").first()
        assert row.industry == "黄金与贵金属"
    finally:
        session.close()


def test_evaluate_sectors_whitelist_and_atomic_switch(isolated_db):
    """验证白名单过滤大模型幻觉板块与新旧 is_active 原子切换"""
    session = db_manager.get_session()
    try:
        rep = MacroTrendReport(
            report_date="2026-12-18",
            macro_regime="避险与自主可控",
            key_drivers_json='["央行购金","设备替代"]',
            summary_markdown="黄金与半导体设备迎来中长期配置周期",
            model_name="test-llm",
        )
        session.add(rep)
        session.commit()
        rep_dict = rep.to_dict()
    finally:
        session.close()

    llm_resp = json.dumps({
        "bullish_sectors": [
            {
                "sector_name": "黄金与贵金属",
                "confidence": 90.0,
                "horizon": "6-12个月",
                "thesis_logic": "地缘避险与降息预期推动金价上行",
                "invalidation_conditions": "美联储重启大幅加息且地缘冲突全面结束",
            },
            {
                "sector_name": "虚构元宇宙概念板块",
                "confidence": 95.0,
                "horizon": "3个月",
                "thesis_logic": "模型编造的非标准板块",
                "invalidation_conditions": "无",
            },
            {
                "sector_name": "半导体设备与材料",
                "confidence": 86.0,
                "horizon": "6-18个月",
                "thesis_logic": "海外出口管制倒逼晶圆厂国产设备采购比例提升",
                "invalidation_conditions": "海外全面解除先进制程设备禁令",
            },
        ],
        "avoid_sectors": [
            {
                "sector_name": "食品饮料龙头",
                "confidence": 75.0,
                "horizon": "3-6个月",
                "thesis_logic": "内需复苏节奏偏缓",
                "invalidation_conditions": "消费刺激政策超预期",
            }
        ],
    }, ensure_ascii=False)

    with patch.object(llm_client, "chat_complete", return_value=llm_resp):
        res = sector_research_service.evaluate_sectors(report=rep_dict, with_momentum=False)
        assert res["success"] is True
        bullish_names = [x["sector_name"] for x in res["bullish"]]
        assert bullish_names == ["黄金与贵金属", "半导体设备与材料"]
        assert "虚构元宇宙概念板块" not in bullish_names
        assert [x["sector_name"] for x in res["avoid"]] == ["食品饮料龙头"]

        # 二次刷新时旧记录必须置为 inactive
        res2 = sector_research_service.evaluate_sectors(report=rep_dict, with_momentum=False)
        assert res2["success"] is True

    session = db_manager.get_session()
    try:
        active_cnt = session.query(SectorThesis).filter_by(is_active=True).count()
        inactive_cnt = session.query(SectorThesis).filter_by(is_active=False).count()
        assert active_cnt == 3
        assert inactive_cnt == 3
    finally:
        session.close()
