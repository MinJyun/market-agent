"""MCP server:把 queries.py 的 7 個查詢範本開放成 MCP 工具(stdio 傳輸)。

資料庫路徑由環境變數 MARKET_DB 指定,預設用 fixtures/sample.db。
這裡只做轉接,驗證與查詢邏輯都在 queries.py;工具說明直接沿用 queries 的 docstring。

啟動:uv run market-agent-server
"""

import os
from functools import cache
from pathlib import Path
from typing import Literal

from mcp.server.mcpserver import MCPServer

from market_agent import queries as q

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
def stock_institutional(stock: q.Stock, days: q.Days = 5) -> dict:
    return q.stock_institutional(conn(), stock, days)


@mcp.tool(description=q.stock_margin.__doc__)
def stock_margin(stock: q.Stock, days: q.Days = 5) -> dict:
    return q.stock_margin(conn(), stock, days)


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


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
