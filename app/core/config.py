#这个包是为了接下来的settings能直接从.env类型的文本文件读取配置
from pydantic_settings import BaseSettings,SettingsConfigDict
from pathlib import Path
#为了给应用增加一项必填的数据库连接配置

from typing import Self

from pydantic import AnyHttpUrl, Field, SecretStr, model_validator

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
class Settings(BaseSettings):
    app_name: str = "Custom Service Agent"
    debug: bool = True

    #数据库连接地址
    database_url: str = Field(min_length=1) #Field 规定最小字段长度为1
    # 本地开发共用根目录 .env。OMS 和库存分别使用自己的数据库连接。
    oms_database_url: SecretStr | None = Field(default=None, min_length=1)
    inventory_database_url: SecretStr | None = Field(default=None, min_length=1)
    # 项目根目录的 .env 也包含独立进程的配置，由各进程读取各自字段。
    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )
  #SettingsConfigDict 是 pydantic-settings 提供的带类型提示的字典类型
    #等价于model_config = {"env_file"=ENV_FILE,"env_file_encoding"="utf=8"}

####################################
    api_prefix: str = "/api/v1"
####################################
    
    llm_base_url: str = "https://api.deepseek.com"
    chat_model: str = "deepseek-flash"
    llm_api_key: str|None = None
    llm_temperature: float = 0.7
    agent_intent_use_llm: bool = True
    
    knowledge_index_max_retries: int = 3
    knowledge_index_retry_base_seconds: float = 1.0
    
    dashscope_api_key: str | None = None
    embedding_model: str = "text-embedding-v4"
    embedding_dimensions: int = 1024
    
    milvus_host: str = "127.0.0.1"
    milvus_port: int = 19530
    milvus_collection: str = "knowledge_chunks"
    
    rag_rerank_enabled: bool = False #重排
    rerank_model: str = "qwen3-vl-rerank"
    dashscope_rerank_url: str = (
        "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"
    ) #接口地址
    rag_retrieval_mode: str = "vector"
    hybrid_vector_weight: float = 0.7
    rag_retrieval_top_n: int = 20

    
    elasticsearch_url: str = "http://127.0.0.1:9200"
    elasticsearch_username: str | None = None
    elasticsearch_password: str | None = None
    elasticsearch_index: str = "knowledge_chunks"
    elasticsearch_analyzer: str = "standard" #建索引时使用的文本分析器名称
    
    #假设运营手里有一份相关的政策 PDF，想把第 1 到 3 页导入知识库
    mineru_api_key: str | None = None
    mineru_base_url: str = "https://mineru.net/api/v4"
    mineru_model_version: str = "vlm" #调用的是 MinerU 官方 API 提供的 vlm 解析模型
    mineru_language: str = "ch"
    mineru_enable_formula: bool = True
    mineru_enable_table: bool = True
    mineru_is_ocr: bool = False
    
    
    # 默认关闭 OMS 与库存集成，启动旧流程时可以省略外部系统配置。
    fulfillment_enabled: bool = False

    # 分开配置两个上游地址，便于本地使用不同前缀，联调时连接各自的服务。
    oms_base_url: AnyHttpUrl | None = None
    inventory_base_url: AnyHttpUrl | None = None

    # 首版用一个明确的仓库核实库存，真实仓库选路由后续业务补齐。
    inventory_warehouse_id: str | None = Field(default=None, min_length=1)

    # 分别限制两个上游的 HTTP 等待和连接数，便于处理各自的负载。
    oms_timeout_seconds: float = Field(default=3.0, gt=0, allow_inf_nan=False)
    inventory_timeout_seconds: float = Field(default=3.0, gt=0, allow_inf_nan=False)
    oms_max_connections: int = Field(default=10, ge=1)
    inventory_max_connections: int = Field(default=10, ge=1)

    # 在单个字段完成校验后，检查启用集成所需的配置是否齐全。
    @model_validator(mode="after")
    def validate_fulfillment_settings(self) -> Self:
        # 集成关闭时，允许省略 OMS 和库存配置。
        if not self.fulfillment_enabled:
            return self

        # 启用时必须提供两套上游地址，否则后续无法创建对应的客户端。
        if self.oms_base_url is None or self.inventory_base_url is None:
            raise ValueError(
                "OMS and inventory base URLs are required when fulfillment is enabled"
            )

        # 首版必须能确定要查哪个仓库。全空白的仓库编号也视为缺失。
        if not self.inventory_warehouse_id or not self.inventory_warehouse_id.strip():
            raise ValueError(
                "Inventory warehouse ID is required when fulfillment is enabled"
            )

        # 校验成功后返回当前 Settings 实例，供应用启动阶段使用。
        return self
    
    
"""执行 settings = Settings() 时，`.env` 的配置就被读入了"""
settings = Settings()















