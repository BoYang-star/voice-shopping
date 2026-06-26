"""C1 验证：连接池复用 + 健康检查。需 PG。

$env:PYTHONUTF8=1; $env:PYTHONPATH="."; python scripts/test_pool.py

关键看：跑 8 次查询后，requests_num≈8（处理了 8 次借用），但 connections_num 远小于 8
（连接被复用，不是每次新建）——这就证明池在工作。
"""
from app.db.pool import get_conn, pool_stats


def main():
    for _ in range(8):
        with get_conn() as conn:
            conn.execute("SELECT 1").fetchone()

    s = pool_stats()
    print("8 次查询后连接池统计：")
    for k in ("pool_size", "pool_available", "requests_num", "connections_num"):
        if k in s:
            print(f"  {k} = {s[k]}")

    reqs = s.get("requests_num", 0)
    conns = s.get("connections_num", 0)
    print(f"\n判定：requests_num={reqs}（≈8 即正常）；connections_num={conns}"
          f"（远小于 8 = 连接复用成功，没每次新建）。")


if __name__ == "__main__":
    main()
