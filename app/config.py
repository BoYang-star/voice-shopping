from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    dashscope_api_key: str
    dashscope_base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    llm_main_model: str = "qwen-plus"
    llm_light_model: str = "qwen-turbo"
    embedding_model: str = "text-embedding-v3"

    # TTS（对齐 Java：cosyvoice-v1 / longwan / PCM16k）
    tts_model: str = "cosyvoice-v1"
    tts_voice: str = "longwan"
    tts_backend: str = "stub"          # "stub"=桩（离线）｜"dashscope"=真合成
    tts_stub_delay: float = 0.0        # 桩每帧延迟(秒)：>0 可模拟合成耗时，用于测 barge-in

    # ASR 语音输入（模块B，对齐 TTS 配置风格）：paraformer 流式识别，VAD 自动断句
    asr_backend: str = "stub"          # "stub"=桩（离线，文本回显）｜"dashscope"=真识别
    asr_model: str = "paraformer-realtime-v2"
    asr_sample_rate: int = 16000       # 与 TTS 出帧一致：PCM 16k 单声道 16bit
    asr_format: str = "pcm"
    asr_flush_silence_ms: int = 800    # 静音超时兜底：某帧后这么久没新音频 → 主动断句 flush

    # 多智能体点评团（A2，对齐 Java perspective.enabled）：默认关，仅 demo 时开
    perspective_enabled: bool = False

    # C1 延迟优化：推荐确定性快路。意图已分出推荐/对比 → 直接定工具，跳过"工具决策"那次 LLM。
    # 默认开（省一次 turbo 调用 ~300-500ms+token）；设 false 切回"模型自主选工具"的 agent 路。
    recommend_fastpath: bool = True

    pg_host: str
    pg_port: int = 5432
    pg_db: str
    pg_user: str
    pg_password: str

    # ===== 商家隔离·认证与 fail-closed（Phase E E1/E2，默认关=兼容现有 eval/测试）=====
    # 强制鉴权：True 时握手必须带合法登录 token（auth_session 会话），否则拒连（WS 1008 / HTTP 401）。
    # 此时商家身份只来自会话（员工锁定本店；消费者按进的店铺），前端改 URL 改不了员工归属（防越权）。
    auth_required: bool = False
    # fail-closed：True 时检索/下单**缺作用域（scope=None）就报错**而非静默看全库。
    # 注意：显式「平台级」作用域仍放行——只拦"作用域丢失"这种 bug，不拦合法平台会话。
    scope_strict: bool = False
    # 登录会话有效期（秒）。注销可主动失效（auth_session.revoked），无需等过期。
    token_ttl_seconds: int = 86400


settings = Settings()