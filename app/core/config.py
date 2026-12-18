# -*- coding: utf-8 -*-
"""系统全局配置与路径管理模块

定义应用程序运行时的核心配置、文件存储路径、默认模型参数与网络策略。
遵循本地优先与跨平台规范，确保数据文件安全存储于操作系统标准用户目录。
"""

import os
import sys
import shutil
import logging
from pathlib import Path
from typing import Dict, Any, List
from platformdirs import user_data_dir, user_cache_dir, user_log_dir
from pydantic import BaseModel, Field

APP_NAME = "StockAI"
APP_AUTHOR = "StockAI_Team"
APP_VERSION = "1.2.0"

class LLMProviderConfig(BaseModel):
    """大模型服务商配置实体"""
    name: str = Field(description="服务商显示名称")
    provider_type: str = Field(default="openai", description="协议类型，默认兼容 OpenAI 规范")
    base_url: str = Field(description="API 基础接入地址")
    model_name: str = Field(description="默认调用的模型标识")
    api_key: str = Field(default="", description="用户配置的 API Key")
    temperature: float = Field(default=0.3, description="采样温度，股票分析倾向客观严谨")
    max_tokens: int = Field(default=2000, description="单次最大生成 Token 数")

class AppConfig:
    """应用程序核心全局单例配置管理"""

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super(AppConfig, cls).__new__(cls)
            cls._instance._init_paths()
            cls._instance._init_defaults()
            cls._instance._setup_logging()
            cls._instance.load_settings()
        return cls._instance

    def _get_app_base_dir(self) -> Path:
        """获取应用程序基准运行目录
        
        - 运行打包可执行程序 (Frozen exe) 时：返回 exe 文件所在目录
        - 源码开发环境下：返回工程根目录
        """
        if getattr(sys, "frozen", False):
            return Path(sys.executable).resolve().parent
        else:
            return Path(__file__).resolve().parent.parent.parent

    def _init_paths(self):
        """初始化跨平台路径，自动建立所需目录"""
        # 应用程序基准根目录 (源码根目录 或 exe 所在目录)
        self.app_base_dir = self._get_app_base_dir()

        # 数据根目录 (保留标准用户目录作为通用缓存与备用)
        self.data_dir = Path(user_data_dir(appname=APP_NAME, appauthor=APP_AUTHOR))
        self.data_dir.mkdir(parents=True, exist_ok=True)

        # 缓存目录
        self.cache_dir = Path(user_cache_dir(appname=APP_NAME, appauthor=APP_AUTHOR))
        self.cache_dir.mkdir(parents=True, exist_ok=True)

        # 日志目录
        self.log_dir = Path(user_log_dir(appname=APP_NAME, appauthor=APP_AUTHOR))
        self.log_dir.mkdir(parents=True, exist_ok=True)

        # 数据库路径：开发环境链接到项目根目录，打包运行时链接到 exe 文件所在目录
        self.db_path = self.app_base_dir / "stock_ai.db"

        # 若在打包 exe 运行环境中且 exe 同级目录尚无数据库文件，尝试从打包资源目录中自动释放预置库
        if getattr(sys, "frozen", False) and not self.db_path.exists():
            bundle_dir = Path(getattr(sys, "_MEIPASS", self.app_base_dir))
            bundled_db = bundle_dir / "stock_ai.db"
            if bundled_db.exists():
                try:
                    shutil.copy2(bundled_db, self.db_path)
                except Exception:
                    pass

        # 配置文件与日志文件路径
        self.config_json_path = self.data_dir / "settings.json"
        self.log_file_path = self.log_dir / "stock_ai.log"

    def _init_defaults(self):
        """初始化默认参数配置"""
        # 预设大模型提供商
        self.default_providers: Dict[str, LLMProviderConfig] = {
            "DeepSeek": LLMProviderConfig(
                name="DeepSeek",
                base_url="https://api.deepseek.com/v1",
                model_name="deepseek-chat",
            ),
            "Qwen (通义千问)": LLMProviderConfig(
                name="Qwen (通义千问)",
                base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
                model_name="qwen-plus",
            ),
            "Kimi (Moonshot)": LLMProviderConfig(
                name="Kimi (Moonshot)",
                base_url="https://api.moonshot.cn/v1",
                model_name="moonshot-v1-8k",
            ),
            "Zhipu (智谱 GLM)": LLMProviderConfig(
                name="Zhipu (智谱 GLM)",
                base_url="https://open.bigmodel.cn/api/paas/v4",
                model_name="glm-4-flash",
            ),
            "Ollama (本地模型)": LLMProviderConfig(
                name="Ollama (本地模型)",
                base_url="http://localhost:11434/v1",
                model_name="qwen2.5:7b",
            ),
            "OpenAI 兼容自定义": LLMProviderConfig(
                name="OpenAI 兼容自定义",
                base_url="https://api.openai.com/v1",
                model_name="gpt-4o-mini",
            ),
        }
        self.current_provider_name = "DeepSeek"
        self.cache_expiry_hours = 4  # 日线/基础行情缓存过期时长（小时）
        self.request_timeout_seconds = 10  # 数据网络请求超时时长（秒）
        self.llm_timeout_seconds = 120  # 大模型推理专用超时时长（秒，预留长提示词与私有部署响应窗口）
        self.max_retry_times = 3  # 网络失败最大重试次数

        # 长线宏观驱动托管策略配置
        self.macro_search_provider = os.getenv("STOCKAI_MACRO_SEARCH_PROVIDER", "none")
        self.macro_search_api_key = os.getenv("STOCKAI_MACRO_SEARCH_API_KEY", "")
        self.long_term_stop_loss_pct = -15.0
        self.long_term_trailing_activation_pct = 35.0
        self.long_term_trailing_drawdown_pct = 15.0
        self.long_term_max_positions = 5
        self.long_term_max_per_sector = 2
        self.long_term_max_single_weight = 0.25

    def _setup_logging(self):
        """配置应用程序全局日志记录"""
        logger = logging.getLogger("StockAI")
        logger.setLevel(logging.INFO)
        logger.propagate = False

        if not logger.handlers:
            # 文件日志
            file_handler = logging.FileHandler(self.log_file_path, encoding="utf-8")
            file_formatter = logging.Formatter(
                "[%(asctime)s] [%(levelname)s] [%(filename)s:%(lineno)d] %(message)s"
            )
            file_handler.setFormatter(file_formatter)
            logger.addHandler(file_handler)

            # 控制台输出
            console_handler = logging.StreamHandler()
            console_formatter = logging.Formatter(
                "[%(asctime)s] [%(levelname)s] %(message)s", datefmt="%H:%M:%S"
            )
            console_handler.setFormatter(console_formatter)
            logger.addHandler(console_handler)

        self.logger = logger
        self.logger.info("StockAI 全局配置初始化完成。数据存储路径: %s", self.data_dir)

    def load_settings(self):
        """从本地 settings.json 文件加载用户持久化配置"""
        import json
        if not self.config_json_path.exists():
            return
        try:
            with open(self.config_json_path, "r", encoding="utf-8") as f:
                data = json.load(f)

            saved_provider = data.get("current_provider_name")
            if saved_provider and saved_provider in self.default_providers:
                self.current_provider_name = saved_provider

            providers_data = data.get("providers", {})
            for p_name, p_conf in providers_data.items():
                if p_name in self.default_providers:
                    if "base_url" in p_conf and p_conf["base_url"]:
                        self.default_providers[p_name].base_url = p_conf["base_url"]
                    if "model_name" in p_conf and p_conf["model_name"]:
                        self.default_providers[p_name].model_name = p_conf["model_name"]

            if "cache_expiry_hours" in data:
                self.cache_expiry_hours = data["cache_expiry_hours"]

            # 仅在未通过环境变量强制指定时，从本地配置读取搜索服务商（API Key 不落盘）
            if not os.getenv("STOCKAI_MACRO_SEARCH_PROVIDER") and data.get("macro_search_provider"):
                self.macro_search_provider = str(data["macro_search_provider"]).strip() or "none"

            self.logger.info("已成功装载本地持久化配置 settings.json，当前服务商: %s", self.current_provider_name)
        except Exception as e:
            self.logger.warning("读取本地 settings.json 失败: %s", str(e))

    def save_settings(self) -> bool:
        """将当前用户配置与活跃模型选择持久化写入 settings.json"""
        import json
        try:
            providers_dump = {}
            for p_name, p_conf in self.default_providers.items():
                providers_dump[p_name] = {
                    "base_url": p_conf.base_url,
                    "model_name": p_conf.model_name,
                }
            data = {
                "current_provider_name": self.current_provider_name,
                "cache_expiry_hours": self.cache_expiry_hours,
                "macro_search_provider": self.macro_search_provider,
                "providers": providers_dump,
            }
            with open(self.config_json_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            self.logger.info("用户配置已成功持久化至: %s (当前服务商: %s)", self.config_json_path, self.current_provider_name)
            return True
        except Exception as e:
            self.logger.error("保存本地 settings.json 失败: %s", str(e))
            return False

# 全局配置单例导出
config = AppConfig()
logger = config.logger
