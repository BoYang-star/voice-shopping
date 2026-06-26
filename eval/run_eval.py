"""本地评测运行器（B2）。跑标注集 → 出 Markdown 指标表。

指标：
  - 意图准确率（确定性，需 key）：跑 intent 节点 vs expected_intent。
  - 该澄清率（确定性）：把 CLARIFY 当二分类，看精确率/召回率（该问时问、不过度问）。
  - 召回相关性（LLM-judge，需 PG）：推荐类用裁判给 Top3 打 0~1 分。
  - 回复合理性（LLM-judge，可选 --reply，需 PG）：跑全图给最终话术打分（仅单轮推荐类）。

跑法：
  $env:PYTHONUTF8=1; $env:PYTHONPATH="."
  python eval/run_eval.py                 # 意图 + 检索（需 key+PG）
  python eval/run_eval.py --reply         # 额外评回复合理性
  python eval/run_eval.py --limit 8       # 只跑前 8 条，快速冒烟

结果同时打印并写入 eval/REPORT.md（可直接贴 README）。
"""
import argparse
import json
import pathlib
from collections import defaultdict

from app.nodes.intent import intent_node
from app.tools.catalog import run_search
from eval.judges import judge_relevance, judge_reply

_HERE = pathlib.Path(__file__).parent


def load_dataset(limit=None, hard=False):
    fname = "dataset_hard.jsonl" if hard else "dataset.jsonl"
    rows = [json.loads(l) for l in (_HERE / fname).open(encoding="utf-8") if l.strip()]
    return rows[:limit] if limit else rows


def _safe_search(c, slots, retries=2):
    """检索带重试；连库失败（PG 抖动/限流）返回 None，让该条降级而非整体崩。"""
    for attempt in range(retries):
        try:
            return run_search(
                category=slots.get("category"), budget=slots.get("budget"),
                scenario=slots.get("scenario"), brand=slots.get("brand"),
                gender=slots.get("gender"), query_text=c["utterance"])
        except Exception as e:
            if attempt + 1 >= retries:
                print(f"[warn] {c['id']} 检索失败（PG/网络），跳过：{type(e).__name__}: {e}")
                return None


def run(judge_reply_too=False, limit=None, hard=False):
    rows = load_dataset(limit, hard)

    intent_ok = 0
    per_intent = defaultdict(lambda: [0, 0])     # expected -> [correct, total]
    cl = {"tp": 0, "fp": 0, "fn": 0, "tn": 0}    # clarify 二分类
    missed = []
    retr_scores, reply_scores = [], []

    for c in rows:
        state = {"utterance": c["utterance"], "history": c.get("history", []), "slots": {}}
        out = intent_node(state)
        pred, slots = out.get("intent"), out.get("slots", {})
        exp = c["expected_intent"]

        ok = pred == exp
        intent_ok += ok
        per_intent[exp][1] += 1
        per_intent[exp][0] += ok
        if not ok:
            missed.append((c["id"], c["utterance"], exp, pred, c.get("trap", "")))

        ec, pc = exp == "CLARIFY_NEEDED", pred == "CLARIFY_NEEDED"
        cl["tp" if ec and pc else "fn" if ec else "fp" if pc else "tn"] += 1

        if c.get("judge_retrieval") and slots.get("category"):
            products = _safe_search(c, slots)
            if products is None:                          # 连库失败 → 记为跳过，不崩
                retr_scores.append((c["id"], None))
            else:
                retr_scores.append((c["id"], judge_relevance(c["need"], products)))

        if judge_reply_too and exp == "PRODUCT_RECOMMENDATION":
            from app.graph.builder import graph
            r = graph.invoke({"utterance": c["utterance"], "user_id": None},
                             {"configurable": {"thread_id": f"eval-{c['id']}"}})
            reply_scores.append((c["id"], judge_reply(c["utterance"], r.get("reply") or "")))

    return _report(rows, intent_ok, per_intent, cl, missed, retr_scores, reply_scores, hard)


def _pct(n, d):
    return f"{100 * n / d:.1f}%" if d else "—"


def _avg(scores):
    vals = [s for _, s in scores if s is not None]
    return sum(vals) / len(vals) if vals else None


def _report(rows, intent_ok, per_intent, cl, missed, retr_scores, reply_scores, hard=False):
    setname = "hard set（对抗/边界）" if hard else "easy set（清晰用例）"
    L = []
    L.append(f"# 本地评测报告 —— {setname}\n")
    L.append(f"样本数：**{len(rows)}**\n")

    L.append("## 总览\n")
    L.append("| 指标 | 数值 |")
    L.append("|---|---|")
    L.append(f"| 意图准确率 | **{_pct(intent_ok, len(rows))}**（{intent_ok}/{len(rows)}）|")
    cl_p = _pct(cl["tp"], cl["tp"] + cl["fp"])
    cl_r = _pct(cl["tp"], cl["tp"] + cl["fn"])
    L.append(f"| 澄清 精确率 / 召回率 | {cl_p} / {cl_r} |")
    ra = _avg(retr_scores)
    L.append(f"| 召回相关性（LLM-judge） | {f'**{ra:.2f}**' if ra is not None else '—'}（{len(retr_scores)} 条）|")
    rp = _avg(reply_scores)
    if reply_scores:
        L.append(f"| 回复合理性（LLM-judge） | {rp:.2f}（{len(reply_scores)} 条）|")

    L.append("\n## 各意图准确率\n")
    L.append("| 意图 | 正确/总数 | 准确率 |")
    L.append("|---|---|---|")
    for it, (ok, tot) in sorted(per_intent.items()):
        L.append(f"| {it} | {ok}/{tot} | {_pct(ok, tot)} |")

    if retr_scores:
        L.append("\n## 召回相关性逐条\n")
        L.append("| 用例 | 分数 |")
        L.append("|---|---|")
        for cid, s in retr_scores:
            L.append(f"| {cid} | {s:.2f} |" if s is not None else f"| {cid} | 跳过(PG/解析失败) |")

    if missed:
        L.append("\n## 意图判错（用于迭代）\n")
        L.append("| 用例 | 输入 | 期望 | 实际 | 陷阱 |")
        L.append("|---|---|---|---|---|")
        for cid, utt, exp, pred, trap in missed:
            L.append(f"| {cid} | {utt} | {exp} | {pred} | {trap} |")

    report = "\n".join(L)
    (_HERE / ("REPORT_hard.md" if hard else "REPORT.md")).write_text(report, encoding="utf-8")
    return report


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--reply", action="store_true", help="额外评回复合理性（跑全图，更慢）")
    ap.add_argument("--hard", action="store_true", help="跑 hard set（对抗/边界用例）")
    ap.add_argument("--limit", type=int, default=None, help="只跑前 N 条")
    args = ap.parse_args()

    print(run(judge_reply_too=args.reply, limit=args.limit, hard=args.hard))
    print(f"\n（已写入 eval/{'REPORT_hard.md' if args.hard else 'REPORT.md'}）")
