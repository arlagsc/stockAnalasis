# 世界局势驱动的长线股票 AI 托管策略设计规格文档

> 文档版本：v1.0  
> 编写日期：2026-12-18  
> 适用项目：StockAI 智能股票分析与托管系统  
> 目标范围：后端策略引擎重构、数据库增量扩展、RESTful API 及 Web / PWA 端可视面板  

---

## 1. 背景与现状问题诊断

通过对现有代码库与本地数据库 [`stock_ai.db`](file:///d:/AI/stockAnalasis/stock_ai.db) 的实测核查，当前 AI 托管系统效果不佳的根本原因集中在以下四个方面：

1. **决策链路为纯短线单日追涨**：
   - [`AutoTrader._screen_candidates`](file:///d:/AI/stockAnalasis/app/services/auto_trader.py#L174-L221) 仅根据全市场单日涨跌幅（`+1.0%` 至 `+5.5%`）与换手率（`2.0%` 至 `8.0%`）筛选 Top 10 标的。
   - 输入大模型的上下文仅包含单日价格、涨跌幅、换手率、PE 与量化初筛分，完全缺乏国际局势、宏观政策、行业景气度及多周期趋势背景。
2. **行业与板块映射处于完全空白状态**：
   - 实测 [`stock_ai.db`](file:///d:/AI/stockAnalasis/stock_ai.db) 中 `stock_basic` 表的 5,565 条记录，`industry` 字段全部为默认值 `常规板块`。系统无法执行“先定板块、再精选个股”的自上而下配置。
3. **高频交易与短线风控破坏长线收益**：
   - [`AutonomousScheduler`](file:///d:/AI/stockAnalasis/app/services/scheduler_service.py) 每个交易日于 `09:35` 与 `14:45` 触发建仓，并在盘中 `10:00-14:40` 每 15 分钟执行一次巡检平仓。
   - [`AutoTrader.execute_auto_selling`](file:///d:/AI/stockAnalasis/app/services/auto_trader.py#L292-L471) 默认执行 `-5.0%` 硬止损、`+10.0%` 动态止盈以及收盘价跌破 `MA20` 超过 `1.5%` 且 `MACD` 死叉即平仓的短线纪律，导致标的在正常洗盘震荡中被频繁止损出局，或在主升浪初期即过早止盈，同时反复叠加印花税与券商佣金磨损。
4. **基本面数据失真与存量微盘持仓偏离**：
   - [`DataFetcher.fetch_financial_summary`](file:///d:/AI/stockAnalasis/app/data/fetcher.py#L453-L475) 当前始终返回写死的静态财务默认值（如固定 `ROE = 14.8%`、`revenue_growth = 12.5%`），未接入真实财务指标，极易误导大模型评估个股质地。
   - 实测 `virtual_positions` 表中 AI 账户当前持仓为 `301353 普莱得`、`001376 百通能源`、`001387 雪祺电气` 等小微盘标的；`trader_skills` 表内 9 条军规中有 7 条为重复的“破位果断截断亏损纪律”本地兜底记录，缺少长线持仓所需的宏观与基本面维度。

---

## 2. 改造目标与核心边界

### 2.1 核心业务目标

将 AI 股票托管策略全面重构为**自上而下、逻辑主导的长线投资体系**，实现以下业务闭环：
1. **全球局势感知**：持续抓取国内全球财经快讯，结合可选联网搜索与人工重大局势录入，形成结构化的《世界局势与大趋势简报》。
2. **先定看多板块**：依据世界局势与产业周期推演，在标准化的 A 股核心赛道内明确 3 至 5 个长期看多板块及 2 至 4 个规避板块。
3. **再选行业龙头**：仅从看多板块的行业龙头池内，结合真实财务数据与 MA60 / MA120 长周期技术位置精选优质标的。
4. **逻辑主导长线持有**：彻底取消盘中 15 分钟巡检与 `+10%` 固定止盈，以**持仓投资逻辑卡（Thesis）**为核心驱动持仓生命周期，低频周度复核与事件驱动复核相结合。

### 2.2 范围与边界约束

- **标的范围**：聚焦 A 股行业龙头与核心受益个股，剔除小微盘纯题材股、ST / 退市股与基本面亏损股，暂不纳入 ETF 标的。
- **情报采集模式**：采用“国内免费全球财经快讯底稿 + 可选联网搜索 API / 联网模型补充 + 人工录入重大局势事件”的混合模式，适配远程服务器 `172.16.9.28` 网络环境。
- **前端改造范围**：本次优先完成后端策略引擎重构、数据库增量表扩展、RESTful API 及 **Web / PWA 端完整可视面板**；PySide6 桌面端保持接口向后兼容不报错，暂不同步改造桌面 UI。
- **生产数据库红线**：严格遵守零破坏向后兼容准则，仅增量建表与字段回填，严禁删除、重命名或清空任何既有表与历史数据。

---

## 3. 整体架构与三层数据流

整个长线投研与托管中枢拆分为三层解耦引擎，层与层之间通过 SQLite 持久化中间结论与明确的数据契约通信，确保每一步推演均可追溯、可审计、可独立测试：

```mermaid
flowchart TD
    subgraph L1["第一层：全球局势情报采集 (MacroIntelService)"]
        S1["国内全球财经快讯 (财联社电报 / 新浪 / AkShare)"]
        S2["可选联网搜索补充 (Tavily / Serper)"]
        S3["人工录入重大局势事件 (Web 面板)"]
        S1 --> Dedup["清洗去重与五维归类"]
        S2 --> Dedup
        S3 --> Dedup
        Dedup --> T_Event[("表: macro_events")]
        T_Event --> MacroLLM["LLM 宏观大趋势合成 (14 天窗口)"]
        MacroLLM --> T_Report[("表: macro_trend_reports")]
    end

    subgraph L2["第二层：板块主线与龙头映射 (SectorResearchService)"]
        T_Report --> SectorLLM["LLM 板块景气度与受益推演"]
        Catalog["标准赛道龙头词典 (sector_catalog.json + 在线行业同步)"] --> SectorLLM
        SectorLLM --> T_Sector[("表: sector_theses")]
    end

    subgraph L3["第三层：长线龙头精选与逻辑托管 (AutoTrader + AutonomousScheduler)"]
        T_Sector --> Screener["板块龙头四步漏斗 (市值 + 真实财务 + MA60/MA120)"]
        Screener --> LongLLM["LLM 龙头终审 + 长线军规注入"]
        LongLLM --> Trade["仿真撮合 buy_stock / sell_stock"]
        LongLLM --> T_Thesis[("表: position_theses 持仓逻辑卡")]
        T_Event --> Review["每周大研判 / 重大事件紧急复核 / 盘后轻量风控"]
        T_Thesis --> Review
        Review --> Trade
    end
```

### 层间依赖边界

| 层级 | 核心服务模块 | 输入依赖 | 持久化输出 | 失败降级原则 |
| :--- | :--- | :--- | :--- | :--- |
| 第一层 | [`app/services/macro_intel_service.py`](file:///d:/AI/stockAnalasis/app/services/macro_intel_service.py) | 外部快讯、可选搜索、人工事件 | `macro_events`、`macro_trend_reports` | 沿用最近一期有效研报，绝不伪造宏观结论 |
| 第二层 | [`app/services/sector_research_service.py`](file:///d:/AI/stockAnalasis/app/services/sector_research_service.py) | 最新宏观研报、`sector_catalog.json`、赛道 K 线 | `sector_theses`、`stock_basic.industry` | 沿用当前活跃 `sector_theses`，强制校验标准赛道名 |
| 第三层 | [`app/services/auto_trader.py`](file:///d:/AI/stockAnalasis/app/services/auto_trader.py)、[`app/services/scheduler_service.py`](file:///d:/AI/stockAnalasis/app/services/scheduler_service.py) | 活跃 `BULLISH` / `AVOID` 板块、真实财务、长周期 K 线、逻辑卡 | `position_theses`、`virtual_positions`、`virtual_trades`、`trader_skills` | LLM 异常时保持观望与现有持仓，严禁退化为短线瞎买 |

---

## 4. 数据库增量设计（零破坏向后兼容）

在 [`app/core/database.py`](file:///d:/AI/stockAnalasis/app/core/database.py) 中通过 SQLAlchemy ORM 模型增量新增以下 4 张数据表（利用 `Base.metadata.create_all` 自动幂等创建 `CREATE TABLE IF NOT EXISTS`），严禁修改、删除或清空 `stock_basic`、`virtual_accounts`、`virtual_positions`、`virtual_trades`、`trader_skills` 等既有表结构及数据。

### 4.1 `macro_events`（世界局势事件库）

| 字段名 | SQL 类型 | 约束 / 索引 | 默认值 | 业务说明 |
| :--- | :--- | :--- | :--- | :--- |
| `id` | `Integer` | `primary_key=True, autoincrement=True` | 自动递增 | 主键 ID |
| `event_hash` | `String(64)` | `unique=True, nullable=False, index=True` | 无 | 规范化标题的 MD5 摘要，防止重复入库 |
| `title` | `String(256)` | `nullable=False` | 无 | 事件标题 |
| `summary` | `Text` | `nullable=False` | `""` | 事件核心内容摘要（限 500 字内） |
| `category` | `String(32)` | `index=True` | `"地缘政治"` | 五维分类：地缘政治 / 全球货币与利率 / 科技与产业周期 / 能源与大宗商品 / 国内宏观与政策 |
| `source` | `String(32)` | `index=True` | `"cls"` | 来源标识：`cls`（财联社）、`sina`（新浪）、`akshare`、`web_search`、`manual`（人工录入） |
| `importance` | `Integer` | `index=True` | `3` | 重要度评分 1 至 5 级；人工录入事件默认为 `5` |
| `published_at` | `DateTime` | `index=True` | `datetime.now` | 事件发布时间 |
| `created_at` | `DateTime` | 无 | `datetime.now` | 本地入库时间 |

### 4.2 `macro_trend_reports`（世界局势大趋势研报）

| 字段名 | SQL 类型 | 约束 / 索引 | 默认值 | 业务说明 |
| :--- | :--- | :--- | :--- | :--- |
| `id` | `Integer` | `primary_key=True, autoincrement=True` | 自动递增 | 主键 ID |
| `report_date` | `String(16)` | `nullable=False, index=True` | 无 | 研报日期（格式 `YYYY-MM-DD`） |
| `macro_regime` | `String(64)` | `nullable=False` | `"均衡观察"` | 宏观定调标签（如避险防御 / 宽松成长 / 资源通胀 / 自主可控 / 政策驱动） |
| `key_drivers_json` | `Text` | `nullable=False` | `"[]"` | 核心国际驱动变量 JSON 数组 |
| `summary_markdown` | `Text` | `nullable=False` | `""` | 世界局势与大趋势对 A 股中长期影响的完整分析 |
| `model_name` | `String(64)` | `nullable=False` | `""` | 生成本报告使用的大模型名称 |
| `created_at` | `DateTime` | `index=True` | `datetime.now` | 生成时间戳 |

### 4.3 `sector_theses`（板块主线逻辑表）

| 字段名 | SQL 类型 | 约束 / 索引 | 默认值 | 业务说明 |
| :--- | :--- | :--- | :--- | :--- |
| `id` | `Integer` | `primary_key=True, autoincrement=True` | 自动递增 | 主键 ID |
| `report_id` | `Integer` | `nullable=False, index=True` | 无 | 关联的 `macro_trend_reports.id` |
| `sector_name` | `String(64)` | `nullable=False, index=True` | 无 | 标准赛道名称，必须严格匹配 `sector_catalog.json` |
| `stance` | `String(16)` | `nullable=False, index=True` | `"BULLISH"` | 立场：`BULLISH`（看多主线）或 `AVOID`（规避主线） |
| `confidence` | `Float` | 无 | `75.0` | 逻辑置信度评分（0 至 100） |
| `horizon` | `String(32)` | 无 | `"3-12个月"` | 预期逻辑兑现周期 |
| `thesis_logic` | `Text` | `nullable=False` | `""` | 世界局势至该板块的景气传导因果链 |
| `invalidation_conditions` | `Text` | `nullable=False` | `""` | 明确的可观测逻辑证伪条件 |
| `is_active` | `Boolean` | `index=True` | `True` | 是否为当前生效期的板块配置结论 |
| `updated_at` | `DateTime` | 无 | `datetime.now` | 最近更新时间 |

### 4.4 `position_theses`（持仓长线投资逻辑卡）

| 字段名 | SQL 类型 | 约束 / 索引 | 默认值 | 业务说明 |
| :--- | :--- | :--- | :--- | :--- |
| `id` | `Integer` | `primary_key=True, autoincrement=True` | 自动递增 | 主键 ID |
| `account_type` | `String(32)` | `nullable=False, index=True` | `"AI"` | 归属账户（`AI` / `MANUAL`） |
| `symbol` | `String(16)` | `nullable=False, index=True` | 无 | 6 位股票代码 |
| `name` | `String(64)` | `nullable=False` | `""` | 股票简称 |
| `sector_name` | `String(64)` | `index=True` | `""` | 建仓时归属的标准赛道名称 |
| `sector_thesis_id` | `Integer` | `nullable=True` | `None` | 关联的 `sector_theses.id` |
| `buy_logic` | `Text` | `nullable=False` | `""` | 建仓核心长线逻辑（宏观 + 板块 + 龙头地位） |
| `invalidation_conditions` | `Text` | `nullable=False` | `""` | 持仓卖出触发的逻辑证伪条件 |
| `entry_price` | `Float` | 无 | `0.0` | 首次建仓参考成本价（元） |
| `peak_price` | `Float` | 无 | `0.0` | 建仓后持续追踪的最高收盘价或盘口最高价（元） |
| `last_review_status` | `String(24)` | `index=True` | `"VALID"` | 最新逻辑复核态：`VALID`（完好）/ `WEAKENING`（转弱）/ `INVALIDATED`（证伪）/ `LEGACY`（遗留旧仓） |
| `last_review_note` | `Text` | 无 | `""` | 最近一次逻辑复核结论摘要 |
| `last_reviewed_at` | `DateTime` | `nullable=True` | `None` | 最近一次复核时间 |
| `status` | `String(16)` | `index=True` | `"OPEN"` | 生命周期状态：`OPEN`（持仓跟踪中）/ `CLOSED`（已平仓归档） |
| `created_at` | `DateTime` | 无 | `datetime.now` | 建仓逻辑卡创建时间 |
| `updated_at` | `DateTime` | 无 | `datetime.now` | 最近更新时间 |

### 4.5 既有表字段增量回填说明

- `stock_basic.industry` 字段无需修改表结构，由 `SectorResearchService.sync_industry_mapping()` 以幂等 `UPDATE` 方式，将 `sector_catalog.json` 中的核心龙头与在线行业数据回填写入 `stock_basic.industry`，消除全库 `常规板块` 盲区。

---

## 5. 第一层：全球局势情报采集引擎

模块路径：[`app/services/macro_intel_service.py`](file:///d:/AI/stockAnalasis/app/services/macro_intel_service.py)

### 5.1 混合四通道采集架构

针对服务器 `172.16.9.28` 的国内网络环境，设计并行隔离的四通道采集流水线（每个通道独立设置 `timeout=8` 秒并捕获异常，单源限流或超时不影响其余源）：

1. **通道 1：国内全球财经电报（主通道）**
   - 财联社全球电报接口 + 新浪全球财经滚动快讯，重点抓取国际市场、央行货币政策、地缘冲突、大宗商品与全球产业链要闻。
2. **通道 2：AkShare 国际与国内宏观快讯（备选通道）**
   - 封装 AkShare 宏观新闻与全球财经资讯接口，当主通道返回条数不足时提供补充。
3. **通道 3：可选联网搜索补充（扩展通道）**
   - 在 [`app/core/config.py`](file:///d:/AI/stockAnalasis/app/core/config.py) 的 `AppConfig` 中新增可选字段 `macro_search_provider`（默认 `"none"`，支持 `"tavily"` / `"serper"`）与 `macro_search_api_key`（经 `SecurityManager` 加密持久化或环境变量注入）。
   - 开启后仅在每周日大研判或手动刷新时，针对“地缘冲突与贸易关税”、“美联储货币与美元走势”、“全球 AI 与算力供应链”、“能源与有色金属供需”四组固定长线主题执行精准检索；未配置时静默跳过，零额外费用。
4. **通道 4：人工录入重大局势事件（最高权重通道）**
   - 提供 `add_manual_event(title, summary, category, importance=5)` 接口。人工录入事件默认赋予 `source="manual"` 与最高权重 `importance=5`，在后续所有研判中强制优先置顶。

### 5.2 降噪去重、五维归类与滚动记忆窗口

1. **规范化去重**：移除标题中的空白字符、全半角标点及常见电报前缀（如 `【财联社】`），计算 UTF-8 MD5 作为 `event_hash`，入库前查询去重。
2. **短线噪音过滤**：通过关键词黑名单过滤单日个股涨停板复盘、分红送转提醒、娱乐八卦及游资龙虎榜等短线噪音。
3. **五维归类与重要度评估**：基于多维度关键词词典将事件自动归类为：
   - **地缘政治**：战争冲突、制裁、关税、贸易协定、航运通道封锁、大选与外交转向；
   - **全球货币与利率**：美联储、欧央行、日本央行利率决议、CPI、非农就业、美债收益率、汇率波动；
   - **科技与产业周期**：AI 算力突破、半导体出口管制、具身智能、低空经济、新能源技术迭代；
   - **能源与大宗商品**：原油减产/增产、黄金储备、铜铝锂稀土供给冲击、粮食与航运运价；
   - **国内宏观与政策**：财政赤字、降准降息、产业五年规划、设备更新、消费刺激与国产替代政策。
   - 根据关键词命中级别与来源权重计算 `importance`（1 至 5）。
4. **14 天滚动记忆窗口**：
   - 调用 `generate_macro_report()` 时，从 `macro_events` 提取**最近 14 天内** `importance >= 3` 的事件（按 `importance` 降序、时间倒序取前 60 条），并与近 30 天内全部 `source="manual"` 人工事件合并去重，避免单日脉冲新闻干扰长线判断。

### 5.3 宏观大趋势合成 (`generate_macro_report()`)

- 组装滚动记忆窗口事件，调用 `llm_client.chat_complete`（配合 `MACRO_TREND_SYSTEM_PROMPT`）输出严格 JSON：
  - `macro_regime`：当前全球宏观周期定调；
  - `key_drivers`：3 至 5 条核心国际驱动主线（每条含驱动事件、方向、预计持续周期）；
  - `summary_markdown`：世界局势对 A 股大势与结构性机会的深度推导。
- 解析成功后落库 `macro_trend_reports`；若大模型未配置 Key、请求超时或返回非预期结构，则记录错误日志并**沿用数据库最近一期有效研报**，严禁生成虚假拟真宏观结论。

---

## 6. 第二层：板块主线推演引擎与行业龙头映射

模块路径：[`app/services/sector_research_service.py`](file:///d:/AI/stockAnalasis/app/services/sector_research_service.py)、[`app/data/sector_catalog.json`](file:///d:/AI/stockAnalasis/app/data/sector_catalog.json)

### 6.1 标准 A 股长线赛道与核心龙头词典 (`sector_catalog.json`)

为彻底消除行业盲区与防止大模型编造非标准板块名，构建静态与动态双轨映射：

1. **本地标准赛道词典 (`app/data/sector_catalog.json`)**
   - 预置 **28 个标准长线投资赛道**，覆盖全球宏观传导的主要 A 股方向：
     - 资源与避险：`黄金与贵金属`、`工业金属（铜铝）`、`战略小金属与稀土`、`石油与油气开采`、`煤炭能源`；
     - 自主可控与高端制造：`国防军工`、`半导体设备与材料`、`算力芯片与服务器`、`光模块与高速通信`、`工业母机与自动化`、`船舶制造与海工`；
     - 电力能源与新基建：`电力与公用事业`、`电网设备与特高压`、`储能与锂电龙头`、`风电与核电`；
     - 科技与新兴产业：`人工智能应用与软件`、`机器人与具身智能`、`智能汽车与智驾`、`消费电子龙头`、`低空经济与商业航天`；
     - 医药消费与高股息：`创新药与CXO`、`医疗器械龙头`、`食品饮料龙头`、`家电出海龙头`、`银行与高股息红利`、`非银金融（券商保险）`、`远洋航运与港口`、`化工与新材料龙头`。
   - 每个赛道精选 10 至 20 支真实 A 股核心权重/龙头代码（总计覆盖约 400 支大中盘行业代表标的），包含代码、名称与龙头层级权重。
2. **全市场行业在线回填 (`sync_industry_mapping()`)**
   - 首先依据 `sector_catalog.json` 为核心龙头赋值标准 `industry`；再尝试通过在线行业分类接口补全其余标的的 `stock_basic.industry`，确保全市场视图同步改善。

### 6.2 赛道中长期趋势计算与板块主线推演 (`evaluate_sectors()`)

1. **赛道强弱快照计算**：
   - 从 `sector_catalog.json` 中各赛道抽取前 5 支核心权重股的日 K 线（近 120 根），计算各赛道等权平均的近 20 日涨跌幅、近 60 日涨跌幅与站上 MA60 龙头占比，作为宏观推演时的客观市场验证参照。
2. **大模型板块推演与白名单硬校验**：
   - 将《世界局势大趋势简报》、近 14 天高重要度事件（含人工事件）及 28 个标准赛道列表与趋势快照输入 `SECTOR_EVAL_SYSTEM_PROMPT`。
   - 强制要求模型**仅能从 28 个标准赛道名称中选择**：
     - 输出 3 至 5 个 `BULLISH`（长期看多）板块，含 `confidence`（0 至 100）、`horizon`（如 `3-12个月`）、`thesis_logic`（全球局势至该赛道的收益因果链）及 `invalidation_conditions`（清晰可观测的证伪条件）；
     - 输出 2 至 4 个 `AVOID`（明确规避）板块，说明受当前局势压制的理由。
   - **白名单过滤与幂等更新**：解析结果后校验 `sector_name` 是否存在于标准词典（过滤掉任何幻觉自造板块名），将旧期 `sector_theses.is_active` 置为 `False`，写入本期有效记录。若 LLM 异常则保留上一期有效板块配置。

---

## 7. 第三层：长线龙头精选、逻辑卡、风控退出与低频调度

### 7.1 真实基本面补齐与长周期技术指标扩展

1. **真实财务摘要采集（[`app/data/fetcher.py`](file:///d:/AI/stockAnalasis/app/data/fetcher.py)）**：
   - 重写 `fetch_financial_summary(symbol)`：接入新浪财经主要财务指标 / AkShare `stock_financial_abstract_ths` 解析真实 `ROE`、`revenue_growth`（营收同比增速）、`profit_growth`（净利润同比增速）、`debt_ratio`（资产负债率）与 `report_period`。
   - 增加内存/文件按日缓存，避免重复抓取；若在线接口抓取异常，返回 `{"data_available": False}` 并在 Prompt 中明确标注“财务明细暂缺”，**彻底废除写死假默认值的逻辑**。
2. **长周期技术指标扩展（[`app/data/indicators.py`](file:///d:/AI/stockAnalasis/app/data/indicators.py)）**：
   - 日 K 线拉取长度默认提升至 `250` 根，在 `calculate_all_indicators()` 与 `extract_latest_snapshot()` 中新增：
     - 长周期均线：`ma60`、`ma120`、`ma250`（年线）；
     - 区间涨跌幅：`pct_20d`（近 20 日涨跌幅）、`pct_60d`（近 60 日涨跌幅）、`pct_120d`（近 120 日涨跌幅）；
     - 位置度量：`drawdown_from_1y_high`（当前价距近 250 日最高价的回撤百分比）。

### 7.2 板块内长线龙头四步精选漏斗（重构 [`app/services/auto_trader.py`](file:///d:/AI/stockAnalasis/app/services/auto_trader.py)）

彻底废除基于单日涨跌幅和换手率的全市场随机追涨，重构 `execute_auto_trading()` 流程为以下四步：

1. **第一步：看多板块与人工事件锁定**
   - 读取 `sector_theses` 中 `is_active=True`、`stance="BULLISH"` 且 `confidence >= 75.0` 的板块清单（若为空则本次空仓观望）；同步读取 `stance="AVOID"` 板块清单作为反向屏蔽列表。
   - 汇总上述看多板块对应的 `sector_catalog.json` 核心龙头代码池，自动过滤已持仓（若满足 7.3 节补仓条件则允许保留进入补仓评估）或所属板块已达持仓上限（单板块最多 2 支）的标的。
2. **第二步：龙头资质与位置硬过滤**
   - 结合全市场行情快照过滤：
     - 剔除名称含 `ST` 或 `退` 的风险股；
     - 剔除价格异常或停牌股；
     - 市值门槛：默认 `total_market_val >= 100.0` 亿元（针对“工业母机与自动化”、“低空经济与商业航天”等细分专精赛道放宽至 `>= 50.0` 亿元），彻底屏蔽小微盘炒作股；
     - 盈利底线：剔除亏损股（`pe_ratio <= 0`）以及无真实基本面支撑的极端高估股（`pe_ratio > 120`，除非行业处于高成长扭亏周期并有明确说明）；
     - 防追高红线：拉取近 250 日 K 线后，剔除近 20 日涨幅 `pct_20d > 35.0%` 的短线脉冲过热股，防止在高位接盘。
3. **第三步：长周期多因子综合排序（每看多板块取前 3 至 4 支，形成 Top 12 精锐池）**
   - 评分结构（满分 100 分）：
     - 板块置信度与行业龙头地位权重（35 分）：总市值行业排名与核心权重层级；
     - 真实基本面质地（35 分）：`ROE >= 10%`、营收与利润正增长、估值合理度（PE/PB 适中）；
     - 长周期技术健康度（30 分）：股价位于 `MA60` 或 `MA120` 上方且均线斜率向上，或放量突破后温和回踩 `MA60` 附近且 `pct_20d` 处于 `-5%` 至 `+18%` 的低位建仓安全区。
4. **第四步：大模型终审裁决与持仓逻辑卡绑定**
   - 将《世界局势大趋势简报》、入选板块的 `thesis_logic` 与 `invalidation_conditions`、Top 12 龙头的基本面与长周期位置快照、以及长线操盘军规注入 `LONG_TERM_TRADE_SYSTEM_PROMPT`。
   - 大模型输出结构化建仓决策（允许返回空数组 `[]` 保持空仓耐心等待）；
   - 首次建仓、补仓或存量升级通过后，**强制同步在 `position_theses` 表写入或更新长线投资逻辑卡**（固化 `sector_name`、`buy_logic`、`invalidation_conditions`、`entry_price`、`peak_price` 与 `last_review_status="VALID"`）。

### 7.3 长线仓位管理与加仓规则

- **账户分散上限**：总持仓数量上限 `5` 支；**同一标准板块最多持有 `2` 支**（避免单一主线失效造成净值大幅回撤）。
- **单票资金控制**：单票最大市值占账户总权益上限设为 `25%`；首次建仓按置信度分配 `15%` 至 `20%` 目标仓位；当已有持仓的逻辑卡复核为 `VALID`、关联板块置信度提高且股价回踩 `MA60` 支撑区、同时当前该票占总资产比例低于 `18%` 时，允许按规则补仓至最高 `25%`。

### 7.4 逻辑主导型长线退出机制（四条铁律）

彻底废除原有的 `-5%` 止损、`+10%` 止盈、`MA20` 破位平仓以及盘中 15 分钟巡检，改为以下四条按优先级依次判定的退出规则（均需满足 A 股 `T+1` `available_amount > 0` 前置校验）：

1. **规则 1（最高优先级）：宏观 / 板块逻辑证伪**
   - 在每周大研判或重大事件复核时，大模型对照最新《世界局势大趋势简报》与事件库逐一审计每张 `OPEN` 逻辑卡的 `invalidation_conditions`；
   - 若所属板块已转为 `AVOID`，或逻辑卡被裁决为 `INVALIDATED`（例如地缘冲突彻底缓和导致避险金属逻辑终结、核心海外管制或产业政策逆转），无论当前盈亏，在下一个交易窗口坚决平仓离场。
2. **规则 2：长周期趋势破坏 + 逻辑转弱共振**
   - 当标的收盘价同时有效跌破 `MA60 * 0.97` 且跌破 `MA120 * 0.98`，**并且**最近一次逻辑复核状态为 `WEAKENING` 时，判定长线趋势瓦解，触发离场；
   - 若逻辑仍为 `VALID` 且仅短期跌破 `MA20` 或出现 `-5%` 级别的常规回撤，**保持静默持有，不触发卖出**。
3. **规则 3（风控底线）：宽幅硬止损 (`-15%`)**
   - 持仓浮动亏损达到或低于 `-15.0%`（支持配置调整）时，触发黑天鹅风控底线强制止损，防范个股突发财务或黑天鹅事件导致的深度套牢。
4. **规则 4（长牛保护）：大幅盈利后的高点移动回撤止盈**
   - 每个交易日收盘后更新 `position_theses.peak_price = max(peak_price, current_price)`；
   - 当持仓自 `entry_price` 起计算的历史最高浮盈达到或超过 **`+35.0%`** 后，自动激活长线移动止盈保护：若当前价格自 `peak_price` 回撤幅度达到 **`15.0%`** 且有效跌破 `MA60`，则执行锁定利润平仓；在盈利未及 `+35%` 或未出现有效破位回撤前，绝不因 `+10%` 等短线涨幅提前卖飞。

### 7.5 存量旧持仓平滑过渡机制

针对系统上线前 AI 账户中已有的无逻辑卡旧持仓（如 `301353 普莱得`、`001376 百通能源`、`001387 雪祺电气`）：
- 系统在首次执行长线复核时，自动为没有 `OPEN` 逻辑卡的现有 AI 持仓生成兜底记录，标注 `last_review_status = "LEGACY"`；
- 由大模型结合首期《世界局势大趋势简报》与看多板块主线进行评估：若该标的不属于当前看多龙头主线且基本面不符合长线门槛，则标记为逻辑不符并在下一个交易窗口平滑清退（释放现金给主线龙头）；若契合主线则直接升级为正式长线逻辑卡。

### 7.6 低频自主调度器（重构 [`app/services/scheduler_service.py`](file:///d:/AI/stockAnalasis/app/services/scheduler_service.py)）

废除每日早盘/尾盘建仓与 15 分钟盘中巡检循环，重构为低频事件驱动型长线节律：

| 调度节点 | 触发时间 / 条件 | 执行动作 | 是否触发交易 |
| :--- | :--- | :--- | :--- |
| 每日早晚情报采集 | 每日 `08:30` 与 `18:00`（含周末） | 采集全球财经快讯写入 `macro_events` | 否 |
| 重大事件应急复核 | 检测到新入库或人工录入 `importance == 5` 事件 | 立即生成局部更新简报，复核受影响的 `sector_theses` 与持仓逻辑卡；若出现 `INVALIDATED` 则标记待执行队列 | 标记待平仓，开盘窗口执行 |
| 每日盘后轻量风控 | 交易日 `15:15` | 定向拉取持仓收盘价，更新 `peak_price`，仅校验 `-15%` 硬止损与 `+35%` 后回撤 `15%` 移动保护（**零 LLM 调用**） | 仅极端风控达标时在次日 `09:40` 执行 |
| 每周宏观大研判 | 每周日 `20:00` | 汇总近 14 天世界局势 -> 生成《大趋势简报》-> 刷新 28 赛道 `BULLISH`/`AVOID` -> 复核所有持仓逻辑卡 -> 生成下周拟调仓与建仓计划 | 否（生成计划） |
| 交易窗口执行 | 周一 `09:40`（及每日 `09:40` 消费待办队列） / 必要时 `14:40` | 执行待平仓订单与长线龙头建仓/补仓计划 | 是 |

- 保留全局一键急停断电熔断（`emergency_stop` / Kill Switch）及现有状态枚举与 API 方法签名。

### 7.7 提示词体系与技能引擎长线化（[`prompts.py`](file:///d:/AI/stockAnalasis/app/ai/prompts.py)、[`skill_engine.py`](file:///d:/AI/stockAnalasis/app/ai/skill_engine.py)）

- 在 [`app/ai/prompts.py`](file:///d:/AI/stockAnalasis/app/ai/prompts.py) 新增四大长线专用 Prompt：
  1. `MACRO_TREND_SYSTEM_PROMPT` / `MACRO_TREND_USER_TEMPLATE`：世界局势合成与宏观定调；
  2. `SECTOR_EVAL_SYSTEM_PROMPT` / `SECTOR_EVAL_USER_TEMPLATE`：标准赛道看多/规避主线推演；
  3. `LONG_TERM_TRADE_SYSTEM_PROMPT` / `LONG_TERM_TRADE_USER_TEMPLATE`：看多板块内龙头精选与逻辑卡生成；
  4. `THESIS_REVIEW_SYSTEM_PROMPT` / `THESIS_REVIEW_USER_TEMPLATE`：持仓投资逻辑卡存续审计（`VALID` / `WEAKENING` / `INVALIDATED`）。
- 升级 [`app/ai/skill_engine.py`](file:///d:/AI/stockAnalasis/app/ai/skill_engine.py)：
  - 修改 `TRADE_REFLECTION_SYSTEM_PROMPT`，令平仓复盘聚焦“世界局势前瞻准确度、板块持续性判断、行业龙头安全边际与逻辑证伪响应”；
  - 提供长线默认种子军规（如“无宏观逻辑支撑不重仓”、“不因短期洗盘误杀长线主升浪”），并与现有 `TraderSkill` 历史记录兼容共存。

---

## 8. RESTful API 与 Web / PWA 可视面板

### 8.1 FastAPI 路由增量扩展（[`app/web/api.py`](file:///d:/AI/stockAnalasis/app/web/api.py)）

在完整保留既有 `/api/trading/*` 与 `/api/scheduler/*` 接口契约的前提下，新增 4 个接口：

1. **`GET /api/macro/overview`**
   - 返回当前最新的 `macro_trend_reports` 记录、近 14 天重要事件列表（`macro_events`，按重要度与时间排序，突出显示人工录入事件）、当前生效的 `BULLISH` 与 `AVOID` `sector_theses`（附带每个赛道对应的代表龙头名称与代码）。
2. **`POST /api/macro/refresh`**
   - 参数：`{"run_intel": true, "run_macro_report": true, "run_sector_eval": true}`。
   - 触发全球局势采集、宏观研报重算与板块主线更新，返回执行耗时、新增事件数与最新研报摘要。
3. **`POST /api/macro/events/manual`**
   - 请求体：`{"title": str, "summary": str, "category": str, "importance": int = 5, "trigger_review": bool = True}`。
   - 写入人工重大局势事件（`source="manual"`）；当 `trigger_review=True` 时，触发后台线程立即重算宏观与板块并复核持仓逻辑卡。
4. **`GET /api/trading/theses`**
   - 查询参数：`account_type`（默认 `"AI"`）、`status`（默认 `"OPEN"`）。
   - 返回持仓逻辑卡明细（`symbol`、`name`、`sector_name`、`buy_logic`、`invalidation_conditions`、`entry_price`、`peak_price`、`last_review_status`、`last_review_note`、`last_reviewed_at`）。

### 8.2 Web / PWA 端可视面板改造（[`app/web/static/`](file:///d:/AI/stockAnalasis/app/web/static/index.html)）

在保持原有深色金融终端视觉体系的前提下，升级 [`index.html`](file:///d:/AI/stockAnalasis/app/web/static/index.html)、[`app.js`](file:///d:/AI/stockAnalasis/app/web/static/js/app.js) 与 [`style.css`](file:///d:/AI/stockAnalasis/app/web/static/css/style.css)：

1. **在操盘工作台子选项卡新增【宏观主线】页签**（与现有【当前持仓】、【成交流水】、【收益曲线】、【操盘军规】并列）：
   - **世界局势总判卡片**：展示宏观定调徽章（`macro_regime`）、核心国际驱动因素列表、完整大趋势研报正文（可折叠展开），以及【立即刷新世界局势与板块】操作按钮；
   - **人工录入重大事件抽屉/表单**：提供标题、摘要、五维分类下拉框与“提交后立即复核持仓逻辑”勾选框，便于用户随时注入国际突发局势；
   - **板块主线矩阵**：上下分栏展示看多主线板块卡片（显示置信度进度条、逻辑周期、推导逻辑、证伪条件、核心龙头股快捷跳转芯片）与规避板块警示卡片；
   - **世界局势快讯时间轴**：展示近期入库的高权重事件流，明确区分来源标签（人工研判 / 财联社 / 新浪 / 联网搜索）。
2. **增强【当前持仓】AI 持仓卡片**：
   - 在每条 AI 持仓记录中关联渲染所属板块标签与逻辑状态徽章（`逻辑完好` 绿色 / `逻辑转弱` 琥珀色 / `逻辑证伪` 红色 / `遗留旧仓` 灰色）；
   - 点击持仓卡片的“逻辑详情”按钮可展开查看建仓时的 `buy_logic`、历史最高价 `peak_price` 及 `invalidation_conditions`。
3. **同步更新调度器状态面板**：
   - 更新 [`AutonomousScheduler.get_current_phase_info()`](file:///d:/AI/stockAnalasis/app/services/scheduler_service.py#L86-L161) 的阶段文案，前端实时展示“每日情报采集”、“盘后轻量风控”、“周度宏观与板块研判”与“交易窗口调仓”低频长线节点，替代原有的“15 分钟盘中巡检”展示。

---

## 9. 容灾降级与生产环境安全规范

### 9.1 全链路容灾策略

| 异常场景 | 系统响应策略 | 禁止行为 |
| :--- | :--- | :--- |
| 国内某个财经快讯源超时或被限流 | 单源超时 8 秒跳过，其余数据源继续入库并记录警告日志 | 阻塞主线程或导致整体采集崩溃 |
| 联网搜索未配置 API Key 或配额耗尽 | 自动跳过扩展通道，依靠国内免费电报源与人工事件运行 | 报错中断宏观研报流程 |
| 东方财富/新浪在线行业或财务接口受阻 | 板块池自动以 `sector_catalog.json` 保底；财务缺失显式标记 `data_available=False` | 使用静态写死假 ROE/增速数据欺骗模型 |
| 大模型未配置 Key、超时或输出非标准 JSON | 保持现有有效宏观研报与板块配置，**本轮空仓观望、不执行自动买卖**（仅保留 `-15%` 极端硬止损底线） | 退化为本地短线涨跌幅随机买股 |
| 某只标的历史 K 线不足 60 根（次新股） | 在长线龙头硬过滤阶段直接剔除 | 用模拟随机生成 K 线参与实盘决策 |

### 9.2 远程生产服务器 (`172.16.9.28`) 安全与部署红线

1. **数据库快照备份先行**：在向远程服务器 `172.16.9.28` 部署本策略更新前，必须先执行 SQLite 热备份生成带时间戳的快照文件（如 `stock_ai_backup_YYYYMMDD_HHMMSS.db`），确认可随时无损还原。
2. **严禁测试直连生产库**：所有 `pytest` 自动化测试与本地调试必须使用独立的临时 SQLite 文件或内存数据库隔离运行，严禁连接或写入生产 `stock_ai.db`。
3. **事务与异常回滚**：所有数据库写入与平仓/逻辑卡更新操作均包裹在 `try ... commit ... except ... rollback` 事务块内，保障账户资金、持仓数量与逻辑卡状态的一致性。

---

## 10. 自动化测试与验收标准

### 10.1 新增专项自动化测试矩阵

1. **`tests/test_macro_intel.py`**
   - 验证标题规范化 MD5 去重与相同新闻幂等跳过；
   - 验证五维分类规则与短线噪音过滤准确性；
   - 验证人工录入事件默认 `importance=5` 且在 14 天滚动窗口中被强制置顶；
   - 验证单快讯源异常超时下其余源正常采集，以及 LLM 故障时沿用上期研报的容灾逻辑。
2. **`tests/test_sector_research.py`**
   - 验证 `sector_catalog.json` 格式完整性（标准赛道数量、龙头代码 6 位格式合规与去重）；
   - 验证 `sync_industry_mapping()` 幂等更新 `stock_basic.industry` 且不破坏其他字段；
   - 验证 `evaluate_sectors()` 自动拦截并剔除大模型输出的不在标准词典中的虚构板块名称，以及新旧 `is_active` 切换原子性。
3. **`tests/test_long_term_trader.py`**
   - 验证四步长线漏斗：自动屏蔽 `AVOID` 板块、剔除 ST 与 `< 100 亿元` 小微盘股、剔除亏损股与近 20 日涨幅 `> 35%` 过热股；
   - 验证单板块最多持有 2 支、单票资金上限 `25%` 约束；
   - 验证买入成功后 `position_theses` 逻辑卡同步落库；
   - 验证长线退出四铁律：`-5%` 正常回调不卖出、`+10%` 浮盈不提前止盈、逻辑状态转 `INVALIDATED` 时触发卖出、`-15%` 触发宽幅硬止损、历史最高浮盈超 `+35%` 后自 `peak_price` 回撤 `15%` 且破 `MA60` 时触发移动保护；
   - 验证无逻辑卡的存量 `LEGACY` 持仓识别与平滑处置。
4. **`tests/test_long_term_scheduler_and_api.py`**
   - 验证新调度器不再触发每日高频买卖与每 15 分钟盘中巡检，验证 `15:15` 轻量风控、周日 `20:00` 周度研判与 `importance=5` 重大事件触发逻辑复核；
   - 验证 `GET /api/macro/overview`、`POST /api/macro/refresh`、`POST /api/macro/events/manual`、`GET /api/trading/theses` 接口响应结构、状态码及与既有接口的向后兼容性。

### 10.2 验收交付标准

- 全部新增单元测试与既有 `tests/` 全量测试集在隔离测试库环境下 100% 通过；
- 本地运行 Web 端完成“世界局势采集/人工录入 -> 板块主线生成 -> 长线龙头建仓 -> 逻辑卡展示”全链路验证；
- 按照工程规范同步更新 [`walkthrough.md`](file:///d:/AI/stockAnalasis/walkthrough.md) 并按 Gerrit 提审规范完成代码提审（在用户审批本规格文档并完成后续实施阶段后执行）。
