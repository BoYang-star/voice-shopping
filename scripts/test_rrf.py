"""③ RRF 融合离线单测：纯逻辑，不连库不联网。
验证两路都靠前的商品被融合到最高，且融合分归一化到 [0,1]。

$env:PYTHONUTF8=1; $env:PYTHONPATH="."; python scripts/test_rrf.py
"""
from app.retrieval.vector_search import _rrf_fuse


def P(i):
    return {"id": i, "name": f"商品{i}", "price": 100, "match_score": 0.0}


def case(name, ok):
    print(f"[{'PASS' if ok else 'FAIL'}] {name}")
    return ok


def main():
    r = []

    # dense:  A B C    lexical: C A D
    dense = [P("A"), P("B"), P("C")]
    lexical = [P("C"), P("A"), P("D")]
    out = _rrf_fuse([dense, lexical], top_k=10)
    order = [it["id"] for it in out]

    # A 两路都靠前 → 第1；C 两路都出现 → 第2；B/D 各只在一路 → 靠后
    r.append(case("两路都靠前的 A 排第1", order[0] == "A"))
    r.append(case("两路都出现的 C 排第2", order[1] == "C"))
    r.append(case("只在单路的 B/D 靠后", set(order[2:]) == {"B", "D"}))

    # 归一化：最高分 = 1.0
    r.append(case("融合分归一化，top=1.0", out[0]["match_score"] == 1.0))
    r.append(case("打了 retrieval=hybrid 标记", out[0]["retrieval"] == "hybrid"))

    # 去重：同 id 不重复
    r.append(case("结果去重（4 个唯一 id）", len(order) == 4))

    # 空输入 → 空
    r.append(case("空输入 → 空", _rrf_fuse([[], []], top_k=5) == []))

    print(f"\n=== 汇总：{sum(r)}/{len(r)} 通过 ===")


if __name__ == "__main__":
    main()
