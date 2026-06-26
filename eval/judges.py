"""自写 LLM-as-judge（B2，纯本地）。用 qwen 当裁判给"召回相关性""回复合理性"打分。

裁判用低温度，只要它吐一个 0~1 的小数；解析做容错（兼容 0~100、带文字）。
不依赖 LangSmith/ragas，全可控——这本身是面试点："评估是我自己搭的，指标可解释"。
"""
import re

from langchain_openai import ChatOpenAI
from langchain_core.messages import SystemMessage, HumanMessage

from app.config import settings

# 裁判模型：主模型 + 温度 0，判得稳
_judge = ChatOpenAI(
    model=settings.llm_main_model,
    api_key=settings.dashscope_api_key,
    base_url=settings.dashscope_base_url,
    temperature=0,
)


def _extract_score(text: str):
    """从裁判输出里抠出 0~1 分数；兼容 '0.8'、'85'、'评分：0.9' 等。失败返回 None。"""
    m = re.search(r"\d+(?:\.\d+)?", text or "")
    if not m:
        return None
    v = float(m.group(0))
    if v > 1:                       # 容忍 0~100 制
        v = v / 100.0
    return max(0.0, min(1.0, v))


def judge_relevance(need: str, products: list) -> float | None:
    """给"用户需求 vs 系统 Top 商品"的整体相关性打分（0~1）。"""
    if not products:
        return 0.0
    items = "\n".join(
        f"- {p.get('name')} ¥{p.get('price')} {p.get('brand', '')}".rstrip()
        for p in products
    )
    sys = ("你是推荐质量评测员。根据用户需求和系统给出的 Top 商品，判断这批商品整体有多贴合需求。"
           "只输出一个 0 到 1 之间的小数：1=完全贴合，0=完全跑偏。不要任何解释。")
    user = f"用户需求：{need}\n\n系统推荐：\n{items}\n\n相关性评分(0~1)："
    resp = _judge.invoke([SystemMessage(content=sys), HumanMessage(content=user)])
    return _extract_score(resp.content)


def judge_reply(utterance: str, reply: str) -> float | None:
    """给"助手回复是否合理回应了用户"打分（0~1）。"""
    if not reply:
        return 0.0
    sys = ("你是对话质量评测员。判断助手的回复是否合理、得体地回应了用户。"
           "只输出一个 0 到 1 之间的小数，不要任何解释。")
    user = f"用户：{utterance}\n助手：{reply}\n\n合理性评分(0~1)："
    resp = _judge.invoke([SystemMessage(content=sys), HumanMessage(content=user)])
    return _extract_score(resp.content)
