def finalize_node(state):
    """每轮结束,把'这一轮摘要'追加进history(对应你Java的 TurnSummarizer + memory.append)"""
    summary = f"[{state.get('intent')}] 用户:{state['utterance'][:30]} / 助手:{(state.get('reply') or '')[:40]}"
    return {"history": [summary]}