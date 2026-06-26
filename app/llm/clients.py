"""LLM 客户端工厂（Phase C / C3：加重试 + 超时 + 模型降级）。

  - **超时 + 重试**：在 ChatOpenAI 构造层设 `timeout` + `max_retries`，瞬时错误（限流/网络抖动）
    自动重试。这样**所有调用方**（意图/情感/工具决策/点评）都自动获益，且返回类型仍是
    ChatOpenAI → `bind_tools` 等方法不受影响。
  - **模型降级**：`resilient_main()` = 主模型 + `with_fallbacks([轻量模型])`，主模型整体不可用时
    降级到轻量模型（话术质量下降但不中断）。A1-1 已验证轻量模型也支持 function-calling。
"""
from langchain_openai import ChatOpenAI
from langchain_core.runnables import Runnable

from app.config import settings

_TIMEOUT = 30      # 单次请求超时（秒）
_RETRIES = 2       # 瞬时错误重试次数（OpenAI 客户端内置指数退避）


def light_llm() -> ChatOpenAI:
    """轻量模型:意图/澄清(对应 qwen-turbo)"""
    return ChatOpenAI(
        model=settings.llm_light_model,
        api_key=settings.dashscope_api_key,
        base_url=settings.dashscope_base_url,
        temperature=0,
        timeout=_TIMEOUT,
        max_retries=_RETRIES,
    )


def main_llm() -> ChatOpenAI:
    """主模型:推荐/情感(对应 qwen-plus)"""
    return ChatOpenAI(
        model=settings.llm_main_model,
        api_key=settings.dashscope_api_key,
        base_url=settings.dashscope_base_url,
        temperature=0.7,
        streaming=True,          # ← 让模型内部流式,messages模式才能捕获token
        timeout=_TIMEOUT,
        max_retries=_RETRIES,
    )


def resilient_main() -> Runnable:
    """主模型 + 主模型整体挂掉时降级轻量模型（对标双模型容错）。
    重试已在各自构造层；这里再叠一层"换模型"的兜底。

    ⚠️ **只用于非流式调用**。实测：把它套在 emotion 等流式节点上，``with_fallbacks`` 会让
    LangGraph 的 ``messages`` 流模式丢掉 ``langgraph_node`` 元数据，逐句字幕退化成"整段一次吐"。
    流式节点请直接用 ``main_llm()``（已含 retry+timeout），不要套这层。"""
    return main_llm().with_fallbacks([light_llm()])
