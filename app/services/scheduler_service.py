# -*- coding: utf-8 -*-
"""AI 低频长线事件驱动调度引擎 (AutonomousScheduler)

彻底废除每日高频买入与盘中 15 分钟巡检，改为长线宏观驱动的低频节律：
1. 每日 08:30 与 18:00（含周末）：静默采集全球财经快讯；若捕获 importance==5 重大事件则触发紧急复核；
2. 交易日 15:15：盘后轻量风控巡检（更新 peak_price，仅校验 -15% 硬止损与 +35% 后回撤 15% 移动保护，零 LLM 调用）；
3. 每周日 20:00：周度宏观与板块大研判（采集含可选联网搜索 -> 合成宏观研报 -> 更新板块主线 -> 复核持仓逻辑卡 -> 生成调仓计划）；
4. 交易日 09:40 / 14:40：仅当存在待平仓队列或本周调仓计划时低频执行，其余时间静默持有；
5. 全局一键急停断电熔断 (Kill Switch)。
"""

import threading
import time
from datetime import datetime, date, time as dtime
from typing import Dict, Any, List, Optional
from enum import Enum

from app.core.config import logger
from app.services.auto_trader import auto_trader
from app.services.macro_intel_service import macro_intel_service
from app.services.sector_research_service import sector_research_service


class SchedulerState(str, Enum):
    STOPPED = "STOPPED"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    EMERGENCY_STOP = "EMERGENCY"
    EMERGENCY = "EMERGENCY"


class AutonomousScheduler:
    """AI 长线无人值守调度引擎单例"""

    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super(AutonomousScheduler, cls).__new__(cls)
                cls._instance._init_scheduler()
        return cls._instance

    def _init_scheduler(self):
        self.state = SchedulerState.STOPPED
        self.account_type = "AI"
        self.strategy_mode = "LONG_TERM_MACRO"
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._audit_logs: List[Dict[str, Any]] = []
        self._last_executed_actions: Dict[str, str] = {}
        self._has_weekly_rebalance_plan: bool = False
        self._has_pending_sell_review: bool = False
        logger.info("AutonomousScheduler (长线宏观模式) 初始化就绪，当前状态: %s", self.state)

    @property
    def is_running(self) -> bool:
        return self.state == SchedulerState.RUNNING

    @property
    def is_active(self) -> bool:
        return self.state == SchedulerState.RUNNING

    @property
    def is_emergency(self) -> bool:
        return self.state in (SchedulerState.EMERGENCY, SchedulerState.EMERGENCY_STOP)

    def is_trade_day(self, current_dt: Optional[datetime] = None) -> bool:
        """判断是否为 A 股交易日（周一至周五）"""
        dt = current_dt or datetime.now()
        return dt.weekday() < 5

    def is_trade_time(self, current_dt: Optional[datetime] = None) -> bool:
        """判断当前时间是否处于 A 股盘中交易时段"""
        if not self.is_trade_day(current_dt):
            return False
        dt = current_dt or datetime.now()
        t = dt.time()
        morning_trade = dtime(9, 30) <= t <= dtime(11, 30)
        afternoon_trade = dtime(13, 0) <= t <= dtime(15, 0)
        return morning_trade or afternoon_trade

    def get_current_phase_info(self, current_dt: Optional[datetime] = None) -> Dict[str, Any]:
        """获取当前长线调度周期阶段描述"""
        dt = current_dt or datetime.now()
        t = dt.time()

        if dt.weekday() == 6:
            return {
                "is_trading": False,
                "phase_name": "周末休市 (周度宏观与板块研判窗)",
                "next_action": "周日 20:00 周度世界局势与板块大研判" if t < dtime(20, 0) else "周一 09:40 执行调仓与建仓",
            }
        if not self.is_trade_day(dt):
            return {
                "is_trading": False,
                "phase_name": "周末非交易日 (全球局势静默监控)",
                "next_action": "每日 08:30 / 18:00 情报采集；周日 20:00 周度大研判",
            }

        if t < dtime(9, 15):
            return {
                "is_trading": False,
                "phase_name": "盘前准备与早间全球快讯窗口",
                "next_action": "09:40 执行待调仓队列（若无计划则静默持有）",
            }
        elif dtime(9, 15) <= t < dtime(9, 30):
            return {
                "is_trading": False,
                "phase_name": "集合竞价期 (长线静默)",
                "next_action": "09:40 检查本周调仓或逻辑证伪执行队列",
            }
        elif dtime(9, 30) <= t < dtime(14, 30):
            return {
                "is_trading": True,
                "phase_name": "盘中长线静默持有期（无高频巡检）",
                "next_action": "15:15 盘后轻量风控扫描",
            }
        elif dtime(14, 30) <= t <= dtime(15, 0):
            return {
                "is_trading": True,
                "phase_name": "尾盘定型执行窗口 (14:30 - 15:00)",
                "next_action": "14:40 低频调仓复查 / 15:15 盘后轻量风控",
            }
        elif dtime(15, 0) < t <= dtime(18, 30):
            return {
                "is_trading": False,
                "phase_name": "盘后风控与晚间情报复盘期",
                "next_action": "15:15 轻量风控 / 18:00 全球快讯采集",
            }
        else:
            return {
                "is_trading": False,
                "phase_name": "夜间全球市场监控期",
                "next_action": "次日 08:30 全球财经情报采集",
            }

    def start(self, account_type: str = "AI") -> bool:
        """启动长线事件驱动后台守护线程"""
        with self._lock:
            if self.state in (SchedulerState.EMERGENCY, SchedulerState.EMERGENCY_STOP):
                logger.warning("当前处于全局急停断电锁定状态，禁止启动！必须先手动执行解除急停。")
                return False

            if self.state == SchedulerState.RUNNING:
                return True

            self.account_type = account_type
            self.state = SchedulerState.RUNNING
            self._stop_event.clear()

            self._thread = threading.Thread(
                target=self._run_loop,
                name="AutonomousSchedulerThread",
                daemon=True,
            )
            self._thread.start()
            self._record_log("SYSTEM", "启动长线托管", f"成功启动 [{account_type}] 账户世界局势长线低频调度线程")
            logger.info("AutonomousScheduler (长线模式) 成功启动，接管账户: %s", account_type)
            return True

    def pause(self) -> bool:
        with self._lock:
            self.state = SchedulerState.PAUSED
            self._record_log("SYSTEM", "暂停托管", "用户手动暂停了 AI 长线调度")
            return True

    def resume(self) -> bool:
        with self._lock:
            if self.state == SchedulerState.EMERGENCY_STOP:
                return False
            self.state = SchedulerState.RUNNING
            self._record_log("SYSTEM", "恢复托管", "用户手动恢复了 AI 长线调度")
            return True

    def emergency_stop(self, reason: str = "") -> Dict[str, Any]:
        """触发全局一键急停断电熔断 (Kill Switch)"""
        with self._lock:
            self.state = SchedulerState.EMERGENCY_STOP
            self._stop_event.set()
            detail = f"原因: {reason}" if reason else "系统进入绝对安全防御状态"
            msg = f"紧急急停断电已触发！{detail}。所有自动化调度线程已强行熔断锁死。"
            self._record_log("SECURITY", "紧急断电", msg)
            logger.critical(msg)
            return {"success": True, "state": self.state, "msg": msg}

    def reset_emergency_stop(self) -> bool:
        with self._lock:
            self.state = SchedulerState.STOPPED
            self._stop_event.clear()
            self._record_log("SECURITY", "解除急停", "管理员解除了紧急断电锁定，系统恢复初始就绪态")
            return True

    def _run_loop(self):
        logger.info("AutonomousScheduler 长线节律守护循环进入监听状态...")
        while not self._stop_event.is_set():
            try:
                if self.state == SchedulerState.RUNNING:
                    self._check_and_dispatch()
            except Exception as e:
                logger.error("AutonomousScheduler 节律检查循环异常: %s", str(e), exc_info=True)

            for _ in range(15):
                if self._stop_event.is_set():
                    break
                time.sleep(1)

    def _check_and_dispatch(self, current_dt: Optional[datetime] = None):
        """按低频长线节点调度任务（支持注入 current_dt 用于单元测试）"""
        now = current_dt or datetime.now()
        today_str = now.strftime("%Y-%m-%d")
        t = now.time()

        # 1. 每日 08:30 / 18:00 静默采集全球财经快讯（含周末）
        for slot_label, start_t, end_t in [
            ("INTEL_AM", dtime(8, 30), dtime(8, 45)),
            ("INTEL_PM", dtime(18, 0), dtime(18, 15)),
        ]:
            key_intel = f"{today_str}_{slot_label}"
            if start_t <= t < end_t and key_intel not in self._last_executed_actions:
                self._last_executed_actions[key_intel] = now.strftime("%H:%M")
                self._record_log("INTEL", "情报采集", f"触发 {now.strftime('%H:%M')} 全球财经快讯静默采集")
                threading.Thread(target=self._execute_intel_collect, daemon=True).start()

        # 2. 周日 20:00 每周宏观与板块大研判
        key_weekly = f"{today_str}_WEEKLY_MACRO"
        if now.weekday() == 6 and dtime(20, 0) <= t < dtime(20, 20) and key_weekly not in self._last_executed_actions:
            self._last_executed_actions[key_weekly] = now.strftime("%H:%M")
            self._record_log("MACRO_WEEKLY", "周度大研判", "触发周日 20:00 世界局势汇总、板块主线推演与持仓逻辑审计")
            threading.Thread(target=self._execute_weekly_macro_review, daemon=True).start()

        if not self.is_trade_day(now):
            return

        # 3. 交易日 09:40 消费待调仓或应急平仓队列
        key_exec_am = f"{today_str}_TRADE_WINDOW_AM"
        if dtime(9, 40) <= t < dtime(9, 55) and key_exec_am not in self._last_executed_actions:
            if self._has_pending_sell_review or self._has_weekly_rebalance_plan:
                self._last_executed_actions[key_exec_am] = now.strftime("%H:%M")
                self._record_log("REBALANCE", "交易窗口执行", "检测到调仓/应急复核计划，执行低频长线买卖撮合")
                threading.Thread(target=self._execute_rebalance_window, daemon=True).start()

        # 4. 交易日 14:40 仅在仍有待执行调仓队列时补充执行
        key_exec_pm = f"{today_str}_TRADE_WINDOW_PM"
        if dtime(14, 40) <= t < dtime(14, 50) and key_exec_pm not in self._last_executed_actions:
            if self._has_pending_sell_review or self._has_weekly_rebalance_plan:
                self._last_executed_actions[key_exec_pm] = now.strftime("%H:%M")
                self._record_log("REBALANCE_PM", "尾盘调仓复查", "执行剩余调仓或应急逻辑平仓任务")
                threading.Thread(target=self._execute_rebalance_window, daemon=True).start()

        # 5. 交易日 15:15 盘后轻量风控扫描（零 LLM 调用，仅更新 peak_price 与 -15% / +35% 后回撤 15%）
        key_light_risk = f"{today_str}_POST_CLOSE_RISK"
        if dtime(15, 15) <= t < dtime(15, 30) and key_light_risk not in self._last_executed_actions:
            self._last_executed_actions[key_light_risk] = now.strftime("%H:%M")
            self._record_log("RISK_LIGHT", "盘后轻量风控", "触发 15:15 盘后持仓峰值刷新与宽幅止损/移动止盈校验")
            threading.Thread(target=self._execute_post_close_light_risk, daemon=True).start()

    def _execute_intel_collect(self):
        """静默采集全球财经快讯；捕获 importance==5 重大事件则自动触发应急逻辑复核"""
        try:
            res = macro_intel_service.collect_global_news(include_web_search=False)
            added = res.get("added_count", 0)
            self._record_log("INTEL_DONE", f"情报入库 ({added}条)", f"多通道采集完成，新增 {added} 条世界局势快讯")
            if res.get("has_critical"):
                titles = "；".join(e["title"] for e in res.get("critical_events", [])[:2])
                self.trigger_major_event_review(event_title=titles)
        except Exception as e:
            logger.error("全球快讯定时采集异常: %s", str(e))
            self._record_log("ERROR", "采集异常", str(e))

    def trigger_major_event_review(self, event_title: str = "") -> Dict[str, Any]:
        """重大事件应急逻辑复核（合成宏观简报 -> 更新板块 -> 审计持仓逻辑卡）"""
        logger.info(">>> 触发重大世界局势事件应急逻辑复核: %s <<<", event_title or "重大事件")
        try:
            report = macro_intel_service.generate_macro_report()
            sec_res = sector_research_service.evaluate_sectors(report=report)
            rev_res = auto_trader.review_position_theses(account_type=self.account_type)
            invalidated = [
                r for r in rev_res.get("reviews", [])
                if str(r.get("last_review_status", "")).upper() == "INVALIDATED"
            ]
            if invalidated:
                self._has_pending_sell_review = True
            self._record_log(
                "EVENT_REVIEW",
                "重大事件复核",
                f"事件 [{event_title[:30]}] 复核完成：板块已同步，逻辑证伪待处理 {len(invalidated)} 支",
            )
            return {
                "success": True,
                "report": report,
                "sectors": sec_res,
                "invalidated_count": len(invalidated),
            }
        except Exception as e:
            logger.error("重大事件应急逻辑复核异常: %s", str(e))
            self._record_log("ERROR", "事件复核异常", str(e))
            return {"success": False, "error": str(e)}

    def _execute_weekly_macro_review(self):
        """每周日 20:00 完整大研判"""
        try:
            macro_intel_service.collect_global_news(include_web_search=True)
            report = macro_intel_service.generate_macro_report()
            sector_research_service.sync_industry_mapping()
            sector_research_service.evaluate_sectors(report=report)
            auto_trader.review_position_theses(account_type=self.account_type)
            self._has_weekly_rebalance_plan = True
            self._has_pending_sell_review = True
            self._record_log("MACRO_WEEKLY_DONE", "周度大研判完成", "世界局势、看多板块与持仓逻辑审计已更新，已生成下周调仓计划")
        except Exception as e:
            logger.error("周度宏观大研判执行异常: %s", str(e))
            self._record_log("ERROR", "周度研判异常", str(e))

    def _execute_post_close_light_risk(self):
        """盘后轻量风控巡检（零 LLM 调用）"""
        try:
            res = auto_trader.execute_auto_selling(
                account_type=self.account_type,
                stop_loss_pct=None,
                take_profit_pct=None,
                enable_tech_breakdown=True,
                enable_llm_eval=False,
                light_mode=True,
            )
            sold_cnt = res.get("sold_count", 0)
            self._record_log("RISK_LIGHT_DONE", f"轻量风控完成 (触发{sold_cnt}支)", res.get("msg", ""))
        except Exception as e:
            logger.error("盘后轻量风控异常: %s", str(e))
            self._record_log("ERROR", "风控异常", str(e))

    def _execute_rebalance_window(self):
        """交易窗口低频执行平仓与长线龙头建仓"""
        try:
            if self._has_pending_sell_review:
                sell_res = auto_trader.execute_auto_selling(
                    account_type=self.account_type,
                    enable_tech_breakdown=True,
                    enable_llm_eval=True,
                    light_mode=False,
                )
                self._has_pending_sell_review = False
                self._record_log("REBALANCE_SELL", f"逻辑平仓 ({sell_res.get('sold_count', 0)}支)", sell_res.get("msg", ""))

            if self._has_weekly_rebalance_plan:
                buy_res = auto_trader.execute_auto_trading(account_type=self.account_type, max_buy_count=2)
                self._has_weekly_rebalance_plan = False
                self._record_log("REBALANCE_BUY", f"长线建仓 ({buy_res.get('executed_count', 0)}支)", buy_res.get("msg", ""))
        except Exception as e:
            logger.error("交易窗口调仓执行异常: %s", str(e))
            self._record_log("ERROR", "调仓异常", str(e))

    def _record_log(self, category: str, action: str, detail: str):
        entry = {
            "timestamp": datetime.now().strftime("%H:%M:%S"),
            "date": datetime.now().strftime("%Y-%m-%d"),
            "category": category,
            "action": action,
            "detail": detail,
        }
        self._audit_logs.insert(0, entry)
        if len(self._audit_logs) > 50:
            self._audit_logs.pop()

    def get_status(self) -> Dict[str, Any]:
        phase_info = self.get_current_phase_info()
        return {
            "state": self.state,
            "strategy_mode": self.strategy_mode,
            "is_running": self.state == SchedulerState.RUNNING,
            "is_active": self.state == SchedulerState.RUNNING,
            "is_emergency": self.is_emergency,
            "account_type": self.account_type,
            "is_trading_time": phase_info["is_trading"],
            "current_phase": phase_info["phase_name"],
            "next_action": phase_info["next_action"],
            "next_action_info": phase_info["next_action"],
            "has_weekly_rebalance_plan": self._has_weekly_rebalance_plan,
            "has_pending_sell_review": self._has_pending_sell_review,
            "recent_logs": self._audit_logs[:15],
            "audit_logs": self._audit_logs[:20],
            "total_logs_count": len(self._audit_logs),
        }


# 全局无人值守调度引擎单例
scheduler_service = AutonomousScheduler()
