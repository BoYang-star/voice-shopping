from langchain_openai import OpenAIEmbeddings
from app.config import settings

_embeddings = OpenAIEmbeddings(
    model=settings.embedding_model,           # text-embedding-v3
    api_key=settings.dashscope_api_key,
    base_url=settings.dashscope_base_url,
    check_embedding_ctx_length=False,         # 关掉tiktoken分块,直接发原文(中文友好)
)


def embed(text: str) -> list[float]:
    """文本 → 1024维向量(和库里的embedding同一个模型,才能比距离)"""
    return _embeddings.embed_query(text)