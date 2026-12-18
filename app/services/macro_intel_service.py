# -*- coding: utf-8 -*-
"""全球局势情报采集与宏观大趋势研判引擎 (MacroIntelService)

负责世界局势与宏观财经新闻的混合四通道采集、降噪去重、五维归类、
14 天滚动记忆窗口管理以及《世界局势大趋势简报》合成与容灾兜底。
"""

import hashlib
import json
import re
import urllib.request
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from sqlalchemy import desc

from app.core.config import config, logger
from app.core.database import db_manager, MacroEvent, MacroTrendReport
from app.data.fetcher import data_fetcher
from app.ai.llm_client import llm_client
from app.ai.parser import output_parser
from app.ai.prompts import MACRO_TREND_SYSTEM_PROMPT, MACRO_TREND_USER_TEMPLATE


# 短线噪音黑名单关键词（仅关注宏观/产业/地缘，屏蔽单日盘口八卦）
_NOISE_KEYWORDS = (
    "龙虎榜", "涨停板复盘", "涨停复盘", "首板", "连板", "打板",
    "融资融券余额", "大宗交易", "限售股解禁", "分红派息", "股权质押",
    "新股申购", "中签号", "可转债中签", "个股异动", "盘中直线拉升",
)

# 五维分类关键词规则
_CATEGORY_RULES: List[Tuple[str, Tuple[str, ...], int]] = [
    (
        "地缘政治",
        (
            "战争", "冲突", "停火", "导弹", "无人机", "红海", "中东", "俄乌", "以色列", "伊朗",
            "关税", "制裁", "出口管制", "贸易战", "贸易协定", "北约", "外交", "大选", "国会",
            "台海", "南海", "半岛", "关税壁垒", "实体清单", "航道", "地缘",
        ),
        4,
    ),
    (
        "全球货币与利率",
        (
            "美联储", "降息", "加息", "鲍威尔", "议息", "fomc", "cpi", "pce", "非农",
            "美债", "收益率", "美元指数", "汇率", "离岸人民币", "欧央行", "日本央行", "通胀",
            "流动性", "缩表", "扩表", "利率决议",
        ),
        4,
    ),
    (
        "能源与大宗商品",
        (
            "原油", "opec", "欧佩克", "布伦特", "wti", "天然气", "黄金", "金价", "央行购金",
            "白银", "铜", "铝", "稀土", "锂", "碳酸锂", "煤炭", "大宗商品", "波罗的海", "运价",
            "航运", "减产", "增产", "铁矿石", "铀",
        ),
        4,
    ),
    (
        "科技与产业周期",
        (
            "人工智能", "ai", "算力", "英伟达", "nvidia", "芯片", "半导体", "光刻机", "hbm",
            "光模块", "大模型", "机器人", "人形机器人", "具身智能", "自动驾驶", "低空经济",
            "商业航天", "核聚变", "固态电池", "储能", "创新药", "6g", "量子计算",
        ),
        4,
    ),
    (
        "国内宏观与政策",
        (
            "国务院", "发改委", "财政部", "央行", "降准", "mlf", "lpr", "特别国债", "赤字",
            "以旧换新", "设备更新", "国产替代", "自主可控", "新质生产力", "政治局", "工作会议",
            "pmi", "gdp", "社融", "刺激政策", "房地产", "化债", "五年规划",
        ),
        4,
    ),
]

# 高级别重大触发词（命中有机会升至 5 级）
_CRITICAL_TRIGGERS = (
    "突发", "重磅", "全面关税", "加征关税", "宣布降息", "紧急加息", "宣布停火",
    "爆发冲突", "全面制裁", "出口禁令", "降准", "特别国债", "政治局会议",
)


class MacroIntelService:
    """全球局势情报采集与宏观研判中枢"""

    @staticmethod
    def normalize_and_hash_title(title: str) -> str:
        """规范化标题并生成 MD5 去重摘要"""
        raw = str(title or "").strip().lower()
        # 去除常见电报前缀与标点空白
        cleaned = re.sub(r"^(【[^】]{1,20}】|\[[^\]]{1,20}\])+", "", raw)
        cleaned = re.sub(r"[\s\W_]+", "", cleaned)
        if not cleaned:
            cleaned = raw
        return hashlib.md5(cleaned.encode("utf-8")).hexdigest()

    @staticmethod
    def is_short_term_noise(title: str, summary: str = "") -> bool:
        """判断新闻是否属于短线盘口噪音"""
        text = f"{title} {summary}".lower()
        return any(kw.lower() in text for kw in _NOISE_KEYWORDS)

    @staticmethod
    def classify_event(title: str, summary: str = "") -> Tuple[str, int]:
        """将事件归入五大宏观维度并评定重要度 (1~5)"""
        text = f"{title} {summary}".lower()
        best_category = "国内宏观与政策"
        best_hits = 0
        base_importance = 2

        for cat, keywords, cat_weight in _CATEGORY_RULES:
            hits = sum(1 for kw in keywords if kw.lower() in text)
            if hits > best_hits:
                best_hits = hits
                best_category = cat
                base_importance = cat_weight if hits >= 2 else 3

        if best_hits == 0:
            return "全球货币与利率", 2

        importance = base_importance
        if any(trig in text for trig in _CRITICAL_TRIGGERS):
            importance = max(importance, 5)
        elif best_hits >= 3:
            importance = max(importance, 4)

        return best_category, min(5, max(1, importance))

    def _fetch_web_search_news(self) -> List[Dict[str, Any]]:
        """可选联网搜索补充通道 (支持 Tavily / Serper，未配置时静默跳过)"""
        provider = str(getattr(config, "macro_search_provider", "none") or "none").strip().lower()
        api_key = str(getattr(config, "macro_search_api_key", "") or "").strip()
        if provider == "none" or not api_key:
            return []

        queries = [
            "地缘冲突 贸易关税 最新局势",
            "美联储 货币政策 美元美债 最新动态",
            "全球 AI 算力 半导体 供应链 出口管制",
            "国际原油 黄金 铜 供需 大宗商品",
        ]
        results: List[Dict[str, Any]] = []

        for q in queries:
            try:
                if provider == "tavily":
                    payload = json.dumps({
                        "api_key": api_key,
                        "query": q,
                        "search_depth": "basic",
                        "max_results": 4,
                    }).encode("utf-8")
                    req = urllib.request.Request(
                        "https://api.tavily.com/search",
                        data=payload,
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=8) as resp:
                        data = json.loads(resp.read().decode("utf-8", errors="ignore"))
                    for item in data.get("results", []):
                        results.append({
                            "title": str(item.get("title") or "").strip()[:240],
                            "summary": str(item.get("content") or "").strip()[:480],
                            "published_at": datetime.now(),
                            "source": "web_search",
                        })
                elif provider == "serper":
                    payload = json.dumps({"q": q, "gl": "cn", "hl": "zh-cn", "num": 4}).encode("utf-8")
                    req = urllib.request.Request(
                        "https://google.serper.dev/news",
                        data=payload,
                        headers={"Content-Type": "application/json", "X-API-KEY": api_key},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=8) as resp:
                        data = json.loads(resp.read().decode("utf-8", errors="ignore"))
                    for item in data.get("news", []):
                        results.append({
                            "title": str(item.get("title") or "").strip()[:240],
                            "summary": str(item.get("snippet") or "").strip()[:480],
                            "published_at": datetime.now(),
                            "source": "web_search",
                        })
            except Exception as e:
                logger.warning("可选联网搜索通道 (%s) 查询异常 [%s]: %s", provider, q, str(e))

        if results:
            logger.info("可选联网搜索补充通道采集成功: %d 条", len(results))
        return results

    def collect_global_news(self, include_web_search: bool = False) -> Dict[str, Any]:
        """执行多通道世界局势与宏观快讯采集并去重落库"""
        logger.info(">>> 开始执行全球局势情报采集 (include_web_search=%s) <<<", include_web_search)
        raw_items: List[Dict[str, Any]] = []
        source_stats: Dict[str, int] = {"cls": 0, "sina": 0, "akshare": 0, "web_search": 0}

        for src_name, fn in [
            ("cls", lambda: data_fetcher.fetch_cls_global_news(limit=40)),
            ("sina", lambda: data_fetcher.fetch_sina_global_news(limit=40)),
            ("akshare", lambda: data_fetcher.fetch_akshare_macro_news(limit=30)),
        ]:
            try:
                fetched = fn()
                source_stats[src_name] = len(fetched)
                raw_items.extend(fetched)
            except Exception as e:
                logger.warning("情报通道 [%s] 执行异常，已隔离跳过: %s", src_name, str(e))

        if include_web_search:
            try:
                web_items = self._fetch_web_search_news()
                source_stats["web_search"] = len(web_items)
                raw_items.extend(web_items)
            except Exception as e:
                logger.warning("联网搜索扩展通道执行异常，已跳过: %s", str(e))

        added_count = 0
        filtered_noise = 0
        critical_events: List[Dict[str, Any]] = []
        seen_hashes = set()

        session = db_manager.get_session()
        try:
            for item in raw_items:
                title = str(item.get("title") or "").strip()
                summary = str(item.get("summary") or title).strip()
                if not title:
                    continue

                if self.is_short_term_noise(title, summary):
                    filtered_noise += 1
                    continue

                ev_hash = self.normalize_and_hash_title(title)
                if ev_hash in seen_hashes:
                    continue
                seen_hashes.add(ev_hash)

                existed = session.query(MacroEvent).filter_by(event_hash=ev_hash).first()
                if existed:
                    continue

                category, importance = self.classify_event(title, summary)
                pub_dt = item.get("published_at")
                if not isinstance(pub_dt, datetime):
                    pub_dt = datetime.now()

                ev = MacroEvent(
                    event_hash=ev_hash,
                    title=title[:256],
                    summary=summary[:1000],
                    category=category,
                    source=str(item.get("source") or "cls"),
                    importance=importance,
                    published_at=pub_dt,
                )
                session.add(ev)
                added_count += 1
                if importance >= 5:
                    critical_events.append({"title": title, "category": category})

            session.commit()
            logger.info(
                "全球局势采集入库完成: 原始 %d 条, 过滤短线噪音 %d 条, 新增入库 %d 条 (重大级别 %d 条)",
                len(raw_items), filtered_noise, added_count, len(critical_events)
            )
            return {
                "success": True,
                "fetched_total": len(raw_items),
                "added_count": added_count,
                "filtered_noise": filtered_noise,
                "critical_events": critical_events,
                "has_critical": len(critical_events) > 0,
                "source_stats": source_stats,
            }
        except Exception as e:
            session.rollback()
            logger.error("全球局势事件入库事务异常: %s", str(e))
            return {
                "success": False,
                "error": str(e),
                "fetched_total": len(raw_items),
                "added_count": 0,
                "has_critical": False,
                "critical_events": [],
                "source_stats": source_stats,
            }
        finally:
            session.close()

    def add_manual_event(
        self,
        title: str,
        summary: str,
        category: str = "地缘政治",
        importance: int = 5,
    ) -> Dict[str, Any]:
        """人工录入重大世界局势事件（默认最高权重 importance=5）"""
        clean_title = str(title or "").strip()
        if not clean_title:
            raise ValueError("事件标题不能为空")
        clean_summary = str(summary or clean_title).strip()
        ev_hash = self.normalize_and_hash_title(clean_title)
        imp = min(5, max(1, int(importance or 5)))

        session = db_manager.get_session()
        try:
            existed = session.query(MacroEvent).filter_by(event_hash=ev_hash).first()
            if existed:
                existed.summary = clean_summary[:1000]
                existed.category = category or existed.category
                existed.source = "manual"
                existed.importance = imp
                existed.published_at = datetime.now()
                session.commit()
                logger.info("已更新人工重大局势事件: [%s] (重要度: %d)", clean_title, imp)
                return existed.to_dict()

            ev = MacroEvent(
                event_hash=ev_hash,
                title=clean_title[:256],
                summary=clean_summary[:1000],
                category=category or "地缘政治",
                source="manual",
                importance=imp,
                published_at=datetime.now(),
            )
            session.add(ev)
            session.commit()
            logger.info("已录入人工重大局势事件: [%s] (分类: %s, 重要度: %d)", clean_title, ev.category, imp)
            return ev.to_dict()
        except Exception as e:
            session.rollback()
            logger.error("人工录入局势事件异常: %s", str(e))
            raise
        finally:
            session.close()

    def get_recent_events(
        self,
        days: int = 14,
        min_importance: int = 3,
        limit: int = 60,
    ) -> List[Dict[str, Any]]:
        """获取近 N 天滚动记忆窗口内的世界局势事件（人工事件强制置顶且保留 30 天）"""
        now = datetime.now()
        cutoff_news = now - timedelta(days=days)
        cutoff_manual = now - timedelta(days=max(days, 30))

        session = db_manager.get_session()
        try:
            manual_rows = (
                session.query(MacroEvent)
                .filter(MacroEvent.source == "manual", MacroEvent.published_at >= cutoff_manual)
                .order_by(desc(MacroEvent.importance), desc(MacroEvent.published_at))
                .all()
            )
            news_rows = (
                session.query(MacroEvent)
                .filter(
                    MacroEvent.source != "manual",
                    MacroEvent.importance >= min_importance,
                    MacroEvent.published_at >= cutoff_news,
                )
                .order_by(desc(MacroEvent.importance), desc(MacroEvent.published_at))
                .limit(limit)
                .all()
            )

            merged: List[Dict[str, Any]] = []
            seen = set()
            for row in manual_rows + news_rows:
                if row.event_hash in seen:
                    continue
                seen.add(row.event_hash)
                merged.append(row.to_dict())
                if len(merged) >= limit:
                    break
            return merged
        finally:
            session.close()

    def get_latest_report(self) -> Optional[Dict[str, Any]]:
        """读取最新一期《世界局势大趋势简报》"""
        session = db_manager.get_session()
        try:
            row = (
                session.query(MacroTrendReport)
                .order_by(desc(MacroTrendReport.created_at), desc(MacroTrendReport.id))
                .first()
            )
            return row.to_dict() if row else None
        finally:
            session.close()

    def generate_macro_report(self, days: int = 14) -> Optional[Dict[str, Any]]:
        """合成世界局势大趋势研报；LLM 异常或未配置时不编造假结论，沿用最近一期有效研报"""
        events = self.get_recent_events(days=days, min_importance=3, limit=60)
        if not events:
            # 放宽重要度门槛再取一次
            events = self.get_recent_events(days=days, min_importance=1, limit=40)

        if not events:
            logger.warning("事件库为空，无法生成新的世界局势大趋势简报，尝试沿用历史研报。")
            latest = self.get_latest_report()
            if latest:
                latest["fallback_used"] = True
            return latest

        # 格式化事件输入
        lines = []
        for idx, ev in enumerate(events, 1):
            tag = "[人工重要研判]" if ev.get("source") == "manual" else f"[{ev.get('source')}]"
            lines.append(
                f"{idx}. {tag} [{ev.get('category')} | 重要度:{ev.get('importance')}/5 | {ev.get('published_at')}] "
                f"{ev.get('title')} —— {ev.get('summary', '')[:220]}"
            )
        events_block = "\n".join(lines)

        user_prompt = MACRO_TREND_USER_TEMPLATE.format(
            today_str=datetime.now().strftime("%Y-%m-%d %H:%M"),
            events_block=events_block,
        )

        # 如果调用的是默认未配置 Key 的 llm_client 且未返回合法结构，绝不编造假研报
        try:
            if getattr(llm_client, "_get_client", None) and llm_client._get_client() is None:
                # 允许测试环境通过 monkeypatch llm_client.chat_complete 注入响应，
                # 因此仅在 chat_complete 为未打桩原始方法时直接降级
                is_mocked = not hasattr(llm_client.chat_complete, "__func__") or (
                    llm_client.chat_complete.__func__ is not type(llm_client).chat_complete
                )
                if not is_mocked:
                    logger.warning("当前大模型未配置 API Key，跳过宏观合成并沿用历史有效研报。")
                    latest = self.get_latest_report()
                    if latest:
                        latest["fallback_used"] = True
                    return latest

            resp_text = llm_client.chat_complete(
                system_prompt=MACRO_TREND_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                temperature=0.2,
            )
            parsed = output_parser.extract_json_block(resp_text)
            if (
                not parsed
                or not isinstance(parsed, dict)
                or not parsed.get("macro_regime")
                or not parsed.get("summary_markdown")
            ):
                logger.warning("大模型宏观研报输出未能解析出合规结构，保留上期有效研报。")
                latest = self.get_latest_report()
                if latest:
                    latest["fallback_used"] = True
                return latest

            regime = str(parsed["macro_regime"]).strip()[:64]
            drivers = parsed.get("key_drivers") or []
            if not isinstance(drivers, list):
                drivers = [str(drivers)]
            drivers_json = json.dumps([str(d) for d in drivers], ensure_ascii=False)
            summary_md = str(parsed["summary_markdown"]).strip()

            provider_conf = config.default_providers.get(config.current_provider_name)
            model_name = provider_conf.model_name if provider_conf else config.current_provider_name

            session = db_manager.get_session()
            try:
                report = MacroTrendReport(
                    report_date=datetime.now().strftime("%Y-%m-%d"),
                    macro_regime=regime,
                    key_drivers_json=drivers_json,
                    summary_markdown=summary_md,
                    model_name=model_name,
                )
                session.add(report)
                session.commit()
                res = report.to_dict()
                res["fallback_used"] = False
                logger.info("世界局势大趋势研报生成成功: 定调=[%s], 核心驱动=%d 条", regime, len(drivers))
                return res
            except Exception as e:
                session.rollback()
                logger.error("宏观大趋势研报入库异常: %s", str(e))
            finally:
                session.close()
        except Exception as e:
            logger.error("世界局势大趋势合成执行异常: %s", str(e))

        latest = self.get_latest_report()
        if latest:
            latest["fallback_used"] = True
        return latest


# 全局世界局势情报服务单例
macro_intel_service = MacroIntelService()
