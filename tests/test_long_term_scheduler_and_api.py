# -*- coding: utf-8 -*-
"""低频事件驱动调度引擎与宏观/逻辑卡 API 接口隔离单元测试"""

from datetime import datetime
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.core.database import db_manager
from app.services.scheduler_service import scheduler_service
from app.services.macro_intel_service import macro_intel_service
from app.services.sector_research_service import sector_research_service
from app.services.auto_trader import auto_trader
from app.web.api import app

client = TestClient(app)


@pytest.fixture()
def isolated_db(tmp_path):
    old_uri = db_manager.db_uri
    test_db = tmp_path / "test_scheduler_api.db"
    db_manager.rebind_database(f"sqlite:///{test_db}")
    scheduler_service.reset_emergency_stop()
    scheduler_service.pause()
    scheduler_service._last_executed_actions.clear()
    scheduler_service._has_weekly_rebalance_plan = False
    scheduler_service._has_pending_sell_review = False
    try:
        yield test_db
    finally:
        db_manager.rebind_database(old_uri)


def test_low_frequency_scheduler_dispatch(isolated_db):
    """验证调度器取消 15 分钟盘中巡检，按 08:30 采集、15:15 轻量风控、周日 20:00 研判运行"""
    # 盘中 10:30 不应触发任何买卖巡检
    with patch.object(auto_trader, "execute_auto_selling") as mock_sell, \
         patch.object(auto_trader, "execute_auto_trading") as mock_buy:
        scheduler_service._check_and_dispatch(datetime(2026, 12, 18, 10, 30, 0))
        assert mock_sell.call_count == 0
        assert mock_buy.call_count == 0

    # 15:15 盘后轻量风控应入队一次执行
    with patch("app.services.scheduler_service.threading.Thread") as mock_thread:
        scheduler_service._check_and_dispatch(datetime(2026, 12, 18, 15, 16, 0))
        assert mock_thread.called
        assert any(call.kwargs.get("target") == scheduler_service._execute_post_close_light_risk for call in mock_thread.call_args_list)

    # 周日 20:05 应触发周度大研判
    with patch("app.services.scheduler_service.threading.Thread") as mock_thread:
        scheduler_service._check_and_dispatch(datetime(2026, 12, 20, 20, 5, 0))
        assert any(call.kwargs.get("target") == scheduler_service._execute_weekly_macro_review for call in mock_thread.call_args_list)


def test_macro_and_theses_api_endpoints(isolated_db):
    """验证新增宏观全景、刷新、人工重大事件录入与持仓逻辑卡 API"""
    # 1. 人工录入事件
    with patch("threading.Thread") as mock_t:
        resp_m = client.post("/api/macro/events/manual", json={
            "title": "中东地缘局势骤然升级",
            "summary": "航运与能源避险溢价抬升",
            "category": "地缘政治",
            "importance": 5,
            "trigger_review": True,
        })
        assert resp_m.status_code == 200
        d_m = resp_m.json()
        assert d_m["success"] is True
        assert d_m["review_triggered"] is True
        assert d_m["event"]["source"] == "manual"
        assert mock_t.called

    # 2. 获取宏观主线全景
    resp_ov = client.get("/api/macro/overview")
    assert resp_ov.status_code == 200
    d_ov = resp_ov.json()
    assert d_ov["success"] is True
    assert d_ov["standard_sector_count"] == 28
    assert len(d_ov["events"]) == 1

    # 3. 刷新宏观与板块
    with patch.object(macro_intel_service, "collect_global_news", return_value={"added_count": 2}), \
         patch.object(macro_intel_service, "generate_macro_report", return_value={"macro_regime": "避险防御", "key_drivers": []}), \
         patch.object(sector_research_service, "sync_industry_mapping", return_value=10), \
         patch.object(sector_research_service, "evaluate_sectors", return_value={"success": True, "msg": "ok"}):
        resp_rf = client.post("/api/macro/refresh", json={
            "run_intel": True,
            "include_web_search": False,
            "run_macro_report": True,
            "run_sector_eval": True,
        })
        assert resp_rf.status_code == 200
        assert resp_rf.json()["success"] is True
        assert resp_rf.json()["added_events"] == 2

    # 4. 查询持仓逻辑卡
    resp_th = client.get("/api/trading/theses?account_type=AI&status=OPEN")
    assert resp_th.status_code == 200
    assert isinstance(resp_th.json(), list)
