# -*- coding: utf-8 -*-
"""长线龙头自动建仓与逻辑主导型持仓托管中枢 (AutoTrader)

核心链路：
1. 严格从当前活跃的长期看多板块 (`BULLISH` 且置信度 >= 75) 核心龙头池内选股，屏蔽 `AVOID` 板块；
2. 硬过滤剔除 ST/退市、小微盘股 (<100 亿 / 稀缺细分 <50 亿)、亏损股与近 20 日过热追高股 (>35%)；
3. 融合真实财务指标与 MA60/MA120/MA250 长周期技术位置排序，注入宏观简报与长线军规交由大模型终审；
4. 仓位纪律：总持仓 <= 5 支、单板块 <= 2 支、单票上限 25%（首仓 15%~20%，逻辑强化回踩可补至 25%）；
5. 每次买入自动绑定 `position_theses` 长线投资逻辑卡；
6. 逻辑主导型退出机制：宏观/板块逻辑证伪 -> 长周期破位(MA60+MA120)叠加逻辑转弱 -> -15% 宽幅硬止损 -> +35% 后回撤 15% 移动止盈；
7. 大模型不可用或异常时严禁盲买，保持空仓观望。
"""

from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
import pandas as pd
from sqlalchemy import desc

from app.core.config import config, logger
from app.core.database import db_manager, PositionThesis
from app.data.fetcher import data_fetcher
from app.data.indicators import indicator_engine
from app.ai.llm_client import llm_client
from app.ai.parser import output_parser
from app.ai.skill_engine import skill_engine
from app.ai.prompts import (
    LONG_TERM_TRADE_SYSTEM_PROMPT,
    LONG_TERM_TRADE_USER_TEMPLATE,
    THESIS_REVIEW_SYSTEM_PROMPT,
    THESIS_REVIEW_USER_TEMPLATE,
)
from app.services.trading_service import trading_service
from app.services.macro_intel_service import macro_intel_service
from app.services.sector_research_service import sector_research_service


class AutoTrader:
    """世界局势驱动的长线 AI 操盘执行中枢"""

    def _is_llm_available_or_mocked(self) -> bool:
        """检查大模型后端是否可用（含测试打桩场景），不可用时严禁盲买"""
        if getattr(llm_client, "_get_client", None) and llm_client._get_client() is not None:
            return True
        # 检测是否被单元测试 monkeypatch / mock.patch
        if not hasattr(llm_client.chat_complete, "__func__"):
            return True
        if llm_client.chat_complete.__func__ is not type(llm_client).chat_complete:
            return True
        return False

    def list_position_theses(
        self,
        account_type: str = "AI",
        status: Optional[str] = "OPEN",
    ) -> List[Dict[str, Any]]:
        """查询账户持仓长线投资逻辑卡列表"""
        session = db_manager.get_session()
        try:
            q = session.query(PositionThesis).filter(
                PositionThesis.account_type == account_type.upper()
            )
            if status:
                q = q.filter(PositionThesis.status == status.upper())
            rows = q.order_by(desc(PositionThesis.updated_at), desc(PositionThesis.id)).all()
            return [r.to_dict() for r in rows]
        finally:
            session.close()

    def _upsert_position_thesis(
        self,
        account_type: str,
        symbol: str,
        name: str,
        sector_name: str,
        sector_thesis_id: Optional[int],
        buy_logic: str,
        invalidation_conditions: str,
        entry_price: float,
        review_status: str = "VALID",
    ):
        """写入或更新持仓长线投资逻辑卡"""
        sym = str(symbol).zfill(6)
        session = db_manager.get_session()
        try:
            row = (
                session.query(PositionThesis)
                .filter_by(account_type=account_type.upper(), symbol=sym, status="OPEN")
                .first()
            )
            if row:
                row.name = name or row.name
                row.sector_name = sector_name or row.sector_name
                if sector_thesis_id is not None:
                    row.sector_thesis_id = sector_thesis_id
                if buy_logic:
                    row.buy_logic = buy_logic
                if invalidation_conditions:
                    row.invalidation_conditions = invalidation_conditions
                row.peak_price = max(float(row.peak_price or 0.0), float(entry_price or 0.0))
                row.last_review_status = review_status
                row.last_reviewed_at = datetime.now()
            else:
                row = PositionThesis(
                    account_type=account_type.upper(),
                    symbol=sym,
                    name=name,
                    sector_name=sector_name,
                    sector_thesis_id=sector_thesis_id,
                    buy_logic=buy_logic,
                    invalidation_conditions=invalidation_conditions,
                    entry_price=float(entry_price or 0.0),
                    peak_price=float(entry_price or 0.0),
                    last_review_status=review_status,
                    last_review_note="建仓初始化逻辑卡",
                    last_reviewed_at=datetime.now(),
                    status="OPEN",
                )
                session.add(row)
            session.commit()
        except Exception as e:
            session.rollback()
            logger.error("写入/更新持仓逻辑卡异常 [%s]: %s", sym, str(e))
        finally:
            session.close()

    def _close_position_thesis(self, account_type: str, symbol: str, close_note: str = ""):
        """平仓后归档对应逻辑卡"""
        sym = str(symbol).zfill(6)
        session = db_manager.get_session()
        try:
            rows = (
                session.query(PositionThesis)
                .filter_by(account_type=account_type.upper(), symbol=sym, status="OPEN")
                .all()
            )
            for row in rows:
                row.status = "CLOSED"
                if close_note:
                    row.last_review_note = close_note
                row.last_reviewed_at = datetime.now()
            session.commit()
        except Exception as e:
            session.rollback()
            logger.error("归档持仓逻辑卡异常 [%s]: %s", sym, str(e))
        finally:
            session.close()

    def _sync_theses_and_peaks(self, account_type: str, positions: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        """确保所有当前持仓均有逻辑卡（旧无卡持仓自动补建 LEGACY 记录），并刷新 peak_price"""
        session = db_manager.get_session()
        thesis_map: Dict[str, Dict[str, Any]] = {}
        try:
            for pos in positions:
                sym = str(pos["symbol"]).zfill(6)
                cur_p = float(pos.get("current_price") or pos.get("cost_price") or 0.0)
                cost_p = float(pos.get("cost_price") or cur_p or 0.0)
                row = (
                    session.query(PositionThesis)
                    .filter_by(account_type=account_type.upper(), symbol=sym, status="OPEN")
                    .first()
                )
                if not row:
                    inferred_sector = sector_research_service.get_symbol_sector(sym)
                    row = PositionThesis(
                        account_type=account_type.upper(),
                        symbol=sym,
                        name=pos.get("name", sym),
                        sector_name=inferred_sector,
                        buy_logic="策略升级前的历史遗留持仓（无原始长线逻辑卡），待结合世界局势评估去留。",
                        invalidation_conditions="与当前世界局势主线不符或不符合板块龙头门槛时平滑清退。",
                        entry_price=cost_p,
                        peak_price=max(cost_p, cur_p),
                        last_review_status="LEGACY",
                        last_review_note="自动纳管的历史遗留仓位",
                        last_reviewed_at=datetime.now(),
                        status="OPEN",
                    )
                    session.add(row)
                    session.flush()
                else:
                    if row.entry_price <= 0 and cost_p > 0:
                        row.entry_price = cost_p
                    if cur_p > float(row.peak_price or 0.0):
                        row.peak_price = cur_p

                thesis_map[sym] = row.to_dict()
            session.commit()
        except Exception as e:
            session.rollback()
            logger.error("同步持仓逻辑卡与峰值价格异常: %s", str(e))
        finally:
            session.close()
        return thesis_map

    def execute_auto_trading(
        self,
        account_type: str = "AI",
        max_buy_count: int = 2,
    ) -> Dict[str, Any]:
        """执行世界局势 -> 看多板块 -> 长线龙头精选与建仓管线"""
        logger.info(">>> 启动 [%s] 账户长线宏观驱动建仓决策管线 <<<", account_type)

        acc_summary = trading_service.get_account_summary(account_type)
        available_cash = float(acc_summary.get("available_cash", 0.0))
        total_equity = float(acc_summary.get("total_equity", 100000.0))
        positions = trading_service.get_positions(account_type)

        max_positions = int(getattr(config, "long_term_max_positions", 5))
        max_per_sector = int(getattr(config, "long_term_max_per_sector", 2))
        max_single_weight = float(getattr(config, "long_term_max_single_weight", 0.25))

        if available_cash < 2000.0:
            msg = f"风控拦截：AI 账户可用现金仅剩 {available_cash:.2f} 元，不足以建仓一手龙头标的。"
            logger.warning(msg)
            return {"success": False, "msg": msg, "bought_items": [], "executed_count": 0}

        if not self._is_llm_available_or_mocked():
            msg = "当前大模型服务不可用或未配置 API Key，遵循长线宁缺毋滥原则，本次保持空仓观望。"
            logger.warning(msg)
            return {"success": False, "msg": msg, "bought_items": [], "executed_count": 0}

        # 同步持仓逻辑卡以统计各板块占位数
        thesis_map = self._sync_theses_and_peaks(account_type, positions)
        sector_held_counts: Dict[str, int] = {}
        held_pos_map: Dict[str, Dict[str, Any]] = {}
        for p in positions:
            sym = str(p["symbol"]).zfill(6)
            held_pos_map[sym] = p
            sec = (thesis_map.get(sym, {}) or {}).get("sector_name") or sector_research_service.get_symbol_sector(sym)
            if sec:
                sector_held_counts[sec] = sector_held_counts.get(sec, 0) + 1

        # 1. 第一步：读取活跃看多板块 (confidence >= 75) 与规避板块
        bullish_sectors = [
            s for s in sector_research_service.get_active_sectors("BULLISH")
            if float(s.get("confidence", 0.0)) >= 75.0
        ]
        avoid_sectors = sector_research_service.get_active_sectors("AVOID")
        avoid_names = {s["sector_name"] for s in avoid_sectors}

        if not bullish_sectors:
            msg = "当前尚无高置信度长期看多板块（BULLISH >= 75），请先刷新世界局势与板块主线，本次空仓观望。"
            logger.info(msg)
            return {"success": False, "msg": msg, "bought_items": [], "executed_count": 0}

        # 计算可补仓标的（逻辑完好且当前持仓市值占比 < 18%）
        add_on_allowed_symbols = set()
        for sym, pos in held_pos_map.items():
            th = thesis_map.get(sym, {})
            pos_val = float(pos.get("market_value") or (pos.get("total_amount", 0) * pos.get("current_price", 0.0)))
            weight = (pos_val / total_equity) if total_equity > 0 else 1.0
            if th.get("last_review_status") == "VALID" and weight < 0.18:
                add_on_allowed_symbols.add(sym)

        if len(positions) >= max_positions and not add_on_allowed_symbols:
            msg = f"风控拦截：AI 账户当前持仓已达分散上限（{max_positions} 支），且无符合回踩补仓条件标的。"
            logger.warning(msg)
            return {"success": False, "msg": msg, "bought_items": [], "executed_count": 0}

        # 2. 第二/三步：板块内行业龙头四步硬过滤与长周期综合排序
        candidates = self._screen_sector_leaders(
            bullish_sectors=bullish_sectors,
            avoid_names=avoid_names,
            held_symbols=set(held_pos_map.keys()),
            add_on_symbols=add_on_allowed_symbols,
            sector_held_counts=sector_held_counts,
            max_per_sector=max_per_sector,
            allow_new_symbols=(len(positions) < max_positions),
        )

        if not candidates:
            msg = "看多板块内未筛选到兼顾基本面质地与安全技术位置的龙头标的，本次耐心空仓等待。"
            logger.info(msg)
            return {"success": False, "msg": msg, "bought_items": [], "executed_count": 0}

        # 4. 第四步：注入宏观研报、板块主线与长线军规，由大模型终审裁决
        decisions = self._evaluate_long_term_candidates(
            bullish_sectors=bullish_sectors,
            candidates=candidates,
        )
        if not decisions:
            msg = "AI 长线裁决完成：当前候选龙头尚不满足安全买点或风控准则，系统决定空仓观望。"
            logger.info(msg)
            return {"success": False, "msg": msg, "bought_items": [], "executed_count": 0}

        # 5. 动态分仓与仿真撮合
        bought_items = []
        executed_count = 0
        sorted_decisions = sorted(decisions, key=lambda x: float(x.get("score", 0.0)), reverse=True)

        for item in sorted_decisions:
            if executed_count >= max_buy_count:
                break

            sym = str(item.get("symbol", "")).zfill(6)
            matched_c = next((c for c in candidates if c["symbol"] == sym), None)
            if not matched_c:
                continue

            sec_name = item.get("sector_name") or matched_c["sector_name"]
            if sec_name in avoid_names:
                logger.warning("标的 [%s] 涉及规避板块 [%s]，已拦截", sym, sec_name)
                continue

            is_add_on = sym in held_pos_map
            if not is_add_on:
                if len(held_pos_map) >= max_positions:
                    continue
                if sector_held_counts.get(sec_name, 0) >= max_per_sector:
                    logger.info("板块 [%s] 持仓已达单板块上限 %d 支，跳过 [%s]", sec_name, max_per_sector, sym)
                    continue

            curr_acc = trading_service.get_account_summary(account_type)
            curr_cash = float(curr_acc.get("available_cash", 0.0))
            curr_equity = float(curr_acc.get("total_equity", total_equity))

            price = float(matched_c["price"])
            if price <= 0:
                continue

            score = float(item.get("score", 85.0))
            target_ratio = 0.20 if score >= 88.0 else 0.15
            max_ticket_money = curr_equity * max_single_weight

            if is_add_on:
                existing_val = float(held_pos_map[sym].get("market_value") or (
                    held_pos_map[sym].get("total_amount", 0) * price
                ))
                remaining_quota = max(0.0, max_ticket_money - existing_val)
                target_money = min(curr_cash * 0.15, remaining_quota)
            else:
                target_money = min(curr_cash * target_ratio, max_ticket_money)

            target_amount = int(target_money // (price * 100)) * 100
            if target_amount < 100:
                if not is_add_on and curr_cash >= (price * 100 * 1.002) and (price * 100) <= max_ticket_money:
                    target_amount = 100
                else:
                    logger.info("可用资金或单票配额不足以建仓一手 [%s %s]，跳过", sym, matched_c["name"])
                    continue

            buy_logic = str(item.get("buy_logic") or f"契合宏观主线与 [{sec_name}] 板块龙头逻辑").strip()
            invalidation_cond = str(item.get("invalidation_conditions") or matched_c.get("sector_invalidation", "宏观或板块逻辑逆转")).strip()
            reason = f"[{sec_name}] {buy_logic}"

            ok, msg_buy = trading_service.buy_stock(
                account_type=account_type,
                symbol=sym,
                amount=target_amount,
                custom_price=price,
                name=matched_c["name"],
                reason=reason,
            )

            if ok:
                self._upsert_position_thesis(
                    account_type=account_type,
                    symbol=sym,
                    name=matched_c["name"],
                    sector_name=sec_name,
                    sector_thesis_id=matched_c.get("sector_thesis_id"),
                    buy_logic=buy_logic,
                    invalidation_conditions=invalidation_cond,
                    entry_price=price,
                    review_status="VALID",
                )
                bought_value = round(price * target_amount, 2)
                bought_items.append({
                    "symbol": sym,
                    "name": matched_c["name"],
                    "sector_name": sec_name,
                    "price": price,
                    "amount": target_amount,
                    "total_value": bought_value,
                    "score": score,
                    "reason": reason,
                    "buy_logic": buy_logic,
                    "invalidation_conditions": invalidation_cond,
                })
                executed_count += 1
                if not is_add_on:
                    held_pos_map[sym] = {"symbol": sym, "total_amount": target_amount, "current_price": price}
                    sector_held_counts[sec_name] = sector_held_counts.get(sec_name, 0) + 1
                logger.info(
                    "长线建仓成功: [%s %s | 板块:%s] %d 股 (成交额: %.2f 元, 评分: %.1f)",
                    sym, matched_c["name"], sec_name, target_amount, bought_value, score,
                )

        if executed_count > 0:
            summary_msg = f"长线 AI 决策完成！成功在看多板块龙头中配置 {executed_count} 支标的，并已绑定长线投资逻辑卡。"
            return {
                "success": True,
                "msg": summary_msg,
                "bought_items": bought_items,
                "executed_count": executed_count,
            }

        return {
            "success": False,
            "msg": "未完成长线建仓撮合（可能受限于单票 25% 上限、单板块 2 支上限或资金不足）。",
            "bought_items": [],
            "executed_count": 0,
        }

    def _screen_sector_leaders(
        self,
        bullish_sectors: List[Dict[str, Any]],
        avoid_names: set,
        held_symbols: set,
        add_on_symbols: set,
        sector_held_counts: Dict[str, int],
        max_per_sector: int,
        allow_new_symbols: bool,
    ) -> List[Dict[str, Any]]:
        """在看多板块龙头池中执行硬过滤与长周期多因子排序，最终形成 Top 12 精锐池"""
        df = data_fetcher.fetch_all_stock_basics()
        if df.empty or "symbol" not in df.columns:
            return []

        df = df.copy()
        df["symbol"] = df["symbol"].astype(str).str.zfill(6)
        market_map = df.set_index("symbol").to_dict(orient="index")

        top_candidates: List[Dict[str, Any]] = []
        seen_symbols = set()

        for sec in bullish_sectors:
            sec_name = sec["sector_name"]
            if sec_name in avoid_names:
                continue

            sec_meta = sector_research_service.get_sector_meta(sec_name)
            if not sec_meta:
                continue

            min_cap_yi = float(sec_meta.get("min_market_cap_yi", 100.0))
            leaders = sec_meta.get("leaders", [])
            sec_conf = float(sec.get("confidence", 80.0))
            sec_pool: List[Dict[str, Any]] = []

            for ld in leaders:
                sym = str(ld["symbol"]).zfill(6)
                if sym in seen_symbols:
                    continue

                is_held = sym in held_symbols
                if is_held and sym not in add_on_symbols:
                    continue
                if not is_held:
                    if not allow_new_symbols:
                        continue
                    if sector_held_counts.get(sec_name, 0) >= max_per_sector:
                        continue

                mkt_row = market_map.get(sym)
                if not mkt_row:
                    continue

                name = str(mkt_row.get("name") or ld.get("name") or sym)
                if "ST" in name or "退" in name:
                    continue

                price = float(mkt_row.get("close_price") or 0.0)
                if price <= 0.0:
                    continue

                mkt_cap = float(mkt_row.get("total_market_val") or 0.0)
                if mkt_cap < min_cap_yi:
                    continue

                pe = float(mkt_row.get("pe_ratio") or 0.0)
                pb = float(mkt_row.get("pb_ratio") or 0.0)
                if pe <= 0.0 or pe > 120.0:
                    continue

                # 长周期 K 线检验（拒绝次新股与近 20 日涨幅 > 35% 过热标的）
                try:
                    kline_df = data_fetcher.fetch_stock_daily_kline(sym, count=250)
                    if kline_df is None or kline_df.empty or len(kline_df) < 60:
                        continue
                    k_ind = indicator_engine.calculate_all_indicators(kline_df)
                    snap = indicator_engine.extract_latest_snapshot(k_ind)
                except Exception as e:
                    logger.debug("筛选龙头 [%s] 获取长周期 K 线失败: %s", sym, str(e))
                    continue

                pct_20d = float(snap.get("pct_20d", 0.0))
                if pct_20d > 35.0:
                    logger.info("过滤短线过热标的 [%s %s]: 近20日涨幅 %.2f%% > 35%%", sym, name, pct_20d)
                    continue

                pct_60d = float(snap.get("pct_60d", 0.0))
                pct_120d = float(snap.get("pct_120d", 0.0))
                ma60 = float(snap.get("ma60", 0.0))
                ma120 = float(snap.get("ma120", 0.0))
                ma250 = float(snap.get("ma250", 0.0))
                drawdown_1y = float(snap.get("drawdown_from_1y_high", 0.0))

                # 真实财务指标（若抓取失败明确标记 data_available=False，绝不造假）
                fin = data_fetcher.fetch_financial_summary(sym)

                # 计算长线量化综合得分 (满分 100)
                # 1) 板块置信度 + 龙头地位 (35分)
                tier_bonus = 15.0 if int(ld.get("tier", 2)) == 1 else 8.0
                sec_score = (sec_conf / 100.0) * 20.0 + tier_bonus

                # 2) 真实基本面质地 (35分)
                fund_score = 12.0
                if pe <= 35.0:
                    fund_score += 8.0
                elif pe <= 60.0:
                    fund_score += 4.0

                if fin.get("data_available"):
                    roe_v = fin.get("roe")
                    prof_v = fin.get("profit_growth")
                    if roe_v is not None and roe_v >= 12.0:
                        fund_score += 8.0
                    elif roe_v is not None and roe_v >= 6.0:
                        fund_score += 4.0
                    if prof_v is not None and prof_v > 0.0:
                        fund_score += 7.0

                # 3) 长周期技术健康度 (30分)
                tech_score = 6.0
                if ma60 > 0 and price >= ma60 * 0.98:
                    tech_score += 10.0
                if ma120 > 0 and price >= ma120 * 0.98:
                    tech_score += 7.0
                if -5.0 <= pct_20d <= 18.0:
                    tech_score += 7.0

                quant_score = round(min(100.0, sec_score + fund_score + tech_score), 1)

                sec_pool.append({
                    "symbol": sym,
                    "name": name,
                    "sector_name": sec_name,
                    "sector_thesis_id": sec.get("id"),
                    "sector_confidence": sec_conf,
                    "sector_logic": sec.get("thesis_logic", ""),
                    "sector_invalidation": sec.get("invalidation_conditions", ""),
                    "price": price,
                    "change_pct": float(mkt_row.get("change_pct") or 0.0),
                    "total_market_val": mkt_cap,
                    "pe_ratio": pe,
                    "pb_ratio": pb,
                    "ma60": round(ma60, 2),
                    "ma120": round(ma120, 2),
                    "ma250": round(ma250, 2),
                    "pct_20d": pct_20d,
                    "pct_60d": pct_60d,
                    "pct_120d": pct_120d,
                    "drawdown_from_1y_high": drawdown_1y,
                    "financial": fin,
                    "is_add_on": bool(is_held and sym in add_on_symbols),
                    "quant_score": quant_score,
                })

            sec_pool.sort(key=lambda x: x["quant_score"], reverse=True)
            for c in sec_pool[:4]:
                seen_symbols.add(c["symbol"])
                top_candidates.append(c)

        top_candidates.sort(key=lambda x: x["quant_score"], reverse=True)
        return top_candidates[:12]

    def _evaluate_long_term_candidates(
        self,
        bullish_sectors: List[Dict[str, Any]],
        candidates: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """调用大模型结合世界局势、看多板块主线与长线军规做终审建仓裁决"""
        report = macro_intel_service.get_latest_report() or {}
        drivers = report.get("key_drivers") or []
        drivers_str = "；".join(str(d) for d in drivers) if isinstance(drivers, list) else str(drivers)

        sec_lines = []
        for s in bullish_sectors:
            sec_lines.append(
                f"- [{s['sector_name']}] 置信度:{s.get('confidence', 80):.0f} | 周期:{s.get('horizon', '3-12个月')} "
                f"| 逻辑:{s.get('thesis_logic', '')} | 证伪条件:{s.get('invalidation_conditions', '')}"
            )

        skills_block = skill_engine.get_active_skills_prompt_block(limit=5)
        if not skills_block:
            skills_block = "【系统长线军规】：严守板块主线与估值安全边际，拒绝高位接盘，逻辑不破不轻言离场。"

        cand_lines = []
        for idx, c in enumerate(candidates, 1):
            fin = c.get("financial") or {}
            if fin.get("data_available"):
                fin_str = (
                    f"ROE:{fin.get('roe')}%, 营收增速:{fin.get('revenue_growth')}%, "
                    f"净利增速:{fin.get('profit_growth')}%, 负债率:{fin.get('debt_ratio')}%"
                )
            else:
                fin_str = "财务明细暂缺（请侧重市值龙头地位与长周期趋势评估）"

            tag = "[拟补仓]" if c.get("is_add_on") else "[拟建新仓]"
            cand_lines.append(
                f"{idx}. {tag} [{c['name']}({c['symbol']})] 所属板块:{c['sector_name']} | 现价:{c['price']:.2f}元 | "
                f"总市值:{c['total_market_val']:.1f}亿 | PE:{c['pe_ratio']:.1f} PB:{c['pb_ratio']:.2f} | "
                f"MA60:{c['ma60']:.2f} MA120:{c['ma120']:.2f} MA250:{c['ma250']:.2f} | "
                f"近20日:{c['pct_20d']:+.1f}% 近60日:{c['pct_60d']:+.1f}% 年高回撤:{c['drawdown_from_1y_high']:.1f}% | "
                f"财务:[{fin_str}] | 初筛分:{c['quant_score']:.1f}"
            )

        user_prompt = LONG_TERM_TRADE_USER_TEMPLATE.format(
            macro_regime=report.get("macro_regime", "宏观主线观察"),
            key_drivers=drivers_str or "以活跃看多板块主线为准",
            bullish_sectors_block="\n".join(sec_lines),
            skills_block=skills_block,
            candidates_block="\n".join(cand_lines),
        )

        try:
            resp_text = llm_client.chat_complete(
                system_prompt=LONG_TERM_TRADE_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                temperature=0.2,
            )
            parsed = output_parser.extract_json_block(resp_text)
            if parsed and isinstance(parsed, dict) and isinstance(parsed.get("selected"), list):
                res = []
                cand_map = {c["symbol"]: c for c in candidates}
                for s in parsed["selected"]:
                    sym = str(s.get("symbol", "")).zfill(6)
                    if sym in cand_map:
                        res.append({
                            "symbol": sym,
                            "name": cand_map[sym]["name"],
                            "sector_name": str(s.get("sector_name") or cand_map[sym]["sector_name"]),
                            "score": float(s.get("score", cand_map[sym]["quant_score"])),
                            "buy_logic": str(s.get("buy_logic") or cand_map[sym]["sector_logic"]),
                            "invalidation_conditions": str(
                                s.get("invalidation_conditions") or cand_map[sym]["sector_invalidation"]
                            ),
                        })
                return res
        except Exception as e:
            logger.warning("大模型长线终审裁决执行异常，本轮保持空仓观望: %s", str(e))

        return []

    def review_position_theses(self, account_type: str = "AI") -> Dict[str, Any]:
        """对照最新世界局势与活跃板块，审计当前所有持仓逻辑卡状态"""
        positions = trading_service.get_positions(account_type)
        if not positions:
            return {"success": True, "reviewed_count": 0, "reviews": []}

        thesis_map = self._sync_theses_and_peaks(account_type, positions)
        if not self._is_llm_available_or_mocked():
            logger.warning("大模型不可用，本次跳过逻辑卡文本审计，保留现有逻辑状态。")
            return {"success": False, "reviewed_count": 0, "reviews": []}

        report = macro_intel_service.get_latest_report() or {}
        bullish = sector_research_service.get_active_sectors("BULLISH")
        avoid = sector_research_service.get_active_sectors("AVOID")

        drivers = report.get("key_drivers") or []
        drivers_str = "；".join(str(d) for d in drivers) if isinstance(drivers, list) else str(drivers)

        pos_lines = []
        for idx, pos in enumerate(positions, 1):
            sym = str(pos["symbol"]).zfill(6)
            th = thesis_map.get(sym, {})
            pos_lines.append(
                f"{idx}. [{pos.get('name', sym)}({sym})] 所属板块:{th.get('sector_name') or '未归类'} | "
                f"当前状态:{th.get('last_review_status', 'LEGACY')} | 浮盈:{pos.get('floating_pnl_pct', 0.0):+.2f}% | "
                f"建仓逻辑:{th.get('buy_logic', '')} | 证伪条件:{th.get('invalidation_conditions', '')}"
            )

        user_prompt = THESIS_REVIEW_USER_TEMPLATE.format(
            macro_regime=report.get("macro_regime", "均衡观察"),
            key_drivers=drivers_str or "暂无最新国际驱动",
            summary_markdown=report.get("summary_markdown", "暂无宏观简报"),
            bullish_sectors_block="\n".join(
                [f"- {s['sector_name']} (置信:{s.get('confidence', 80):.0f}): {s.get('thesis_logic', '')}" for s in bullish]
            ) or "暂无",
            avoid_sectors_block="\n".join(
                [f"- {s['sector_name']}: {s.get('thesis_logic', '')}" for s in avoid]
            ) or "暂无",
            positions_block="\n".join(pos_lines),
        )

        reviews_out: List[Dict[str, Any]] = []
        try:
            resp_text = llm_client.chat_complete(
                system_prompt=THESIS_REVIEW_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                temperature=0.15,
            )
            parsed = output_parser.extract_json_block(resp_text)
            if not parsed or not isinstance(parsed, dict) or not isinstance(parsed.get("reviews"), list):
                return {"success": False, "reviewed_count": 0, "reviews": []}

            standard_names = set(sector_research_service.get_standard_sector_names())
            session = db_manager.get_session()
            try:
                for rev in parsed["reviews"]:
                    sym = str(rev.get("symbol", "")).zfill(6)
                    new_status = str(rev.get("status", "VALID")).upper().strip()
                    if new_status not in ("VALID", "WEAKENING", "INVALIDATED"):
                        new_status = "VALID"
                    note = str(rev.get("note") or "").strip()
                    sec_name = str(rev.get("sector_name") or "").strip()
                    inv_cond = str(rev.get("invalidation_conditions") or "").strip()

                    row = (
                        session.query(PositionThesis)
                        .filter_by(account_type=account_type.upper(), symbol=sym, status="OPEN")
                        .first()
                    )
                    if row:
                        row.last_review_status = new_status
                        row.last_review_note = note
                        row.last_reviewed_at = datetime.now()
                        if sec_name and sec_name in standard_names:
                            row.sector_name = sec_name
                        if inv_cond:
                            row.invalidation_conditions = inv_cond
                        reviews_out.append(row.to_dict())
                session.commit()
                logger.info("长线持仓逻辑卡审计完成: 共更新 %d 支标的", len(reviews_out))
                return {"success": True, "reviewed_count": len(reviews_out), "reviews": reviews_out}
            except Exception as e:
                session.rollback()
                logger.error("更新持仓逻辑审计结果异常: %s", str(e))
            finally:
                session.close()
        except Exception as e:
            logger.warning("调用大模型审计持仓逻辑异常: %s", str(e))

        return {"success": False, "reviewed_count": 0, "reviews": []}

    def execute_auto_selling(
        self,
        account_type: str = "AI",
        stop_loss_pct: Optional[float] = None,
        take_profit_pct: Optional[float] = None,
        enable_tech_breakdown: bool = True,
        enable_llm_eval: bool = True,
        light_mode: bool = False,
    ) -> Dict[str, Any]:
        """执行逻辑主导型长线持仓巡检与退出裁决

        参数说明:
        - stop_loss_pct: 宽幅硬止损线，默认读取配置 (-15.0%)
        - take_profit_pct: 默认 None（不设固定短线止盈，改用 +35% 后回撤 15% 移动保护）；仅当调用方显式传入数值时才执行固定止盈
        - light_mode: 盘后轻量风控模式，不调用大模型，仅刷新 peak_price 与极端止损/移动保护
        """
        eff_stop_loss = float(stop_loss_pct if stop_loss_pct is not None else getattr(config, "long_term_stop_loss_pct", -15.0))
        trailing_act_pct = float(getattr(config, "long_term_trailing_activation_pct", 35.0))
        trailing_dd_pct = float(getattr(config, "long_term_trailing_drawdown_pct", 15.0))

        logger.info(">>> 启动 [%s] 账户长线持仓巡检 (硬止损=%.1f%%, 轻量模式=%s) <<<", account_type, eff_stop_loss, light_mode)

        trading_service.refresh_positions_quotes(account_type)
        positions = trading_service.get_positions(account_type)

        if not positions:
            msg = f"[{account_type}] 账户当前无任何持仓标的，无需执行自动巡检平仓。"
            logger.info(msg)
            return {
                "success": True,
                "msg": msg,
                "sold_items": [],
                "held_items": [],
                "locked_items": [],
                "sold_count": 0,
            }

        # 同步逻辑卡并刷新最高价 peak_price
        thesis_map = self._sync_theses_and_peaks(account_type, positions)

        # 非轻量模式下先执行大模型逻辑卡审计
        if enable_llm_eval and not light_mode:
            self.review_position_theses(account_type)
            thesis_map = self._sync_theses_and_peaks(account_type, positions)

        avoid_names = {s["sector_name"] for s in sector_research_service.get_active_sectors("AVOID")}

        sold_items = []
        held_items = []
        locked_items = []
        sell_plan: List[Tuple[Dict[str, Any], str, str]] = []

        for p in positions:
            sym = str(p["symbol"]).zfill(6)
            name = p["name"]
            tot_amt = p["total_amount"]
            avail_amt = p["available_amount"]
            pnl_pct = float(p.get("floating_pnl_pct", 0.0))
            pnl_val = float(p.get("floating_pnl", 0.0))
            cur_price = float(p.get("current_price", 0.0))
            cost_price = float(p.get("cost_price", 0.0))

            th = thesis_map.get(sym, {})
            review_status = str(th.get("last_review_status") or "VALID").upper()
            sec_name = str(th.get("sector_name") or "")
            entry_price = float(th.get("entry_price") or cost_price or cur_price or 0.0)
            peak_price = max(float(th.get("peak_price") or 0.0), cur_price, entry_price)

            # (1) T+1 纪律锁止保护
            if avail_amt <= 0:
                logger.info("标的 [%s %s] 今日买入处于 T+1 锁定期 (可卖: 0/%d 股)", sym, name, tot_amt)
                locked_items.append({
                    "symbol": sym,
                    "name": name,
                    "total_amount": tot_amt,
                    "available_amount": avail_amt,
                    "floating_pnl_pct": pnl_pct,
                    "status": "T+1 锁定中 (次日开盘自动解冻)",
                })
                continue

            # (2) 规则 1：宏观 / 板块逻辑证伪（最高优先级）
            if review_status == "INVALIDATED" or (sec_name and sec_name in avoid_names):
                trig_type = "遗留短线仓平滑清退" if "历史遗留" in str(th.get("buy_logic", "")) else "逻辑证伪离场"
                note = th.get("last_review_note") or f"所属板块 [{sec_name}] 已转入规避或逻辑证伪"
                reason = f"触发长线逻辑退出纪律：{note}"
                sell_plan.append((p, trig_type, reason))
                continue

            # (3) 规则 3：宽幅硬止损底线 (-15%)
            if pnl_pct <= eff_stop_loss:
                reason = (
                    f"触发硬止损风控底线：当前浮亏 {pnl_pct:+.2f}% 已跌破设定的宽幅红线 ({eff_stop_loss:.1f}%)，"
                    f"执行防黑天鹅果断止损离场。"
                )
                sell_plan.append((p, "硬止损风控", reason))
                continue

            # (4) 显式固定止盈兼容开关（默认不启用）
            if take_profit_pct is not None and pnl_pct >= float(take_profit_pct):
                reason = f"触发显式目标止盈：当前浮盈 {pnl_pct:+.2f}% 达到设定阈值 (+{float(take_profit_pct):.1f}%)，按指定参数止盈。"
                sell_plan.append((p, "动态止盈获利", reason))
                continue

            # 拉取长周期 K 线（用于 MA60 / MA120 校验）
            ma60 = 0.0
            ma120 = 0.0
            if enable_tech_breakdown or (entry_price > 0 and ((peak_price - entry_price) / entry_price * 100.0) >= trailing_act_pct):
                try:
                    kline_df = data_fetcher.fetch_stock_daily_kline(sym, count=150)
                    if kline_df is not None and not kline_df.empty and len(kline_df) >= 20:
                        kline_ind = indicator_engine.calculate_all_indicators(kline_df)
                        snap = indicator_engine.extract_latest_snapshot(kline_ind)
                        ma60 = float(snap.get("ma60", 0.0))
                        ma120 = float(snap.get("ma120", 0.0))
                except Exception as e:
                    logger.debug("计算标的 [%s] 长周期均线异常: %s", sym, str(e))

            # (5) 规则 4：大幅盈利 (+35%) 后的高点移动回撤止盈保护
            if entry_price > 0 and peak_price > 0:
                max_gain_pct = (peak_price - entry_price) / entry_price * 100.0
                drawdown_from_peak_pct = (peak_price - cur_price) / peak_price * 100.0
                if max_gain_pct >= trailing_act_pct and drawdown_from_peak_pct >= trailing_dd_pct:
                    if ma60 <= 0 or cur_price < ma60:
                        reason = (
                            f"触发长线移动止盈保护：持仓期间最高浮盈达 +{max_gain_pct:.1f}%，当前自高点 ({peak_price:.2f}元) "
                            f"回撤 {drawdown_from_peak_pct:.1f}% 且跌破 MA60 ({ma60:.2f}元)，锁定长线利润。"
                        )
                        sell_plan.append((p, "长线移动止盈保护", reason))
                        continue

            # (6) 规则 2：长周期破位 (MA60 + MA120) 且逻辑转弱 (WEAKENING) 共振
            if enable_tech_breakdown and not light_mode and review_status == "WEAKENING":
                if ma60 > 0 and ma120 > 0 and cur_price < (ma60 * 0.97) and cur_price < (ma120 * 0.98):
                    reason = (
                        f"触发长周期破位与逻辑转弱共振：现价 ({cur_price:.2f}元) 同时有效跌破 MA60 ({ma60:.2f}元) "
                        f"与 MA120 ({ma120:.2f}元)，且逻辑审计状态已转为 WEAKENING，执行趋势离场。"
                    )
                    sell_plan.append((p, "长周期破位与逻辑转弱", reason))
                    continue

            held_items.append({
                "symbol": sym,
                "name": name,
                "sector_name": sec_name,
                "review_status": review_status,
                "total_amount": tot_amt,
                "available_amount": avail_amt,
                "floating_pnl": pnl_val,
                "floating_pnl_pct": pnl_pct,
                "status": "核心逻辑与长周期趋势健康，继续持有",
            })

        # 执行平仓撮合、逻辑卡归档与长线军规反思
        sold_count = 0
        for p, trigger_type, reason in sell_plan:
            sym = str(p["symbol"]).zfill(6)
            name = p["name"]
            sell_amt = p["available_amount"]
            cur_p = p["current_price"]

            ok, msg_sell, trade_summary = trading_service.sell_stock(
                account_type=account_type,
                symbol=sym,
                amount=sell_amt,
                custom_price=cur_p,
                reason=reason,
            )
            if ok:
                sold_count += 1
                self._close_position_thesis(account_type, sym, close_note=reason)
                realized_pnl = trade_summary.get("realized_pnl", 0.0) if trade_summary else 0.0
                realized_pct = trade_summary.get("realized_pct", 0.0) if trade_summary else 0.0
                sold_items.append({
                    "symbol": sym,
                    "name": name,
                    "amount": sell_amt,
                    "sell_price": cur_p,
                    "trigger_type": trigger_type,
                    "realized_pnl": realized_pnl,
                    "realized_pct": realized_pct,
                    "reason": reason,
                })
                logger.info("长线平仓成功: [%s %s] %d 股 (类型:%s, 盈亏:%.2f 元)", sym, name, sell_amt, trigger_type, realized_pnl)
                try:
                    if trade_summary:
                        skill_engine.reflect_on_trade(trade_summary)
                except Exception as e:
                    logger.error("平仓复盘军规沉淀异常: %s", str(e))
            else:
                logger.warning("标的 [%s %s] 平仓撮合失败: %s", sym, name, msg_sell)

        summary_msg = (
            f"长线持仓巡检完成：审计 {len(positions)} 支标的，"
            f"平仓 {sold_count} 支，继续持有 {len(held_items)} 支，T+1 锁定 {len(locked_items)} 支。"
        )
        return {
            "success": True,
            "msg": summary_msg,
            "sold_items": sold_items,
            "held_items": held_items,
            "locked_items": locked_items,
            "sold_count": sold_count,
        }


# 全局自动交易中枢单例
auto_trader = AutoTrader()
