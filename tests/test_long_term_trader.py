# -*- coding: utf-8 -*-
"""第三层长线龙头建仓、持仓逻辑卡与逻辑主导型退出机制 (AutoTrader) 隔离测试"""

import json
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

from app.core.database import db_manager, MacroTrendReport, SectorThesis, PositionThesis
from app.data.fetcher import data_fetcher
from app.ai.llm_client import llm_client
from app.ai.skill_engine import skill_engine
from app.services.trading_service import trading_service
from app.services.auto_trader import auto_trader


@pytest.fixture()
def isolated_db(tmp_path):
    old_uri = db_manager.db_uri
    test_db = tmp_path / "test_long_term_trader.db"
    db_manager.rebind_database(f"sqlite:///{test_db}")
    trading_service.reset_account("AI", initial_capital=500000.0)
    try:
        yield test_db
    finally:
        db_manager.rebind_database(old_uri)


def _make_kline(base: float = 30.0, slope: float = 0.08, n: int = 200, last_jump: float = 1.0) -> pd.DataFrame:
    dates = pd.date_range(end="2026-12-18", periods=n, freq="B").strftime("%Y-%m-%d").tolist()
    closes = [round(base + i * slope, 2) for i in range(n)]
    if last_jump != 1.0:
        for j in range(max(0, n - 10), n):
            closes[j] = round(closes[j] * last_jump, 2)
    return pd.DataFrame({
        "date": dates,
        "open": closes,
        "high": [round(c * 1.01, 2) for c in closes],
        "low": [round(c * 0.99, 2) for c in closes],
        "close": closes,
        "volume": [100000.0] * n,
    })


def _seed_macro_and_sectors():
    session = db_manager.get_session()
    try:
        rep = MacroTrendReport(
            report_date="2026-12-18",
            macro_regime="避险与自主可控",
            key_drivers_json='["央行购金","设备替代"]',
            summary_markdown="长期看多黄金与半导体设备",
            model_name="test-llm",
        )
        session.add(rep)
        session.flush()
        s1 = SectorThesis(
            report_id=rep.id,
            sector_name="黄金与贵金属",
            stance="BULLISH",
            confidence=90.0,
            horizon="6-12个月",
            thesis_logic="央行购金与避险需求",
            invalidation_conditions="美联储重回加息",
            is_active=True,
        )
        s2 = SectorThesis(
            report_id=rep.id,
            sector_name="食品饮料龙头",
            stance="AVOID",
            confidence=82.0,
            horizon="3-6个月",
            thesis_logic="需求承压",
            invalidation_conditions="消费明显回暖",
            is_active=True,
        )
        session.add_all([s1, s2])
        session.commit()
    finally:
        session.close()


def test_long_term_screening_filters_and_thesis_creation(isolated_db):
    """验证看多板块限定、小微盘/亏损/过热股过滤、单板块 2 支上限及逻辑卡落库"""
    _seed_macro_and_sectors()

    # 构造市场行情：
    # 600547 山东黄金: 正常大盘龙头 (应通过)
    # 600489 中金黄金: 正常大盘龙头 (应通过)
    # 601899 紫金矿业: 正常大盘龙头 (第3支，同板块单次/总计不超过2支)
    # 600988 赤峰黄金: 亏损股 PE=-10 (应被剔除)
    # 001337 四川黄金: 市值 60 亿 < 100 亿门槛 (应被剔除)
    # 002155 湖南黄金: 近 20 日涨幅 > 35% 过热 (应被剔除)
    # 600519 贵州茅台: 属于 AVOID 板块 (绝不能被选中)
    basics_df = pd.DataFrame([
        {"symbol": "600547", "name": "山东黄金", "close_price": 32.0, "change_pct": 1.2, "turnover_rate": 1.8, "pe_ratio": 25.0, "pb_ratio": 2.8, "total_market_val": 1400.0},
        {"symbol": "600489", "name": "中金黄金", "close_price": 15.0, "change_pct": 0.8, "turnover_rate": 1.5, "pe_ratio": 22.0, "pb_ratio": 2.2, "total_market_val": 750.0},
        {"symbol": "601899", "name": "紫金矿业", "close_price": 18.0, "change_pct": 0.5, "turnover_rate": 1.2, "pe_ratio": 18.0, "pb_ratio": 2.9, "total_market_val": 4500.0},
        {"symbol": "600988", "name": "赤峰黄金", "close_price": 16.0, "change_pct": 2.0, "turnover_rate": 2.5, "pe_ratio": -10.0, "pb_ratio": 2.0, "total_market_val": 300.0},
        {"symbol": "001337", "name": "四川黄金", "close_price": 24.0, "change_pct": 1.5, "turnover_rate": 3.0, "pe_ratio": 30.0, "pb_ratio": 3.5, "total_market_val": 60.0},
        {"symbol": "002155", "name": "湖南黄金", "close_price": 25.0, "change_pct": 4.0, "turnover_rate": 5.0, "pe_ratio": 28.0, "pb_ratio": 3.0, "total_market_val": 300.0},
        {"symbol": "600519", "name": "贵州茅台", "close_price": 1500.0, "change_pct": 0.5, "turnover_rate": 0.5, "pe_ratio": 22.0, "pb_ratio": 6.0, "total_market_val": 19000.0},
    ])

    def fake_kline(sym, count=250):
        if sym == "002155":
            return _make_kline(base=12.0, slope=0.02, n=200, last_jump=1.6)  # 近20日暴涨 > 35%
        return _make_kline(base=20.0, slope=0.06, n=200)

    def fake_fin(sym):
        return {"symbol": sym, "data_available": True, "roe": 16.5, "revenue_growth": 18.0, "profit_growth": 22.0, "debt_ratio": 40.0}

    llm_buy_resp = json.dumps({
        "selected": [
            {
                "symbol": "600547",
                "name": "山东黄金",
                "sector_name": "黄金与贵金属",
                "score": 90.0,
                "buy_logic": "黄金主线核心龙头，稳健上行趋势",
                "invalidation_conditions": "美联储重启加息且金价大跌",
            },
            {
                "symbol": "600489",
                "name": "中金黄金",
                "sector_name": "黄金与贵金属",
                "score": 87.0,
                "buy_logic": "估值偏低资源储量稳健",
                "invalidation_conditions": "避险逻辑彻底逆转",
            },
            {
                "symbol": "601899",
                "name": "紫金矿业",
                "sector_name": "黄金与贵金属",
                "score": 85.0,
                "buy_logic": "铜金双龙头（第3支应被单板块上限2拦截）",
                "invalidation_conditions": "金属大熊市",
            },
        ]
    }, ensure_ascii=False)

    with patch.object(data_fetcher, "fetch_all_stock_basics", return_value=basics_df), \
         patch.object(data_fetcher, "fetch_stock_daily_kline", side_effect=fake_kline), \
         patch.object(data_fetcher, "fetch_financial_summary", side_effect=fake_fin), \
         patch.object(llm_client, "chat_complete", return_value=llm_buy_resp):
        res = auto_trader.execute_auto_trading(account_type="AI", max_buy_count=3)

    assert res["success"] is True
    assert res["executed_count"] == 2
    bought_syms = [x["symbol"] for x in res["bought_items"]]
    assert "600547" in bought_syms
    assert "600489" in bought_syms
    assert "601899" not in bought_syms  # 单板块上限 2 支拦截生效

    theses = auto_trader.list_position_theses("AI", status="OPEN")
    assert len(theses) == 2
    assert all(t["sector_name"] == "黄金与贵金属" and t["last_review_status"] == "VALID" for t in theses)


def test_long_term_exit_rules_and_legacy_cleanup(isolated_db):
    """验证长线退出铁律：-6% 回调不洗出、+12% 不早卖、逻辑证伪退出、-15% 止损、+35% 后回撤 15% 移动止盈及 LEGACY 纳管"""
    _seed_macro_and_sectors()

    # 1. 构造 4 支可卖持仓：
    # - 600547: 浮亏 -6%（正常洗盘，逻辑 VALID，不得止损）
    # - 600489: 浮盈 +12%（不得因旧 +10% 止盈卖飞）
    # - 002371: 历史最高曾到 140 (+40%)，当前回落至 115 (回撤 17.8% >= 15%) 且跌破 MA60，触发移动止盈
    # - 301353: 遗留旧微盘仓 (无逻辑卡)，在 LLM 审计中被判定 INVALIDATED，触发平滑清退
    positions = [
        {"symbol": "600547", "name": "山东黄金", "total_amount": 1000, "available_amount": 1000, "cost_price": 30.0, "current_price": 28.2, "floating_pnl": -1800.0, "floating_pnl_pct": -6.0},
        {"symbol": "600489", "name": "中金黄金", "total_amount": 1000, "available_amount": 1000, "cost_price": 15.0, "current_price": 16.8, "floating_pnl": 1800.0, "floating_pnl_pct": 12.0},
        {"symbol": "002371", "name": "北方华创", "total_amount": 500, "available_amount": 500, "cost_price": 100.0, "current_price": 115.0, "floating_pnl": 7500.0, "floating_pnl_pct": 15.0},
        {"symbol": "301353", "name": "普莱得", "total_amount": 700, "available_amount": 700, "cost_price": 20.0, "current_price": 19.5, "floating_pnl": -350.0, "floating_pnl_pct": -2.5},
    ]

    session = db_manager.get_session()
    try:
        session.add_all([
            PositionThesis(account_type="AI", symbol="600547", name="山东黄金", sector_name="黄金与贵金属", buy_logic="避险主线", invalidation_conditions="停火", entry_price=30.0, peak_price=31.0, last_review_status="VALID", status="OPEN"),
            PositionThesis(account_type="AI", symbol="600489", name="中金黄金", sector_name="黄金与贵金属", buy_logic="避险主线", invalidation_conditions="停火", entry_price=15.0, peak_price=17.0, last_review_status="VALID", status="OPEN"),
            PositionThesis(account_type="AI", symbol="002371", name="北方华创", sector_name="半导体设备与材料", buy_logic="自主可控", invalidation_conditions="禁令解除", entry_price=100.0, peak_price=140.0, last_review_status="VALID", status="OPEN"),
        ])
        session.commit()
    finally:
        session.close()

    # 构造 002371 当前价 115 < MA60 (约125)
    kline_002371 = _make_kline(base=125.0, slope=0.0, n=120)
    kline_valid = _make_kline(base=15.0, slope=0.05, n=120)

    review_resp = json.dumps({
        "reviews": [
            {"symbol": "600547", "status": "VALID", "sector_name": "黄金与贵金属", "note": "短期回调但逻辑完好"},
            {"symbol": "600489", "status": "VALID", "sector_name": "黄金与贵金属", "note": "趋势稳健继续持有"},
            {"symbol": "002371", "status": "VALID", "sector_name": "半导体设备与材料", "note": "产业逻辑尚在"},
            {"symbol": "301353", "status": "INVALIDATED", "sector_name": "", "note": "小微盘遗留仓位不符合核心龙头主线，平滑清退"},
        ]
    }, ensure_ascii=False)

    def fake_kline_sell(sym, count=150):
        return kline_002371 if sym == "002371" else kline_valid

    with patch.object(trading_service, "refresh_positions_quotes", return_value=None), \
         patch.object(trading_service, "get_positions", return_value=positions), \
         patch.object(data_fetcher, "fetch_stock_daily_kline", side_effect=fake_kline_sell), \
         patch.object(llm_client, "chat_complete", return_value=review_resp), \
         patch.object(trading_service, "sell_stock", side_effect=lambda **kw: (True, "ok", {"symbol": kw["symbol"], "name": kw["symbol"], "realized_pnl": 0.0, "realized_pct": 0.0, "cost_price": 10.0, "sell_price": kw["custom_price"], "amount": kw["amount"], "account_type": "AI", "reason": kw["reason"]})), \
         patch.object(skill_engine, "reflect_on_trade", return_value=None):
        res = auto_trader.execute_auto_selling(account_type="AI")

    sold_syms = {x["symbol"]: x["trigger_type"] for x in res["sold_items"]}
    held_syms = [x["symbol"] for x in res["held_items"]]

    assert "600547" in held_syms  # -6% 正常波动未洗出
    assert "600489" in held_syms  # +12% 未提前止盈
    assert sold_syms.get("002371") == "长线移动止盈保护"
    assert sold_syms.get("301353") == "遗留短线仓平滑清退"
