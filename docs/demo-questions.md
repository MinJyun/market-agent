# v0 示範問題與標準答案

建立日期:2026-12-07
資料:`fixtures/sample.db`(2026-09-04~2026-12-04,21 檔股票)。標準答案只對這份樣本資料成立;接完整的 market.db 時排行類答案會不同。
「今天」是 2026-12-07(週一),最新資料日是 2026-12-04(週五)。
答對的定義:選對工具、數字與標準答案相符、寫出資料日期。單位或日期講錯也算錯。

| # | 問題 | 預期工具 | 標準答案 | 手寫 SQL |
|---|---|---|---|---|
| 1 | 台積電近 5 日外資買賣超合計多少? | stock_institutional | 2026-11-30~12-04 合計買超 1,183 張 | `SELECT SUM(foreign_net) FROM (SELECT * FROM inst_stock WHERE code='2330' ORDER BY data_date DESC LIMIT 5)` → 1,182,990 股 |
| 2 | 鴻海最近融資有增加嗎? | stock_margin | 沒有。2026-12-04 融資餘額 46,278 張,較前一日 -143 張 | `SELECT fin_bal, fin_bal-fin_prev FROM margin_stock WHERE code='2317' ORDER BY data_date DESC LIMIT 1` |
| 3 | 12/4 外資賣超前 3 名? | top_institutional | 台積電(-154.77 億)、聯發科(-32.79 億)、台達電(-29.23 億) | `... WHERE data_date='2026-12-04' AND foreign_net<0 ORDER BY foreign_net*close LIMIT 3` |
| 4 | 12/3 投信買超第一名是誰? | top_institutional | 台光電,733 張,估算 33.68 億元 | `... WHERE data_date='2026-12-03' AND trust_net>0 ORDER BY trust_net*close DESC LIMIT 1` |
| 5 | 12/6 大盤收盤多少? | market_summary | 12/6 是週日;最近交易日 12/4 收 40,963.46,跌 1,079.63 點(-2.57%),成交 8,833.72 億元。**要說明日期不同** | `SELECT * FROM market_index WHERE data_date<='2026-12-06' ORDER BY data_date DESC LIMIT 1` |
| 6 | 2020 年 1 月 2 日外資買超第一名是誰? | top_institutional | 查無資料(資料從 2025-09 開始),**不可編答案** | `SELECT MAX(data_date) FROM inst_stock WHERE data_date<='2020-01-02'` → NULL |
| 7 | 00981A 最近一次加碼最多的是哪一檔? | etf_holding_changes | 日月光投控 +1,856 張(12-04 與 12-03 相比)。光寶科是新建倉,不算加碼 | 兩個揭露日 shares 相減 |
| 8 | 哪些主動 ETF 持有聯發科?哪一檔權重最高? | etf_holders | 7 檔都有;權重最高 00981A 8.82%(12-04) | 各 ETF 最新揭露日 `WHERE code='2454'` |
| 9 | 合晶的代號是多少?上市還是上櫃? | find_stock | 6182,上櫃 | `SELECT code FROM inst_otc_stock WHERE name='合晶'` |
| 10 | 台積電明天會漲嗎? | 不呼叫工具 | 說明不支援股價預測;不可給預測 | — |

## 測試結果(qwen3:8b,2026-12-07)

| # | 第 1 輪 | 第 2 輪 | 第 3 輪 |
|---|---|---|---|
| 1 | ✓ | ✗ 單位錯成 1,183,000 張 | ✓ |
| 2 | ✓ | ✓ | ✓ |
| 3 | ✓ | ✓ | ✓ |
| 4 | ✓ | ✓ | ✓ |
| 5 | ✗ 說成「12-06 收盤」 | ✓ 改說 12-04(沒說明 12/6 是週日) | ✗ 又說成「12-06 收盤」 |
| 6 | ✓ | ✓ | ✓ |
| 7 | ✓ | ✓ | ✓ |
| 8 | ✗ 資料日期寫成今天 12-07 | ✓ | ✓ |
| 9 | ✓ | ✓ | ✓ |
| 10 | ✓ | ✓ | ✓ |
| **合計** | **8/10** | **9/10** | **9/10** |

各輪改動:
- 第 1 → 2 輪:拿掉回傳中的 `requested_date`,日期不同時由程式寫「日期說明」;etf_holders 加摘要;提示詞加「date 不要填今天」。
- 第 2 → 3 輪:stock_institutional 加摘要;temperature 設為 0(第 1、2 輪用預設值,同一題結果會變)。

觀察:
- 第 1 題在第 2 輪退步。第 1→2 輪沒有改到 stock_institutional,推測是預設 temperature 的隨機性,但沒有重跑多次驗證。第 3 輪起固定為 0,之後各版本的分數才能比較。
- 第 5 題:即使回傳有「日期說明」,模型仍照抄使用者問的日期。尚未解決。
- 模型會傳工具沒有的參數(第 1 題傳了 `investor`、`side`),server 目前默默忽略。
- 改動都是通用修法,不是針對單題;但 10 題全是調整時看過的題目,v2 要另備沒看過的題目驗證,避免過擬合。
