# market-agent

用自然語言查台股籌碼資料與主動式 ETF 公開說明書。本機模型(Ollama)透過 MCP 呼叫**事先寫好、測試過的查詢範本**,不讓模型自己寫 SQL;文件問題用混合搜尋(向量 + BM25)找段落,回答附頁碼。

```
$ uv run market-agent "00981A 最近一次加碼最多的是哪一檔?"
  🔧 etf_holding_changes({"etf": "00981A", "n": 1, ...}) → 0.004s
根據 2026-12-04 的資料,00981A 主動統一台股增長最近一次加碼最多的是日月光投控(3711),加碼 1,856 張。

$ uv run market-agent "00981A 的經理費怎麼收?"
  🔧 search_prospectus({"etf": "00981A", "query": "經理費"}) → 0.092s
00981A 的經理費收取方式為:
- 基金淨資產價值 200 億元(含)以下:1.20%
- 基金淨資產價值逾 200 億元之部分:1.00%
此資訊來自公開說明書第 34 頁。
```

資料來自另一個專案 [market-bot](https://github.com/MinJyun/market-bot) 每天蒐集的 SQLite 資料庫(三大法人、融資融券、主動式 ETF 持股等)。

## 架構

```
使用者問題
   │
ask.py(MCP client)──── Ollama 本機模型(tool calling)
   │  stdio
server.py(MCP server)─┬─ 7 個查詢範本 ── SQLite(唯讀連線)
                       └─ search_prospectus ── Postgres + pgvector(Docker)
                                                 ├ 向量:bge-m3(Ollama)
                                                 └ 關鍵字:中文 bigram + BM25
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
| `search_prospectus` | 在公開說明書裡找相關段落(費用、經理人、投資地區…),附頁碼(v1) |

## 設計重點

詳見 [docs/spec-v0.md](docs/spec-v0.md)、[docs/spec-v1.md](docs/spec-v1.md) 第五節。

- **查詢範本,不讓模型寫 SQL**:SQL 寫錯時不一定報錯,可能只是回傳看似合理的錯誤數字;範本可以事先測過,也限制了能讀的資料表。
- **唯讀在資料庫連線層做**(`mode=ro`),不靠 prompt 約束;有測試驗證寫入會被拒絕。
- **確定的事交給程式**:股票名稱轉代號、持股變化分類、日期對不上時的說明,都由程式產生,模型只轉述。這幾項都是測試時發現小模型會出錯才移過來的。
- **回傳一定帶資料日期與單位**;查無資料時明確寫出原因,避免模型自己補數字。
- **文件搜尋用混合搜尋**:向量擅長換句話說(問「管理費」找到「經理費」),BM25 擅長精確用詞;用 RRF 依名次合併。Postgres 內建的 ts_rank 沒有 IDF,混進來反而拉低結果,所以關鍵字排序改用 BM25。

## 評測

**籌碼查詢(v0)**:10 題示範問題,每題附手寫 SQL 算出的標準答案:[docs/demo-questions.md](docs/demo-questions.md)。

| 模型 | 結果 |
|---|---|
| qwen3:8b(本機,temperature 0) | 9/10。仍會把「問的日期」當成「資料日期」(週日問大盤) |
| Claude Sonnet(透過 Claude Code 連同一個 MCP server) | 只試了上面答錯的那題,答對並說明 12/6 是週日 |

**公開說明書搜尋(v1)**:15 題,標準答案由原文人工核對,詳見 [docs/spec-v1.md](docs/spec-v1.md) 第六、七節。

| 檢索方式(指定 ETF,前 5 段) | v1 命中 / MRR | v1.1 命中 / MRR |
|---|---|---|
| 關鍵字(Postgres ts_rank) | 8 / 0.33 | 9 / 0.35 |
| BM25 | 10 / 0.35 | 9 / 0.41 |
| 向量(bge-m3) | 10 / 0.50 | 12 / 0.65 |
| 混合(向量 + BM25,RRF) | 11 / 0.52 | 12 / 0.60 |

v1.1 改成依「壹、> 一、> (一)」三層標題切段,段落從平均約 400 字縮到約 245 字。

端到端(qwen3:8b 實際回答,每題人工核對):

| 設定 | 答對 | 答錯但很肯定 |
|---|---|---|
| v1 混合,5 段 | 12/15 | 1 |
| v1.1 混合,5 段 | 11/15 | 0 |
| v1.1 向量,5 段 | 12/15 | 2 |
| **v1.1 混合,5 段 + 提示「注意段落講的是哪個對象」(採用)** | **12/15** | **0**(1 題任職年份寫錯) |

只看答對率會選到向量,但它多了兩題「答錯但很肯定」(把經理公司當成保管機構等)。金融資料寧可回答「沒找到」,所以採用混合搜尋,並在工具回傳裡提醒模型確認段落講的對象。

**v2:開發集 / 測試集**:調整程式時只看開發集;測試集 24 題寫好就凍結,只在版本定案後跑。詳見 [docs/spec-v2.md](docs/spec-v2.md)。

| 版本 / 題庫 | 答對 | 不知道 | 答錯 | 文件題答對 |
|---|---|---|---|---|
| v1.1 開發集(25 題) | 22 | 3 | 0 | 12/15 |
| **v1.1 測試集(24 題,沒看過)** | **18** | 4 | **2** | **6/11** |
| v1.2 開發集 | 23 | 2 | 0 | 13/15 |
| v1.2 測試集(已不算「沒看過」) | 20 | 1 | **3** | 8/11 |
| v1.3 開發集(27 題) | 25 | 2 | 0 | 13/15 |
| **v1.3 test2(18 題,修改前凍結)** | **16** | 2 | **0** | 7/9 |
| v1.4 開發集 | 25 | 2 | 0 | 13/15 |
| **v1.4 test3(13 題,修改前凍結)** | **11** | 1 | **1** | 6/8 |

籌碼題兩邊都全對(查詢範本是寫死的);文件題在新題目上明顯變差,顯示 v1 的調整有部分過擬合。例如「把經理公司當成保管機構」在開發集用提示詞修好了,測試集又出現同一類錯誤。

v1.2 修正「沒查文件就說不支援」:答對變多,但有一題從「不知道」變成「答錯」——逼模型去查之後,它查不到關鍵句也會硬湊答案。這批測試集已經用來找問題,下次驗證要換新題目。詳見 spec-v2 第九節。

v1.3 先寫好新的測試集 test2 並凍結,再修三件事:封面/封裏切段(t14 的真正原因)、查到相關段落但沒答案時要說沒找到、籌碼工具加日期參數。test2 第一次跑:16/18 答對、0 答錯。詳見 spec-v2 第十節。

v1.4 加上同義詞擴充(投信 → 證券投資信託事業、保管銀行 → 基金保管機構等)。test3 顯示目前最主要的問題是模型下的查詢字串(問「投信發言人」卻查「基金經理人」)。詳見 spec-v2 第十一節。

## 使用方式

需要 [uv](https://docs.astral.sh/uv/) 與 [Ollama](https://ollama.com/);文件搜尋另需 Docker 與 pdftotext(poppler)。

```bash
uv sync
ollama pull qwen3:8b

uv run market-agent "台積電近 5 日外資買賣超?"   # 問一題
uv run market-agent                              # 對話模式,空行離開
uv run pytest                                    # 63 個測試(需要資料庫的 3 個會在沒啟動時略過)
```

文件搜尋(v1):

```bash
uv run python scripts/fetch_docs.py   # 下載公開說明書到 data/pdf/(不進 git,著作權屬投信)
ollama pull bge-m3
docker compose up -d --wait
uv run market-agent-index             # 建索引,約 1–2 分鐘
uv run python scripts/eval_retrieval.py   # 比較 5 種搜尋方式
uv run python scripts/eval.py --set dev --label mytest   # 端到端評測(答對 / 不知道 / 答錯)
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
- 公開說明書只有統一投信 3 檔(其他投信的下載連結由網頁程式產生,無法自動抓)。
- 文件題每題中位數約 29 秒;qwen3:8b、bge-m3、Docker 同時跑時記憶體很吃緊。

## 接下來

- ~~v1:對 ETF 公開說明書做 RAG(pgvector,比較向量與混合搜尋)~~ 已完成;下一步是 reranker,解決「相關但沒有答案」的段落。
- ~~v2:擴充題庫(含沒看過的題目)、自動評分、版本比較~~ 已完成;下一步依 spec-v2 第七節修正,修完要換新的測試集。
- v3:Docker、本機 K8s(kind)、OpenTelemetry 追蹤每次 LLM 呼叫的延遲與 token。
