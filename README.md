# market-agent

用自然語言查台股籌碼資料。本機模型(Ollama)透過 MCP 呼叫**事先寫好、測試過的查詢範本**,不讓模型自己寫 SQL。

```
$ uv run market-agent "00981A 最近一次加碼最多的是哪一檔?"
  🔧 etf_holding_changes({"etf": "00981A", "n": 1, ...}) → 0.004s
根據 2026-12-04 的資料,00981A 主動統一台股增長最近一次加碼最多的是日月光投控(3711),加碼 1,856 張。
```

資料來自另一個專案 [market-bot](https://github.com/MinJyun/market-bot) 每天蒐集的 SQLite 資料庫(三大法人、融資融券、主動式 ETF 持股等)。

## 架構

```
使用者問題
   │
ask.py(MCP client)──── Ollama 本機模型(tool calling)
   │  stdio
server.py(MCP server)── 7 個查詢範本 ── SQLite(唯讀連線)
```

| 工具 | 用途 |
|---|---|
| `find_stock` | 名稱或代號 → 代號、上市/上櫃 |
| `stock_institutional` | 個股近 N 日三大法人買賣超 |
| `stock_margin` | 個股近 N 日融資、融券、借券賣出餘額 |
| `top_institutional` | 某日法人買超/賣超排行(上市,依估算金額) |
| `market_summary` | 某日大盤:指數、成交金額、法人、融資融券 |
| `etf_holding_changes` | 主動式 ETF 與前一揭露日相比的加碼、減碼、新建倉、出清 |
| `etf_holders` | 哪些主動式 ETF 持有某檔股票 |

## 設計重點

詳見 [docs/spec-v0.md](docs/spec-v0.md) 第五節。

- **查詢範本,不讓模型寫 SQL**:SQL 寫錯時不一定報錯,可能只是回傳看似合理的錯誤數字;範本可以事先測過,也限制了能讀的資料表。
- **唯讀在資料庫連線層做**(`mode=ro`),不靠 prompt 約束;有測試驗證寫入會被拒絕。
- **確定的事交給程式**:股票名稱轉代號、持股變化分類、日期對不上時的說明,都由程式產生,模型只轉述。這幾項都是測試時發現小模型會出錯才移過來的。
- **回傳一定帶資料日期與單位**;查無資料時明確寫出原因,避免模型自己補數字。

## 評測

10 題示範問題,每題附手寫 SQL 算出的標準答案:[docs/demo-questions.md](docs/demo-questions.md)。

| 模型 | 結果 |
|---|---|
| qwen3:8b(本機,temperature 0) | 9/10。仍會把「問的日期」當成「資料日期」(週日問大盤) |
| Claude Sonnet(透過 Claude Code 連同一個 MCP server) | 只試了上面答錯的那題,答對並說明 12/6 是週日 |

## 使用方式

需要 [uv](https://docs.astral.sh/uv/) 與 [Ollama](https://ollama.com/)。

```bash
uv sync
ollama pull qwen3:8b

uv run market-agent "台積電近 5 日外資買賣超?"   # 問一題
uv run market-agent                              # 對話模式,空行離開
uv run pytest                                    # 35 個測試
```

- 預設讀 `fixtures/sample.db`(2026-09-04~2026-12-04、21 檔股票的樣本)。要用完整資料:`MARKET_DB=/path/to/market.db`。
- Ollama 沒在跑時會自動啟動,離開時關掉;對話模式下模型留在記憶體,只有第一題要等載入。
- 每題的工具呼叫、耗時、token 數記在 `logs/ask-YYYY-MM-DD.jsonl`。

### 在 Claude Code 使用同一個 server

```json
{
  "mcpServers": {
    "market-agent": {
      "command": "/path/to/market-agent/.venv/bin/python",
      "args": ["-m", "market_agent.server"],
      "env": { "MARKET_DB": "/path/to/market.db" }
    }
  }
}
```

存成 JSON 檔後:`claude --mcp-config <檔案>`。

## 已知限制

- 排行只涵蓋上市(上櫃沒有收盤價資料,無法估算金額)。
- 只能回答 7 個範本涵蓋的問題,其他問題會回答不支援。
- 8B 模型在 16GB 記憶體的 Mac 上:最近一輪 10 題每題 0.9–27 秒,中位數約 9 秒(第一題含載入模型);記憶體吃緊時更慢。
- 模型傳了工具沒有的參數時,server 目前直接忽略、不報錯。

## 接下來

- v1:對 ETF 公開說明書、法說會簡報等 PDF 做 RAG(pgvector,比較向量與混合搜尋)。
- v2:擴充題庫(含沒看過的題目)、自動評分、改 prompt 或模型時跑回歸。
- v3:Docker、本機 K8s(kind)、OpenTelemetry 追蹤每次 LLM 呼叫的延遲與 token。
