# -*- coding: utf-8 -*-
"""数据库与本地持久化模块

基于 SQLite 与 SQLAlchemy 实现股票基础代码表、自选股池、
AI 诊断研报与智能筛选策略的本地持久化与事务管理。
"""

from datetime import datetime
from typing import List, Optional, Dict, Any
from sqlalchemy import (
    create_engine, Column, Integer, String, Float, Text, DateTime, Boolean, Index
)
from sqlalchemy.orm import declarative_base, sessionmaker, scoped_session
from app.core.config import config, logger

Base = declarative_base()

class StockBasic(Base):
    """A 股股票基础信息与简要行情表"""
    __tablename__ = "stock_basic"

    id = Column(Integer, primary_key=True, autoincrement=True)
    symbol = Column(String(16), unique=True, nullable=False, index=True, comment="股票代码，如 600519")
    name = Column(String(64), nullable=False, index=True, comment="股票简称，如 贵州茅台")
    industry = Column(String(64), default="未知", index=True, comment="所属细分行业")
    market = Column(String(16), default="主板", comment="板块：主板/创业板/科创板/北交所")
    
    # 最新基础量价与估值指标
    close_price = Column(Float, default=0.0, comment="最新收盘价")
    change_pct = Column(Float, default=0.0, comment="最新涨跌幅(%)")
    volume = Column(Float, default=0.0, comment="成交量(手)")
    turnover_rate = Column(Float, default=0.0, comment="换手率(%)")
    pe_ratio = Column(Float, default=0.0, comment="市盈率(TTM)")
    pb_ratio = Column(Float, default=0.0, comment="市净率")
    total_market_val = Column(Float, default=0.0, comment="总市值(亿元)")
    
    # 常用技术指标快照
    ma5 = Column(Float, default=0.0, comment="5日均线")
    ma20 = Column(Float, default=0.0, comment="20日均线")
    rsi6 = Column(Float, default=0.0, comment="RSI(6)")
    macd = Column(Float, default=0.0, comment="MACD差离值")

    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, comment="更新时间戳")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "name": self.name,
            "industry": self.industry,
            "market": self.market,
            "close_price": self.close_price,
            "change_pct": self.change_pct,
            "volume": self.volume,
            "turnover_rate": self.turnover_rate,
            "pe_ratio": self.pe_ratio,
            "pb_ratio": self.pb_ratio,
            "total_market_val": self.total_market_val,
            "ma5": self.ma5,
            "ma20": self.ma20,
            "rsi6": self.rsi6,
            "macd": self.macd,
            "updated_at": self.updated_at.strftime("%Y-%m-%d %H:%M:%S") if self.updated_at else "",
        }

class Watchlist(Base):
    """自选股池管理表"""
    __tablename__ = "watchlist"

    id = Column(Integer, primary_key=True, autoincrement=True)
    symbol = Column(String(16), unique=True, nullable=False, index=True, comment="股票代码")
    group_name = Column(String(64), default="默认自选", comment="分组名称")
    notes = Column(Text, default="", comment="投资笔记或自定义标签")
    alert_high = Column(Float, nullable=True, comment="上限止盈提醒价")
    alert_low = Column(Float, nullable=True, comment="下限止损提醒价")
    created_at = Column(DateTime, default=datetime.now, comment="加入自选时间")

class AnalysisReport(Base):
    """个股 AI 深度研报记录表"""
    __tablename__ = "analysis_report"

    id = Column(Integer, primary_key=True, autoincrement=True)
    symbol = Column(String(16), nullable=False, index=True, comment="股票代码")
    model_name = Column(String(64), nullable=False, comment="分析使用的大模型名称")
    overall_score = Column(Float, default=0.0, comment="模型综合打分(0-100)")
    signal = Column(String(16), default="中性", comment="评级方向：看多/中性/看空")
    report_markdown = Column(Text, nullable=False, comment="报告全文 Markdown")
    created_at = Column(DateTime, default=datetime.now, comment="生成时间")

class ScreenerStrategy(Base):
    """用户自定义筛选策略持久化表"""
    __tablename__ = "screener_strategy"

    id = Column(Integer, primary_key=True, autoincrement=True)
    title = Column(String(128), nullable=False, comment="策略名称")
    rules_json = Column(Text, nullable=False, comment="过滤规则集合序列化")
    nl_prompt = Column(Text, default="", comment="原始自然语言提示词")
    created_at = Column(DateTime, default=datetime.now, comment="创建时间")

class VirtualAccount(Base):
    """虚拟账户表（人手模式 vs AI 智能模式）"""
    __tablename__ = "virtual_accounts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_type = Column(String(32), unique=True, nullable=False, index=True, comment="MANUAL 手动 / AI 智能")
    initial_capital = Column(Float, default=1000000.0, comment="初始设定本金")
    available_cash = Column(Float, default=1000000.0, comment="可用流动资金")
    created_at = Column(DateTime, default=datetime.now, comment="创建时间")
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, comment="更新时间")

class VirtualPosition(Base):
    """虚拟账户当前持仓明细表"""
    __tablename__ = "virtual_positions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_type = Column(String(32), nullable=False, index=True, comment="归属账户 MANUAL / AI")
    symbol = Column(String(16), nullable=False, index=True, comment="股票代码")
    name = Column(String(64), nullable=False, comment="股票名称")
    total_amount = Column(Integer, default=0, comment="总持股数")
    available_amount = Column(Integer, default=0, comment="今日可卖股数 (遵循 T+1)")
    cost_price = Column(Float, default=0.0, comment="持仓均价(元)")
    current_price = Column(Float, default=0.0, comment="最新现价(元)")
    last_buy_date = Column(String(32), default="", comment="最近买入日期 YYYY-MM-DD")
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, comment="更新时间")

class VirtualTrade(Base):
    """虚拟交易成交流水记录表"""
    __tablename__ = "virtual_trades"

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_type = Column(String(32), nullable=False, index=True, comment="操盘账户 MANUAL / AI")
    symbol = Column(String(16), nullable=False, index=True, comment="股票代码")
    name = Column(String(64), nullable=False, comment="股票名称")
    action = Column(String(16), nullable=False, comment="BUY 买入 / SELL 卖出")
    price = Column(Float, nullable=False, comment="成交单价(元)")
    amount = Column(Integer, nullable=False, comment="成交股数")
    total_value = Column(Float, nullable=False, comment="成交总额(元)")
    tax_fee = Column(Float, default=0.0, comment="印花税(元)")
    commission_fee = Column(Float, default=0.0, comment="券商佣金(元)")
    realized_pnl = Column(Float, default=0.0, comment="平仓结算实现盈亏(元)")
    realized_pct = Column(Float, default=0.0, comment="平仓实现收益率(%)")
    reason = Column(Text, default="", comment="建仓理由或平仓逻辑")
    trade_time = Column(DateTime, default=datetime.now, index=True, comment="成交时间戳")

class TraderSkill(Base):
    """AI 操盘技能库与实战复盘经验规则表"""
    __tablename__ = "trader_skills"

    id = Column(Integer, primary_key=True, autoincrement=True)
    category = Column(String(64), default="趋势突破", comment="技能类别: 趋势突破/逢低伏击/破位止损/仓位纪律")
    rule_title = Column(String(128), nullable=False, comment="军规标题")
    rule_markdown = Column(Text, nullable=False, comment="实战军规核心逻辑与反思经验")
    win_rate_score = Column(Float, default=80.0, comment="胜率参考分")
    from_symbol = Column(String(16), default="", comment="归因源股票代码")
    is_active = Column(Boolean, default=True, index=True, comment="是否激活注入 Prompt")
    created_at = Column(DateTime, default=datetime.now, comment="沉淀时间")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "category": self.category,
            "rule_title": self.rule_title,
            "rule_markdown": self.rule_markdown,
            "win_rate_score": self.win_rate_score,
            "from_symbol": self.from_symbol,
            "is_active": self.is_active,
            "created_at": self.created_at.strftime("%Y-%m-%d %H:%M:%S") if self.created_at else "",
        }


class MacroEvent(Base):
    """世界局势与宏观财经事件库"""
    __tablename__ = "macro_events"

    id = Column(Integer, primary_key=True, autoincrement=True)
    event_hash = Column(String(64), unique=True, nullable=False, index=True, comment="标题规范化 MD5 去重摘要")
    title = Column(String(256), nullable=False, comment="事件标题")
    summary = Column(Text, nullable=False, default="", comment="事件核心内容摘要")
    category = Column(String(32), default="地缘政治", index=True, comment="五维分类")
    source = Column(String(32), default="cls", index=True, comment="来源标识: cls/sina/akshare/web_search/manual")
    importance = Column(Integer, default=3, index=True, comment="重要度评分 1~5，人工录入默认为 5")
    published_at = Column(DateTime, default=datetime.now, index=True, comment="事件发布时间")
    created_at = Column(DateTime, default=datetime.now, comment="入库时间")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "event_hash": self.event_hash,
            "title": self.title,
            "summary": self.summary,
            "category": self.category,
            "source": self.source,
            "importance": self.importance,
            "published_at": self.published_at.strftime("%Y-%m-%d %H:%M:%S") if self.published_at else "",
            "created_at": self.created_at.strftime("%Y-%m-%d %H:%M:%S") if self.created_at else "",
        }


class MacroTrendReport(Base):
    """世界局势大趋势研报"""
    __tablename__ = "macro_trend_reports"

    id = Column(Integer, primary_key=True, autoincrement=True)
    report_date = Column(String(16), nullable=False, index=True, comment="研报日期 YYYY-MM-DD")
    macro_regime = Column(String(64), nullable=False, default="均衡观察", comment="宏观定调标签")
    key_drivers_json = Column(Text, nullable=False, default="[]", comment="核心国际驱动变量 JSON 数组")
    summary_markdown = Column(Text, nullable=False, default="", comment="世界局势与大趋势分析正文")
    model_name = Column(String(64), nullable=False, default="", comment="生成研报所使用的模型名称")
    created_at = Column(DateTime, default=datetime.now, index=True, comment="生成时间")

    def to_dict(self) -> Dict[str, Any]:
        import json
        try:
            drivers = json.loads(self.key_drivers_json or "[]")
        except Exception:
            drivers = []
        return {
            "id": self.id,
            "report_date": self.report_date,
            "macro_regime": self.macro_regime,
            "key_drivers": drivers,
            "key_drivers_json": self.key_drivers_json,
            "summary_markdown": self.summary_markdown,
            "model_name": self.model_name,
            "created_at": self.created_at.strftime("%Y-%m-%d %H:%M:%S") if self.created_at else "",
        }


class SectorThesis(Base):
    """板块主线逻辑表"""
    __tablename__ = "sector_theses"

    id = Column(Integer, primary_key=True, autoincrement=True)
    report_id = Column(Integer, nullable=False, index=True, comment="关联 macro_trend_reports.id")
    sector_name = Column(String(64), nullable=False, index=True, comment="标准赛道名称")
    stance = Column(String(16), nullable=False, default="BULLISH", index=True, comment="立场: BULLISH / AVOID")
    confidence = Column(Float, default=75.0, comment="逻辑置信度评分 0~100")
    horizon = Column(String(32), default="3-12个月", comment="逻辑兑现周期")
    thesis_logic = Column(Text, nullable=False, default="", comment="世界局势至该板块的传导因果链")
    invalidation_conditions = Column(Text, nullable=False, default="", comment="逻辑证伪条件")
    is_active = Column(Boolean, default=True, index=True, comment="是否为当前生效配置")
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, comment="更新时间")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "report_id": self.report_id,
            "sector_name": self.sector_name,
            "stance": self.stance,
            "confidence": self.confidence,
            "horizon": self.horizon,
            "thesis_logic": self.thesis_logic,
            "invalidation_conditions": self.invalidation_conditions,
            "is_active": self.is_active,
            "updated_at": self.updated_at.strftime("%Y-%m-%d %H:%M:%S") if self.updated_at else "",
        }


class PositionThesis(Base):
    """持仓长线投资逻辑卡"""
    __tablename__ = "position_theses"

    id = Column(Integer, primary_key=True, autoincrement=True)
    account_type = Column(String(32), nullable=False, default="AI", index=True, comment="归属账户 AI / MANUAL")
    symbol = Column(String(16), nullable=False, index=True, comment="6 位股票代码")
    name = Column(String(64), nullable=False, default="", comment="股票简称")
    sector_name = Column(String(64), default="", index=True, comment="所属标准赛道名称")
    sector_thesis_id = Column(Integer, nullable=True, comment="关联 sector_theses.id")
    buy_logic = Column(Text, nullable=False, default="", comment="建仓核心长线逻辑")
    invalidation_conditions = Column(Text, nullable=False, default="", comment="持仓退出触发的证伪条件")
    entry_price = Column(Float, default=0.0, comment="首次建仓参考成本价")
    peak_price = Column(Float, default=0.0, comment="建仓后持续追踪的最高价")
    last_review_status = Column(String(24), default="VALID", index=True, comment="VALID / WEAKENING / INVALIDATED / LEGACY")
    last_review_note = Column(Text, default="", comment="最近一次逻辑复核结论")
    last_reviewed_at = Column(DateTime, nullable=True, comment="最近一次复核时间")
    status = Column(String(16), default="OPEN", index=True, comment="生命周期状态: OPEN / CLOSED")
    created_at = Column(DateTime, default=datetime.now, comment="创建时间")
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now, comment="更新时间")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "account_type": self.account_type,
            "symbol": self.symbol,
            "name": self.name,
            "sector_name": self.sector_name,
            "sector_thesis_id": self.sector_thesis_id,
            "buy_logic": self.buy_logic,
            "invalidation_conditions": self.invalidation_conditions,
            "entry_price": self.entry_price,
            "peak_price": self.peak_price,
            "last_review_status": self.last_review_status,
            "last_review_note": self.last_review_note,
            "last_reviewed_at": self.last_reviewed_at.strftime("%Y-%m-%d %H:%M:%S") if self.last_reviewed_at else "",
            "status": self.status,
            "created_at": self.created_at.strftime("%Y-%m-%d %H:%M:%S") if self.created_at else "",
            "updated_at": self.updated_at.strftime("%Y-%m-%d %H:%M:%S") if self.updated_at else "",
        }


class DatabaseManager:
    """本地数据库会话管理器"""

    def __init__(self):
        self.db_uri = f"sqlite:///{config.db_path}"
        self.engine = create_engine(
            self.db_uri,
            echo=False,
            connect_args={"check_same_thread": False},  # 支持多线程并发读写
        )
        self.session_factory = sessionmaker(bind=self.engine)
        self.Session = scoped_session(self.session_factory)
        self._init_db()

    def rebind_database(self, db_uri: str):
        """重新绑定数据库连接地址并自动建表（供测试环境隔离使用）"""
        try:
            self.Session.remove()
            if self.engine is not None:
                self.engine.dispose()
        except Exception as e:
            logger.debug("释放旧数据库连接池时忽略异常: %s", str(e))

        self.db_uri = db_uri
        self.engine = create_engine(
            db_uri,
            echo=False,
            connect_args={"check_same_thread": False},
        )
        self.session_factory = sessionmaker(bind=self.engine)
        self.Session = scoped_session(self.session_factory)
        self._init_db()

    def _init_db(self):
        """自动建表与升级结构"""
        try:
            Base.metadata.create_all(self.engine)
            logger.info("SQLite 数据库初始化与表结构校验完成。路径: %s", self.db_uri)
        except Exception as e:
            logger.error("数据库初始化异常: %s", str(e))

    def get_session(self):
        """获取独立数据库会话上下文"""
        return self.Session()

# 全局数据库管理器导出
db_manager = DatabaseManager()
