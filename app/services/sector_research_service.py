# -*- coding: utf-8 -*-
"""板块主线推演与行业龙头映射引擎 (SectorResearchService)

负责：
1. 维护 28 个标准化 A 股长线行业/赛道与核心龙头映射词典 (sector_catalog.json)；
2. 将行业分类幂等回填至 stock_basic.industry，消除全库“常规板块”盲区；
3. 计算各标准赛道近 20 日 / 60 日相对强弱快照；
4. 结合《世界局势大趋势简报》推演看多 (BULLISH) 与规避 (AVOID) 板块，并执行白名单硬校验。
"""

import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
import pandas as pd
from sqlalchemy import desc

from app.core.config import logger
from app.core.database import db_manager, StockBasic, SectorThesis
from app.data.fetcher import data_fetcher
from app.ai.llm_client import llm_client
from app.ai.parser import output_parser
from app.ai.prompts import SECTOR_EVAL_SYSTEM_PROMPT, SECTOR_EVAL_USER_TEMPLATE
from app.services.macro_intel_service import macro_intel_service


class SectorResearchService:
    """板块主线推演与行业龙头映射中枢"""

    def __init__(self):
        self._catalog_cache: Optional[List[Dict[str, Any]]] = None
        self._momentum_cache_date: str = ""
        self._momentum_cache: Dict[str, Dict[str, Any]] = {}

    def _get_catalog_path(self) -> Path:
        """定位 sector_catalog.json 路径（兼容 PyInstaller 打包与源码开发环境）"""
        if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
            bundle_p = Path(sys._MEIPASS) / "app" / "data" / "sector_catalog.json"
            if bundle_p.exists():
                return bundle_p
        cur = Path(__file__).resolve()
        local_p = cur.parent.parent / "data" / "sector_catalog.json"
        if local_p.exists():
            return local_p
        return cur.parent.parent.parent / "app" / "data" / "sector_catalog.json"

    def get_catalog(self, force_reload: bool = False) -> List[Dict[str, Any]]:
        """加载标准化 A 股 28 赛道与龙头词典"""
        if self._catalog_cache is not None and not force_reload:
            return self._catalog_cache

        p = self._get_catalog_path()
        if not p.exists():
            logger.error("未找到标准赛道词典文件: %s", p)
            self._catalog_cache = []
            return []

        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                self._catalog_cache = data
                return data
        except Exception as e:
            logger.error("解析 sector_catalog.json 异常: %s", str(e))
        self._catalog_cache = []
        return []

    def get_standard_sector_names(self) -> List[str]:
        """返回全部标准赛道名称白名单"""
        return [str(item["sector_name"]) for item in self.get_catalog() if item.get("sector_name")]

    def get_sector_meta(self, sector_name: str) -> Optional[Dict[str, Any]]:
        """查询单个标准赛道元数据"""
        for item in self.get_catalog():
            if item.get("sector_name") == sector_name:
                return item
        return None

    def get_sector_leaders(self, sector_name: str) -> List[Dict[str, Any]]:
        """获取指定标准赛道下的核心龙头清单"""
        meta = self.get_sector_meta(sector_name)
        return list(meta.get("leaders", [])) if meta else []

    def get_symbol_sector(self, symbol: str) -> str:
        """反查某支股票代码所属的标准赛道（若同属多赛道，返回优先级 tier 最高者）"""
        sym = str(symbol).zfill(6)
        best_sector = ""
        best_tier = 99
        for item in self.get_catalog():
            sec_name = item.get("sector_name", "")
            for ld in item.get("leaders", []):
                if str(ld.get("symbol", "")).zfill(6) == sym:
                    tier = int(ld.get("tier", 2))
                    if tier < best_tier:
                        best_tier = tier
                        best_sector = sec_name
        return best_sector

    def sync_industry_mapping(self) -> int:
        """将标准赛道核心龙头映射幂等回填至 stock_basic.industry"""
        catalog = self.get_catalog()
        if not catalog:
            return 0

        # 构造 symbol -> sector_name（以 tier=1 优先）
        sym_to_sec: Dict[str, Tuple[int, str]] = {}
        for item in catalog:
            sec_name = str(item.get("sector_name", "")).strip()
            for ld in item.get("leaders", []):
                sym = str(ld.get("symbol", "")).zfill(6)
                tier = int(ld.get("tier", 2))
                if sym not in sym_to_sec or tier < sym_to_sec[sym][0]:
                    sym_to_sec[sym] = (tier, sec_name)

        updated_count = 0
        session = db_manager.get_session()
        try:
            target_syms = list(sym_to_sec.keys())
            rows = session.query(StockBasic).filter(StockBasic.symbol.in_(target_syms)).all()
            for row in rows:
                target_ind = sym_to_sec[row.symbol][1]
                if row.industry != target_ind:
                    row.industry = target_ind
                    updated_count += 1
            session.commit()
            logger.info("行业分类幂等回填完成: 匹配龙头 %d 支, 本次更新 %d 条记录", len(rows), updated_count)
            return updated_count
        except Exception as e:
            session.rollback()
            logger.error("回填 stock_basic.industry 异常: %s", str(e))
            return 0
        finally:
            session.close()

    def compute_sector_momentum_snapshot(
        self,
        max_leaders_per_sector: int = 5,
        force_refresh: bool = False,
    ) -> Dict[str, Dict[str, Any]]:
        """计算各标准赛道权重龙头近 20 日 / 60 日相对强弱与 MA60 站上占比"""
        today_str = datetime.now().strftime("%Y-%m-%d")
        if not force_refresh and self._momentum_cache_date == today_str and self._momentum_cache:
            return self._momentum_cache

        catalog = self.get_catalog()
        snapshot: Dict[str, Dict[str, Any]] = {}

        for sec in catalog:
            sec_name = sec["sector_name"]
            leaders = sec.get("leaders", [])[:max_leaders_per_sector]
            pct20_list: List[float] = []
            pct60_list: List[float] = []
            above_ma60_cnt = 0
            valid_cnt = 0

            for ld in leaders:
                sym = str(ld["symbol"]).zfill(6)
                try:
                    k_df = data_fetcher.fetch_stock_daily_kline(sym, count=120)
                    if k_df is None or k_df.empty or len(k_df) < 25:
                        continue
                    closes = pd.to_numeric(k_df["close"], errors="coerce").dropna().tolist()
                    if len(closes) < 25 or closes[-1] <= 0:
                        continue

                    curr = closes[-1]
                    c20 = closes[-21] if len(closes) > 20 else closes[0]
                    c60 = closes[-61] if len(closes) > 60 else closes[0]
                    pct20_list.append((curr - c20) / c20 * 100.0 if c20 > 0 else 0.0)
                    pct60_list.append((curr - c60) / c60 * 100.0 if c60 > 0 else 0.0)

                    ma60_window = closes[-60:] if len(closes) >= 60 else closes
                    ma60 = sum(ma60_window) / len(ma60_window)
                    if curr >= ma60:
                        above_ma60_cnt += 1
                    valid_cnt += 1
                except Exception as e:
                    logger.debug("计算赛道 [%s] 龙头 [%s] 动量失败: %s", sec_name, sym, str(e))

            avg20 = round(sum(pct20_list) / len(pct20_list), 2) if pct20_list else 0.0
            avg60 = round(sum(pct60_list) / len(pct60_list), 2) if pct60_list else 0.0
            above_ratio = round(above_ma60_cnt / valid_cnt * 100.0, 1) if valid_cnt > 0 else 0.0

            snapshot[sec_name] = {
                "sector_name": sec_name,
                "group": sec.get("group", ""),
                "avg_pct_20d": avg20,
                "avg_pct_60d": avg60,
                "above_ma60_ratio": above_ratio,
                "sample_count": valid_cnt,
            }

        self._momentum_cache_date = today_str
        self._momentum_cache = snapshot
        return snapshot

    def evaluate_sectors(
        self,
        report: Optional[Dict[str, Any]] = None,
        with_momentum: bool = True,
    ) -> Dict[str, Any]:
        """依据最新世界局势研报推演长期看多与规避板块，并执行白名单校验入库"""
        if report is None:
            report = macro_intel_service.get_latest_report()

        if not report:
            logger.warning("暂无有效《世界局势大趋势简报》，跳过板块主线推演并保留现状。")
            return {
                "success": False,
                "msg": "暂无可用宏观研报，保持原有板块配置",
                "bullish": self.get_active_sectors("BULLISH"),
                "avoid": self.get_active_sectors("AVOID"),
            }

        catalog = self.get_catalog()
        standard_names = set(self.get_standard_sector_names())
        momentum_map = self.compute_sector_momentum_snapshot() if with_momentum else {}

        sec_lines = []
        for idx, item in enumerate(catalog, 1):
            s_name = item["sector_name"]
            m = momentum_map.get(s_name, {})
            if m:
                trend_txt = (
                    f"近20日均值:{m.get('avg_pct_20d', 0.0):+.2f}%, "
                    f"近60日均值:{m.get('avg_pct_60d', 0.0):+.2f}%, "
                    f"站上MA60比例:{m.get('above_ma60_ratio', 0.0):.1f}%"
                )
            else:
                trend_txt = "趋势快照待采样"
            sec_lines.append(
                f"{idx}. {s_name} [{item.get('group', '')}] ({item.get('description', '')}) | {trend_txt}"
            )

        drivers = report.get("key_drivers") or []
        if isinstance(drivers, list):
            drivers_str = "；".join(str(d) for d in drivers)
        else:
            drivers_str = str(drivers)

        user_prompt = SECTOR_EVAL_USER_TEMPLATE.format(
            macro_regime=report.get("macro_regime", "均衡观察"),
            key_drivers=drivers_str,
            summary_markdown=report.get("summary_markdown", ""),
            sectors_block="\n".join(sec_lines),
        )

        # 未配置 API Key 且 chat_complete 未被打桩时，保留上期有效板块配置
        try:
            if getattr(llm_client, "_get_client", None) and llm_client._get_client() is None:
                is_mocked = not hasattr(llm_client.chat_complete, "__func__") or (
                    llm_client.chat_complete.__func__ is not type(llm_client).chat_complete
                )
                if not is_mocked:
                    logger.warning("大模型未配置 API Key，保留既有活跃板块主线配置。")
                    return {
                        "success": False,
                        "msg": "大模型未配置 API Key，保留上一期板块配置",
                        "bullish": self.get_active_sectors("BULLISH"),
                        "avoid": self.get_active_sectors("AVOID"),
                    }

            resp_text = llm_client.chat_complete(
                system_prompt=SECTOR_EVAL_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                temperature=0.2,
            )
            parsed = output_parser.extract_json_block(resp_text)
            if not parsed or not isinstance(parsed, dict):
                raise ValueError("LLM 未返回有效的 JSON 板块配置结构")

            raw_bullish = parsed.get("bullish_sectors") or []
            raw_avoid = parsed.get("avoid_sectors") or []

            valid_records: List[SectorThesis] = []
            seen_names = set()
            report_id = int(report.get("id") or 0)

            for stance_label, raw_list, max_cnt in [
                ("BULLISH", raw_bullish, 5),
                ("AVOID", raw_avoid, 4),
            ]:
                cnt = 0
                for item in raw_list:
                    if not isinstance(item, dict):
                        continue
                    s_name = str(item.get("sector_name") or "").strip()
                    if s_name not in standard_names:
                        logger.warning("已过滤大模型编造的非标准板块名称: [%s]", s_name)
                        continue
                    if s_name in seen_names:
                        continue
                    seen_names.add(s_name)
                    valid_records.append(
                        SectorThesis(
                            report_id=report_id,
                            sector_name=s_name,
                            stance=stance_label,
                            confidence=float(item.get("confidence", 80.0)),
                            horizon=str(item.get("horizon") or "3-12个月")[:32],
                            thesis_logic=str(item.get("thesis_logic") or "").strip(),
                            invalidation_conditions=str(item.get("invalidation_conditions") or "").strip(),
                            is_active=True,
                        )
                    )
                    cnt += 1
                    if cnt >= max_cnt:
                        break

            if not any(r.stance == "BULLISH" for r in valid_records):
                raise ValueError("解析后无任何通过标准白名单校验的看多板块")

            session = db_manager.get_session()
            try:
                session.query(SectorThesis).filter(SectorThesis.is_active == True).update(
                    {"is_active": False}
                )
                session.add_all(valid_records)
                session.commit()
                logger.info(
                    "板块主线推演落库成功: 看多 %d 个, 规避 %d 个",
                    sum(1 for r in valid_records if r.stance == "BULLISH"),
                    sum(1 for r in valid_records if r.stance == "AVOID"),
                )
                return {
                    "success": True,
                    "msg": "板块主线推演已更新",
                    "bullish": self.get_active_sectors("BULLISH"),
                    "avoid": self.get_active_sectors("AVOID"),
                }
            except Exception as e:
                session.rollback()
                logger.error("板块主线写库事务异常: %s", str(e))
                raise
            finally:
                session.close()
        except Exception as e:
            logger.warning("板块主线推演失败，保留既有有效板块配置: %s", str(e))
            return {
                "success": False,
                "msg": f"推演失败已回退保留旧配置: {str(e)}",
                "bullish": self.get_active_sectors("BULLISH"),
                "avoid": self.get_active_sectors("AVOID"),
            }

    def get_active_sectors(self, stance: Optional[str] = None) -> List[Dict[str, Any]]:
        """获取当前生效的板块主线列表，并附带各赛道代表龙头"""
        session = db_manager.get_session()
        try:
            q = session.query(SectorThesis).filter(SectorThesis.is_active == True)
            if stance:
                q = q.filter(SectorThesis.stance == stance.upper())
            rows = q.order_by(desc(SectorThesis.confidence), desc(SectorThesis.id)).all()
            result: List[Dict[str, Any]] = []
            for r in rows:
                d = r.to_dict()
                leaders = self.get_sector_leaders(r.sector_name)
                d["leaders_preview"] = leaders[:6]
                meta = self.get_sector_meta(r.sector_name)
                d["group"] = meta.get("group", "") if meta else ""
                result.append(d)
            return result
        finally:
            session.close()


# 全局板块主线推演服务单例
sector_research_service = SectorResearchService()
