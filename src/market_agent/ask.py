"""MCP client:讓本機模型(Ollama)透過 MCP 工具回答台股籌碼問題。

用法:
    uv run market-agent "台積電近 5 日外資買賣超?"   # 問一題
    uv run market-agent                               # 對話模式,可連續發問,輸入空行離開

Ollama 沒在跑就自己啟動,離開時只關掉自己啟動的那個。
對話模式下模型一直留在記憶體,只有第一題要等載入(實測約 5 秒)。
每題寫一行 JSONL 到 logs/ask-YYYY-MM-DD.jsonl。
"""

import argparse
import asyncio
import datetime as dt
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import ollama
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = Path(__file__).resolve().parents[2]
OLLAMA_URL = "http://localhost:11434"
MAX_TOOL_ROUNDS = 5
NUM_CTX = 8192
QUERY_MAX_CHARS = 100

SYSTEM_PROMPT = """你是台股籌碼資料助理,今天是 {today}。
規則:
1. 數字只能來自工具回傳,不可自行推測或補數字。
2. 回答要寫出資料日期(data_dates,不是今天日期)與單位(張、股、億元)。工具回傳有「日期說明」時一定要轉述。
   使用者沒有指定日期時,date 參數不要填。
3. 個股工具的 stock 參數直接填使用者說的名稱或代號(例如「鴻海」),不要自己換成代號。
4. 工具回傳 rows 為空時,依 note 告訴使用者查無資料。
   工具回傳有「摘要」欄位時,以摘要為準轉述。
5. 問題提到某檔 ETF 時:持股、買賣超等數字用對應的工具;其他任何關於這檔基金本身的問題,
   一律先呼叫 search_prospectus,
   **沒查過不可以說不支援**。只根據回傳段落回答,並註明「公開說明書第 N 頁」。
   段落只講到相關規定、沒有直接回答問題(問的是名稱、數字或日期,段落裡卻沒有)時,換一個關鍵字再查一次;
   仍然沒有就說沒找到具體答案,不可以用相關但沒回答問題的句子代替答案。
6. 其他超出工具範圍的問題(例如股價預測、個股新聞),直接說目前不支援。
7. 用繁體中文,簡潔回答。"""


def ollama_running() -> bool:
    try:
        urllib.request.urlopen(f"{OLLAMA_URL}/api/version", timeout=1)
        return True
    except OSError:
        return False


def start_ollama() -> subprocess.Popen | None:
    """沒在跑才啟動;回傳自己啟動的 process,已在跑則回傳 None。"""
    if ollama_running():
        return None
    # Homebrew 建議的設定:flash attention 與 8-bit KV cache,省記憶體
    env = os.environ | {"OLLAMA_FLASH_ATTENTION": "1", "OLLAMA_KV_CACHE_TYPE": "q8_0"}
    proc = subprocess.Popen(["ollama", "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
    for _ in range(50):
        if ollama_running():
            return proc
        time.sleep(0.2)
    proc.terminate()
    sys.exit("Ollama 啟動失敗(10 秒內沒有回應)")


def to_ollama_tools(tools) -> list[dict]:
    return [{"type": "function",
             "function": {"name": t.name, "description": t.description or "", "parameters": t.input_schema}}
            for t in tools]


def merge_query(question: str, query: str) -> str:
    """v1.5:模型自己寫的查詢常常偏掉(問「投信發言人」卻查「基金經理人」),
    所以由程式把使用者的原始問題併進去,不只靠模型改寫。長度上限跟 server 的 query 欄位一致。"""
    merged = question if query in question else f"{query} {question}"
    return merged[:QUERY_MAX_CHARS]


def tool_text(result) -> str:
    text = "".join(c.text for c in result.content if getattr(c, "type", "") == "text")
    return f"工具錯誤:{text}" if result.is_error else text


async def answer(session: ClientSession, client: ollama.Client, model: str, tools: list[dict],
                 question: str, verbose: bool = True) -> dict:
    """回答一題,回傳完整紀錄(也是寫進 JSONL 的內容)。"""
    started = time.perf_counter()
    messages = [{"role": "system", "content": SYSTEM_PROMPT.format(today=dt.date.today().isoformat())},
                {"role": "user", "content": question}]
    record = {"time": dt.datetime.now().isoformat(timespec="seconds"), "model": model, "question": question,
              "tool_calls": [], "llm_calls": [], "answer": None, "stopped": None}

    for _ in range(MAX_TOOL_ROUNDS + 1):
        # temperature 0:同一題每次跑結果一致,評測才能比較前後版本
        # num_ctx:Ollama 預設 4096,超過會從前面截掉且不報錯;文件搜尋回傳 5 段後實測到 4070,所以加大
        resp = client.chat(model=model, messages=messages, tools=tools, think=False,
                           options={"temperature": 0, "num_ctx": NUM_CTX})
        # 分開記「讀 prompt」和「產生回答」的時間,才知道慢在哪一段
        record["llm_calls"].append({"prompt_tokens": resp.prompt_eval_count, "output_tokens": resp.eval_count,
                                    "seconds": round((resp.total_duration or 0) / 1e9, 2),
                                    "load_seconds": round((resp.load_duration or 0) / 1e9, 2),
                                    "prompt_seconds": round((resp.prompt_eval_duration or 0) / 1e9, 2),
                                    "output_seconds": round((resp.eval_duration or 0) / 1e9, 2)})
        messages.append(resp.message)
        if not resp.message.tool_calls:
            record["answer"] = resp.message.content
            break
        if len(record["tool_calls"]) >= MAX_TOOL_ROUNDS:
            record["stopped"] = f"工具呼叫超過 {MAX_TOOL_ROUNDS} 次"
            break
        for call in resp.message.tool_calls:
            name, args = call.function.name, dict(call.function.arguments)
            model_query = args.get("query") if name == "search_prospectus" else None
            if isinstance(model_query, str):
                args["query"] = merge_query(question, model_query)
            t0 = time.perf_counter()
            result = await session.call_tool(name, args)
            text = tool_text(result)
            seconds = round(time.perf_counter() - t0, 3)
            rows = len(json.loads(text).get("rows", [])) if not result.is_error else None
            record["tool_calls"].append({"name": name, "args": args, "seconds": seconds,
                                         "is_error": bool(result.is_error), "rows": rows,
                                         **({"model_query": model_query} if isinstance(model_query, str) else {})})
            if verbose:
                flag = "✗" if result.is_error else "→"
                print(f"  🔧 {name}({json.dumps(args, ensure_ascii=False)}) {flag} {seconds}s", flush=True)
            messages.append({"role": "tool", "tool_name": name, "content": text})

    if record["answer"] is None and record["stopped"] is None:
        record["stopped"] = "沒有產生最終回答"
    record["seconds"] = round(time.perf_counter() - started, 2)
    return record


def write_log(record: dict) -> None:
    log_dir = ROOT / "logs"
    log_dir.mkdir(exist_ok=True)
    with open(log_dir / f"ask-{dt.date.today().isoformat()}.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


async def run(questions: list[str] | None, model: str, db: str) -> None:
    params = StdioServerParameters(command=sys.executable, args=["-m", "market_agent.server"],
                                   env={"MARKET_DB": db})
    client = ollama.Client(host=OLLAMA_URL)
    async with stdio_client(params, errlog=open(os.devnull, "w")) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = to_ollama_tools((await session.list_tools()).tools)

            async def one(question: str) -> None:
                record = await answer(session, client, model, tools, question)
                write_log(record)
                print(record["answer"] or f"(停止:{record['stopped']})")
                llm_s = sum(c["seconds"] for c in record["llm_calls"])
                print(f"  [{record['seconds']}s,模型 {llm_s:.1f}s,工具 {len(record['tool_calls'])} 次]\n")

            if questions:
                for question in questions:
                    await one(question)
                return
            print(f"market-agent(模型 {model},資料 {db})。輸入問題,空行離開。")
            while question := (await asyncio.to_thread(input, "> ")).strip():
                await one(question)


def main() -> None:
    parser = argparse.ArgumentParser(description="用自然語言查台股籌碼資料")
    parser.add_argument("question", nargs="*", help="問題;不填則進入對話模式")
    parser.add_argument("--model", default=os.environ.get("MARKET_AGENT_MODEL", "qwen3:8b"))
    parser.add_argument("--db", default=os.environ.get("MARKET_DB", str(ROOT / "fixtures" / "sample.db")))
    args = parser.parse_args()

    proc = start_ollama()
    try:
        asyncio.run(run([" ".join(args.question)] if args.question else None, args.model, args.db))
    except (KeyboardInterrupt, EOFError):
        pass
    finally:
        if proc:
            proc.terminate()
            proc.wait()


if __name__ == "__main__":
    main()
