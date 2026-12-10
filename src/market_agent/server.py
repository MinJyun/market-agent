"""MCP server:把 queries.py 的 7 個查詢範本與 rag.py 的公開說明書搜尋開放成 MCP 工具(stdio 傳輸)。

資料庫路徑由環境變數 MARKET_DB 指定,預設用 fixtures/sample.db;文件搜尋用 DATABASE_URL(Postgres)。
這裡只做轉接,驗證與查詢邏輯都在 queries.py / rag.py;籌碼工具的說明直接沿用 queries 的 docstring。

啟動:uv run market-agent-server
"""

import os
from functools import cache
from pathlib import Path
from typing import Annotated, Literal

from mcp.server.mcpserver import MCPServer
from pydantic import Field

from market_agent import queries as q
from market_agent import rag

DEFAULT_DB = Path(__file__).resolve().parents[2] / "fixtures" / "sample.db"

mcp = MCPServer(
    "market-agent",
    instructions=(
        "台股籌碼資料查詢。只能用這些工具查到的資料回答,回答要寫出資料日期與單位。"
        "工具回傳 rows 為空時,照 note 說明查無資料,不要推測數字。"
    ),
)


@cache
def conn():
    return q.connect(os.environ.get("MARKET_DB", str(DEFAULT_DB)))


@mcp.tool(description=q.find_stock.__doc__)
def find_stock(query: str) -> dict:
    return q.find_stock(conn(), query)


@mcp.tool(description=q.stock_institutional.__doc__)
def stock_institutional(stock: q.Stock, days: q.Days = 5, date: q.Date = None) -> dict:
    return q.stock_institutional(conn(), stock, days, date)


@mcp.tool(description=q.stock_margin.__doc__)
def stock_margin(stock: q.Stock, days: q.Days = 5, date: q.Date = None) -> dict:
    return q.stock_margin(conn(), stock, days, date)


@mcp.tool(description=q.top_institutional.__doc__)
def top_institutional(investor: q.Investor = "外資", side: Literal["買", "賣"] = "買",
                      n: int = 10, date: q.Date = None) -> dict:
    return q.top_institutional(conn(), investor, side, n, date)


@mcp.tool(description=q.market_summary.__doc__)
def market_summary(date: q.Date = None) -> dict:
    return q.market_summary(conn(), date)


@mcp.tool(description=q.etf_holding_changes.__doc__)
def etf_holding_changes(etf: q.Etf, date: q.Date = None, n: int = 10) -> dict:
    return q.etf_holding_changes(conn(), etf, date, n)


@mcp.tool(description=q.etf_holders.__doc__)
def etf_holders(stock: q.Stock, date: q.Date = None) -> dict:
    return q.etf_holders(conn(), stock, date)


RAG_MODE = os.environ.get("RAG_MODE", "hybrid_bm25")
RAG_K = int(os.environ.get("RAG_K", "5"))


@cache
def pg():
    try:
        return rag.connect()
    except Exception as e:  # 讓模型拿到看得懂的錯誤,而不是連線例外的細節
        raise RuntimeError("文件搜尋目前無法使用:資料庫沒有啟動(請先執行 docker compose up -d)") from e


@mcp.tool()
def search_prospectus(
    query: Annotated[str, Field(min_length=2, max_length=100, description="要在公開說明書裡找的內容,例如「經理費」「基金經理人」")],
    etf: Annotated[q.Etf, Field(description="ETF 代號")],
) -> dict:
    """在主動式 ETF 的公開說明書裡搜尋相關段落:費用、基金經理人、投資策略與地區、保管銀行、
    成立日、風險等級、收益分配、申購買回規則等基金基本資料。
    回傳原文段落與 PDF 頁碼。持股、買賣超等數字請用其他工具。"""
    # 段數與搜尋方式不開放給模型選(實測 qwen3:8b 會填 k=1,答案排第 2 段就漏掉);
    # 由環境變數設定,方便評測比較不同組合
    return rag.search_prospectus(pg(), query, etf, k=RAG_K, mode=RAG_MODE)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
