"""端到端評測:讓模型實際回答 eval/retrieval.jsonl 的題目,自動比對答案。

和 eval_retrieval.py 的差別:那支只測「搜尋找不找得到」,用的是原始問句;
這支測整條流程 —— 模型要選對工具、自己改寫查詢、讀懂段落、照實回答並註明頁碼。

自動判定(寬鬆,只當初篩,最後要人工看過):
- 有呼叫 search_prospectus
- 回答符合 answer_match(答案關鍵值)
- 回答有寫「第 N 頁」

用法:uv run python scripts/eval_answers.py [--model qwen3:8b] [--mode vector] [-k 3]
需要:docker compose up -d、Ollama 在跑、已建好索引。結果另存 logs/eval-answers-<model>.jsonl。
"""

import argparse
import asyncio
import json
import os
import re
import sys
from pathlib import Path

import ollama
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from market_agent.ask import OLLAMA_URL, answer, to_ollama_tools

ROOT = Path(__file__).resolve().parent.parent


def grade(q: dict, record: dict) -> dict:
    text = record["answer"] or ""
    return {
        "used_tool": any(c["name"] == "search_prospectus" for c in record["tool_calls"]),
        "correct": bool(re.search(q["answer_match"], text, re.S)),  # re.S:答案可能跨行
        "cites_page": bool(re.search(r"第\s*\d+\s*頁|p\.\s*\d+", text)),
    }


async def run(model: str, mode: str, k: int) -> None:
    questions = [json.loads(line) for line in open(ROOT / "eval" / "retrieval.jsonl", encoding="utf-8")]
    params = StdioServerParameters(command=sys.executable, args=["-m", "market_agent.server"],
                                   env={**os.environ, "RAG_MODE": mode, "RAG_K": str(k)})
    client = ollama.Client(host=OLLAMA_URL)
    out_path = ROOT / "logs" / f"eval-answers-{model.replace(':', '_')}-{mode}-k{k}.jsonl"
    out_path.parent.mkdir(exist_ok=True)
    results = []
    async with stdio_client(params, errlog=open(os.devnull, "w")) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = to_ollama_tools((await session.list_tools()).tools)
            for q in questions:
                record = await answer(session, client, model, tools, q["question"], verbose=False)
                g = grade(q, record)
                results.append((q, record, g))
                print(f"#{q['id']} {'✓' if g['correct'] else '✗'} {record['seconds']}s {q['question']}", flush=True)
    with open(out_path, "w", encoding="utf-8") as f:
        for q, record, g in results:
            f.write(json.dumps({"id": q["id"], **g, **record}, ensure_ascii=False) + "\n")

    n = len(results)
    count = lambda key: sum(g[key] for _, _, g in results)
    seconds = sorted(r["seconds"] for _, r, _ in results)
    print(f"\n模型 {model},搜尋 {mode},{k} 段;每題秒數中位數 {seconds[n // 2]}")
    print(f"模型 {model}:答對 {count('correct')}/{n},有查文件 {count('used_tool')}/{n},註明頁碼 {count('cites_page')}/{n}")
    print(f"詳細紀錄:{out_path.relative_to(ROOT)}\n")
    print("| # | 問題 | 查詢字串 | 自動判定 | 回答(節錄) |")
    print("|---|---|---|---|---|")
    for q, record, g in results:
        queries = "、".join(c["args"].get("query", "") for c in record["tool_calls"] if c["name"] == "search_prospectus")
        mark = "✓" if g["correct"] else "✗"
        mark += "" if g["used_tool"] else "(沒查)"
        mark += "" if g["cites_page"] or not g["correct"] else "(沒寫頁碼)"
        snippet = (record["answer"] or record["stopped"] or "").replace("\n", " ").replace("|", "/")[:80]
        print(f"| {q['id']} | {q['question']} | {queries or '-'} | {mark} | {snippet} |")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="qwen3:8b")
    parser.add_argument("--mode", default="hybrid_bm25", choices=["keyword", "bm25", "vector", "hybrid", "hybrid_bm25"])
    parser.add_argument("-k", type=int, default=5)
    args = parser.parse_args()
    asyncio.run(run(args.model, args.mode, args.k))


if __name__ == "__main__":
    main()
