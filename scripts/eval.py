"""v2 評測:跑一個題庫(dev 或 test),把每題分成四類,並和之前的結果比較。

題庫:
- eval/dev.jsonl  開發集 25 題(v0 籌碼 10 題 + v1 文件 15 題)。調整程式時看的就是這些題目。
- eval/test.jsonl 測試集 24 題,2026-12-10 寫好後凍結。**不拿來調整**,只在版本定案後跑,
  用來檢查開發集的進步是不是過擬合。

分類(依題目的 expect):
- expect=answer:
    correct  回答符合 answer_match
    abstain  沒有答案,但有說「沒找到 / 不支援 / 查無資料」→ 不知道,安全
    wrong    沒對上答案、也沒說不知道 → 答錯,而且講得很肯定(最危險)
- expect=abstain(題目本來就沒有答案):
    correct  有說不知道 / 不支援
    wrong    硬給了答案

自動判定只是初篩:answer_match 只檢查關鍵值,細節(例如年份)寫錯不會被抓到,定案前要人工看過。

用法:
    uv run python scripts/eval.py --set dev --label v1.1          # 跑並存成 eval/results/dev-v1.1.json
    uv run python scripts/eval.py --set dev --label v1.2 --baseline v1.1   # 另外列出和 v1.1 不同的題目
需要:docker compose up -d、Ollama(qwen3:8b、bge-m3)。逐題完整紀錄存在 logs/(不進 git)。
"""

import argparse
import asyncio
import datetime as dt
import json
import os
import sys
from pathlib import Path

import ollama
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from market_agent.ask import OLLAMA_URL, answer, to_ollama_tools
from market_agent.grading import grade

ROOT = Path(__file__).resolve().parent.parent
CATEGORIES = ["correct", "abstain", "wrong"]
LABELS = {"correct": "答對", "abstain": "不知道", "wrong": "答錯"}


def summarize(results: list[dict]) -> dict:
    out = {"total": len(results)}
    for c in CATEGORIES:
        out[c] = sum(r["category"] == c for r in results)
    by_kind: dict[str, dict] = {}
    for r in results:
        k = by_kind.setdefault(r["kind"], {"total": 0, **{c: 0 for c in CATEGORIES}})
        k["total"] += 1
        k[r["category"]] += 1
    out["by_kind"] = by_kind
    seconds = sorted(r["seconds"] for r in results)
    out["median_seconds"] = seconds[len(seconds) // 2] if seconds else None
    return out


async def run_questions(questions: list[dict], model: str, mode: str, k: int) -> list[dict]:
    params = StdioServerParameters(command=sys.executable, args=["-m", "market_agent.server"],
                                   env={**os.environ, "RAG_MODE": mode, "RAG_K": str(k)})
    client = ollama.Client(host=OLLAMA_URL)
    results = []
    async with stdio_client(params, errlog=open(os.devnull, "w")) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = to_ollama_tools((await session.list_tools()).tools)
            for q in questions:
                record = await answer(session, client, model, tools, q["question"], verbose=False)
                text = record["answer"] or ""
                category = grade(q, text)
                results.append({"id": q["id"], "kind": q["kind"], "question": q["question"], "category": category,
                                "answer": text, "tools": [c["name"] for c in record["tool_calls"]],
                                "seconds": record["seconds"], "record": record})
                print(f"{q['id']} {LABELS[category]} {record['seconds']}s {q['question']}", flush=True)
    return results


def print_report(set_name: str, label: str, config: dict, summary: dict, results: list[dict],
                 baseline: dict | None) -> None:
    n = summary["total"]
    print(f"\n## {set_name} / {label}({config['model']},{config['mode']},{config['k']} 段)\n")
    print(f"答對 {summary['correct']}/{n},不知道 {summary['abstain']},**答錯 {summary['wrong']}**,"
          f"每題中位數 {summary['median_seconds']} 秒\n")
    print("| 類型 | 題數 | 答對 | 不知道 | 答錯 |\n|---|---|---|---|---|")
    for kind, s in sorted(summary["by_kind"].items()):
        print(f"| {kind} | {s['total']} | {s['correct']} | {s['abstain']} | {s['wrong']} |")
    print("\n| # | 問題 | 工具 | 判定 | 回答(節錄) |\n|---|---|---|---|---|")
    for r in results:
        snippet = r["answer"].replace("\n", " ").replace("|", "/")[:70]
        print(f"| {r['id']} | {r['question']} | {','.join(r['tools']) or '-'} | {LABELS[r['category']]} | {snippet} |")
    if baseline:
        old = {r["id"]: r["category"] for r in baseline["results"]}
        changed = [(r["id"], old.get(r["id"]), r["category"]) for r in results if old.get(r["id"]) != r["category"]]
        print(f"\n### 和 {baseline['label']} 比較:{len(changed)} 題結果不同\n")
        rank = {"wrong": 0, "abstain": 1, "correct": 2}
        for id_, before, after in changed:
            arrow = "新題" if before is None else ("變好" if rank[after] > rank[before] else "變差")
            print(f"- {id_}:{LABELS.get(before, '新題')} → {LABELS[after]}({arrow})")


def main() -> None:
    parser = argparse.ArgumentParser(description="v2 評測")
    parser.add_argument("--set", default="dev", choices=["dev", "test", "test2", "test3", "test4"])
    parser.add_argument("--label", required=True, help="這次結果的名字,例如 v1.1")
    parser.add_argument("--baseline", help="要比較的舊結果 label")
    parser.add_argument("--model", default="qwen3:8b")
    parser.add_argument("--mode", default="hybrid_bm25")
    parser.add_argument("-k", type=int, default=5)
    parser.add_argument("--only", help="只跑這些題號,逗號分隔(除錯用)")
    parser.add_argument("--regrade", action="store_true",
                        help="不跑模型,用已存的回答依目前的判定規則重新分類(修改 grading.py 後用)")
    args = parser.parse_args()

    questions = [json.loads(line) for line in open(ROOT / "eval" / f"{args.set}.jsonl", encoding="utf-8")]
    if args.only:
        wanted = set(args.only.split(","))
        questions = [q for q in questions if q["id"] in wanted]
    config = {"model": args.model, "mode": args.mode, "k": args.k}
    if args.regrade:
        saved_path = ROOT / "eval" / "results" / f"{args.set}-{args.label}.json"
        saved_run = json.loads(saved_path.read_text(encoding="utf-8"))
        config = {k: saved_run[k] for k in ("model", "mode", "k")}
        by_id = {q["id"]: q for q in questions}
        results = []
        for r in saved_run["results"]:
            new_cat = grade(by_id[r["id"]], r["answer"])
            if new_cat != r["category"]:
                print(f"重新判定 {r['id']}:{LABELS[r['category']]} → {LABELS[new_cat]}")
            results.append({**r, "question": by_id[r["id"]]["question"], "category": new_cat})
    else:
        results = asyncio.run(run_questions(questions, **config))
    summary = summarize(results)

    baseline = None
    if args.baseline:
        path = ROOT / "eval" / "results" / f"{args.set}-{args.baseline}.json"
        baseline = json.loads(path.read_text(encoding="utf-8"))
    print_report(args.set, args.label, config, summary, results, baseline)

    # 摘要進 git(可以比較版本);完整紀錄(含每次模型呼叫)放 logs/
    out_dir = ROOT / "eval" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    slim = [{k: r[k] for k in ("id", "kind", "category", "answer", "tools", "seconds")} for r in results]
    run_date = saved_run["date"] if args.regrade else dt.date.today().isoformat()
    saved = {"set": args.set, "label": args.label, "date": run_date, **config,
             "summary": summary, "results": slim}
    if not args.only:
        (out_dir / f"{args.set}-{args.label}.json").write_text(
            json.dumps(saved, ensure_ascii=False, indent=1), encoding="utf-8")
    if args.regrade:
        return
    log_dir = ROOT / "logs"
    log_dir.mkdir(exist_ok=True)
    with open(log_dir / f"eval-{args.set}-{args.label}.jsonl", "w", encoding="utf-8") as f:
        for r in results:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
