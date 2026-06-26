"""多智能体点评团（A2）。对标 Java `PerspectiveHubService` + AgentScope `MsgHub`。

三个 persona —— 价格顾问 / 专业跑者 / 入门买家 —— 围绕推荐的 Top 商品依次发言，
每人能看到前面角色已发表的观点（可附和/反驳），形成"讨论感"。汇总成 digest，
拼进 emotion 节点的上下文，让最终话术带上多视角点评（对齐 Java contextForEmotion）。

设计取舍（面试可讲）：
  - **顺序讨论而非并行**：prompt 里写了"看到其他角色已发言可以附和或反驳"，并行各说各的
    就没有协作感。这里让 digest 逐人累积、后说的能看到先说的 —— 这才是真正的"多智能体协作"，
    也最贴近 Java MsgHub 的 auto-broadcast。代价是 3 次串行 LLM（约 +1.5s），但本功能
    **默认关闭、仅 demo 开**，延迟不影响常规链路。
  - **默认关闭 + 失败降级空 digest**：对齐 Java 的 `perspective.enabled` 开关与 try/catch 降级，
    点评团挂了也不影响主推荐流程。
  - 节点保持**同步**：与现有 sync 节点一致，sync(`/chat`) 和 async(`/ws`,`astream`) 两条路都能跑；
    全链路异步留到 Phase C。
"""
import logging
import pathlib

from langchain_core.messages import SystemMessage, HumanMessage

from app.config import settings
from app.llm.clients import light_llm

log = logging.getLogger(__name__)

_PROMPT_DIR = pathlib.Path(__file__).parents[1] / "prompts"

# (展示名, prompt 文件)。顺序即发言顺序：先价格、再专业、最后入门买家收口。
_PERSONAS = [
    ("价格顾问", "perspective_price.txt"),
    ("专业跑者", "perspective_pro.txt"),
    ("入门买家", "perspective_beginner.txt"),
]

# 点评观点短、要点评不要发散，轻量模型足够（也更省更快）
_llm = light_llm()


def _render_items(products: list) -> str:
    lines = []
    for p in products:
        brand = p.get("brand") or ""
        lines.append(f"- {p.get('name')} / ¥{p.get('price')} / {brand}".rstrip(" /"))
    return "\n".join(lines)


def perspective_node(state: dict) -> dict:
    """三 persona 顺序点评 → 汇总 digest。关闭/无商品/异常时返回空 digest。"""
    if not settings.perspective_enabled:
        return {"perspective_digest": ""}

    products = state.get("products") or []
    if not products:
        return {"perspective_digest": ""}

    items_text = _render_items(products)
    utterance = state.get("utterance", "")
    transcript: list[str] = []   # 逐人累积，后说的能看到先说的

    try:
        for name, prompt_file in _PERSONAS:
            sys = (_PROMPT_DIR / prompt_file).read_text(encoding="utf-8")
            prior = "\n".join(transcript) if transcript else "（你是第一个发言的，先开个头）"
            user = (
                f"用户原话：{utterance}\n\n"
                f"待点评的 Top 商品：\n{items_text}\n\n"
                f"其他角色已发言：\n{prior}\n\n"
                f"请发表你的观点，30 字以内。"
            )
            resp = _llm.invoke([SystemMessage(content=sys), HumanMessage(content=user)])
            transcript.append(f"{name}：{resp.content.strip()}")

        digest = "\n".join(transcript)
        log.info("[perspective] 点评团完成，%d 人发言", len(transcript))
        return {"perspective_digest": digest}
    except Exception as e:
        log.warning("[perspective] 点评团失败，降级空 digest：%s", e)
        return {"perspective_digest": ""}
