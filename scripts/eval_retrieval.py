"""比較各種搜尋方式在題庫(eval/dev.jsonl 或 test.jsonl)文件題上的命中率。只用有 match 欄位的題目。

命中的定義:回傳的段落裡,有一段(去掉多餘空白後)符合題目的 match 正規表示式。
- hit@k:前 k 段內有命中的題數
- MRR:第一個命中段落名次的倒數取平均(第 1 名 = 1,第 2 名 = 0.5,沒命中 = 0)

分兩種情況跑:指定 etf(工具會這樣用)與不指定(三份文件格式幾乎一樣,看會不會找錯文件)。

用法:uv run python scripts/eval_retrieval.py [--set test]
需要:docker compose up -d、Ollama 在跑、已建好索引。
"""

import json
import re
from pathlib import Path

import ollama

from market_agent import rag

ROOT = Path(__file__).resolve().parent.parent
MODES = rag.MODES
K = 5


def first_hit(results: list[dict], etf: str, pattern: re.Pattern) -> int | None:
    for r in results:
        # 模型看到的是標題路徑 + 內文,所以兩者一起比對
        if r["etf"] == etf and pattern.search(re.sub(r"\s+", " ", f"{r['section']}\n{r['content']}")):
            return r["rank"]
    return None


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--set", default="dev", choices=["dev", "test", "test2", "test3", "test4"])
    rows = [json.loads(line) for line in open(ROOT / "eval" / f"{parser.parse_args().set}.jsonl", encoding="utf-8")]
    questions = [q for q in rows if "match" in q]
    conn, client = rag.connect(), ollama.Client()
    detail = {}
    print(f"題數 {len(questions)},每題取前 {K} 段\n")
    print("| 指定 ETF | 方式 | hit@1 | hit@3 | hit@5 | MRR |")
    print("|---|---|---|---|---|---|")
    for use_etf in (True, False):
        for mode in MODES:
            ranks = []
            for q in questions:
                results = rag.search(conn, q["question"], q["etf"] if use_etf else None, K, mode, client)
                ranks.append(first_hit(results, q["etf"], re.compile(q["match"])))
            detail[(use_etf, mode)] = ranks
            hit = lambda k: sum(1 for r in ranks if r and r <= k)
            mrr = sum(1 / r for r in ranks if r) / len(ranks)
            print(f"| {'是' if use_etf else '否'} | {mode} | {hit(1)} | {hit(3)} | {hit(5)} | {mrr:.2f} |")

    print("\n各題第一個命中的名次(- 表示前 5 段都沒有):\n")
    cols = [(u, m) for u in (True, False) for m in MODES]
    print("| # | 類型 | 問題 | " + " | ".join(f"{m}{'' if u else '(不指定)'}" for u, m in cols) + " |")
    print("|---|---|---|" + "---|" * len(cols))
    for i, q in enumerate(questions):
        cells = [str(detail[c][i] or "-") for c in cols]
        print(f"| {q['id']} | {q.get('retrieval_type', q['kind'])} | {q['question']} | " + " | ".join(cells) + " |")


if __name__ == "__main__":
    main()
