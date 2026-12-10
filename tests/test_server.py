"""透過 MCP 協定(stdio)實際啟動 server,確認工具清單與呼叫結果。

和 test_queries.py 的差別:這裡測的是 MCP 這一層,包括工具說明、參數 schema、
參數驗證失敗時回傳 is_error,而不是讓 server 掛掉。
"""

import json
import sys
from pathlib import Path

import pytest
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

DB = Path(__file__).resolve().parent.parent / "fixtures" / "sample.db"
EXPECTED_TOOLS = {"find_stock", "stock_institutional", "stock_margin", "top_institutional",
                  "market_summary", "etf_holding_changes", "etf_holders", "search_prospectus"}


@pytest.fixture
def anyio_backend():
    return "asyncio"


async def _with_session(fn):
    params = StdioServerParameters(command=sys.executable, args=["-m", "market_agent.server"],
                                   env={"MARKET_DB": str(DB)})
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return await fn(session)


@pytest.mark.anyio
async def test_lists_all_tools_with_descriptions():
    tools = (await _with_session(lambda s: s.list_tools())).tools
    assert {t.name for t in tools} == EXPECTED_TOOLS
    for t in tools:
        assert t.description, f"{t.name} 沒有說明"
    schema = next(t for t in tools if t.name == "stock_institutional").input_schema
    assert schema["required"] == ["stock"]
    assert schema["properties"]["days"]["maximum"] == 60


@pytest.mark.anyio
async def test_calls_every_tool():
    calls = {
        "find_stock": {"query": "合晶"},
        "stock_institutional": {"stock": "鴻海", "days": 2},
        "stock_margin": {"stock": "2330", "days": 2},
        "top_institutional": {"investor": "外資", "side": "賣", "n": 3, "date": "2026-12-04"},
        "market_summary": {"date": "2026-12-06"},
        "etf_holding_changes": {"etf": "00981A"},
        "etf_holders": {"stock": "聯發科"},
    }

    async def run(session):
        return {name: await session.call_tool(name, args) for name, args in calls.items()}

    results = await _with_session(run)
    for name, result in results.items():
        assert not result.is_error, f"{name}: {result.content}"
        data = json.loads(result.content[0].text)
        assert not data.get("note", "").startswith("查無資料"), f"{name}: {data['note']}"
    assert json.loads(results["stock_institutional"].content[0].text)["code"] == "2317"


@pytest.mark.anyio
async def test_invalid_arguments_return_error_not_crash():
    async def run(session):
        bad = await session.call_tool("stock_institutional", {"stock": "2330", "days": 999})
        good = await session.call_tool("find_stock", {"query": "台積"})  # server 仍可繼續使用
        return bad, good

    bad, good = await _with_session(run)
    assert bad.is_error
    assert not good.is_error
