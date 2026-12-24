"""查詢範本:每個函式是一個經過測試的固定查詢,模型只能選函式、填參數。

共同規則(見 docs/spec-v0.md 第三節):
- 參數由 pydantic 驗證,不合法直接拋 ValidationError。
- 日期若不是交易日,改用不晚於該日的最近交易日,實際日期寫在回傳的 data_dates。
- 回傳都帶 unit 與 source;查無資料時 rows 為空並附 note 說明原因。
"""

import re
import sqlite3
from typing import Annotated, Literal

from pydantic import Field, validate_call

CODE_RE = re.compile(r"^[0-9]{4,6}[A-Z]?$")
Stock = Annotated[str, Field(min_length=1, max_length=20, description="股票名稱或代號,如 台積電 或 2330")]
Days = Annotated[int, Field(ge=1, le=60, description="往回幾個交易日,1–60")]
Date = Annotated[str | None, Field(pattern=r"^\d{4}-\d{2}-\d{2}$", description="YYYY-MM-DD;不填則用最新資料日")]
Investor = Literal["外資", "投信", "自營", "合計"]
Etf = Literal["00981A", "00403A", "00988A", "00991A", "00990A", "00992A", "00982A"]

INVESTOR_COL = {"外資": "foreign_net", "投信": "trust_net", "自營": "dealer_net", "合計": "total_net"}
ETF_NAMES = {
    "00981A": "主動統一台股增長", "00403A": "主動統一升級50", "00988A": "主動統一全球創新",
    "00991A": "主動復華未來50", "00990A": "主動元大AI新經濟", "00992A": "主動群益科技創新",
    "00982A": "主動群益台灣強棒",
}
# 上市、上櫃各自的資料表
MARKET_TABLES = {
    "上市": {"inst": "inst_stock", "margin": "margin_stock"},
    "上櫃": {"inst": "inst_otc_stock", "margin": "margin_otc_stock"},
}


def connect(path: str) -> sqlite3.Connection:
    """唯讀連線:寫入會被資料庫直接拒絕,不靠 prompt 約束。"""
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _empty(note: str, **extra) -> dict:
    return {"rows": [], "note": f"查無資料:{note}", **extra}


def _resolve_date(conn, table: str, date: str | None, where: str = "", params: tuple = ()) -> str | None:
    """回傳不晚於 date 的最近資料日;date 為 None 時回傳最新資料日。"""
    sql = f"SELECT MAX(data_date) FROM {table} WHERE data_date <= ?" + (f" AND {where}" if where else "")
    return conn.execute(sql, (date or "9999-12-31", *params)).fetchone()[0]


def _resolve_stock(conn, stock: str) -> tuple[str, str, str] | dict:
    """名稱或代號 → (代號, 市場, 名稱),在程式裡確定,不讓模型猜代號。

    只看最近 20 個交易日有法人進出的股票。名稱完全相符優先;部分相符且不只一檔時
    不自行挑選,回傳候選清單讓使用者確認。
    """
    stock = stock.strip()
    candidates: dict[str, tuple[str, str, str]] = {}
    for market, tables in MARKET_TABLES.items():
        table = tables["inst"]
        recent = (f"data_date >= COALESCE((SELECT data_date FROM {table} GROUP BY data_date"
                  " ORDER BY data_date DESC LIMIT 1 OFFSET 19), '')")
        if CODE_RE.match(stock):
            sql, params = f"SELECT code, name FROM {table} WHERE {recent} AND code = ? ORDER BY data_date DESC", (stock,)
        else:
            sql, params = (f"SELECT code, name FROM {table} WHERE {recent} AND name LIKE ? ORDER BY data_date DESC",
                           (f"%{stock}%",))
        for r in conn.execute(sql, params):
            candidates.setdefault(r["code"], (r["code"], market, r["name"]))
    exact = [c for c in candidates.values() if stock in (c[0], c[2])]
    if exact:
        return exact[0]
    if len(candidates) == 1:
        return next(iter(candidates.values()))
    if not candidates:
        return _empty(f"最近 20 個交易日的上市、上櫃法人資料中找不到「{stock}」")
    names = "、".join(f"{c[2]}({c[0]})" for c in list(candidates.values())[:8])
    return _empty(f"「{stock}」符合不只一檔:{names},請指定代號", candidates=names)


def _date_note(requested: str | None, actual: str) -> dict:
    """問的日期和實際資料日期不同時,由程式寫出說明,避免模型把問的日期當成資料日期。"""
    if requested and requested != actual:
        return {"日期說明": f"{requested} 沒有資料(非交易日或尚未揭露),以下是不晚於該日的最近資料日 {actual} 的資料"}
    return {}


def _rows_until(conn, table: str, code: str, date: str | None, days: int) -> list:
    """不晚於 date 的最近 days 筆,依日期由舊到新。"""
    return conn.execute(f"SELECT * FROM {table} WHERE code = ? AND data_date <= ? ORDER BY data_date DESC LIMIT ?",
                        (code, date or "9999-12-31", days)).fetchall()[::-1]


def _no_data_before(conn, table: str, code: str, name: str, date: str | None) -> dict:
    """查無資料時寫出資料的起始日,讓模型能說明「那段期間沒有資料」,而不是拿別的日期來回答。"""
    first = conn.execute(f"SELECT MIN(data_date) FROM {table} WHERE code = ?", (code,)).fetchone()[0]
    when = f"在 {date} 之前" if date else ""
    return _empty(f"{name}({code}){when}沒有資料;資料庫中這檔股票的資料從 {first} 開始", code=code, name=name)


def _lots(shares: float | None) -> float | None:
    """股 → 張(1 張 = 1000 股)。"""
    return None if shares is None else round(shares / 1000)


def _yi(value: float | None, scale: float = 1e8) -> float | None:
    """元 → 億元(scale 可改,如仟元 → 億元用 1e5)。"""
    return None if value is None else round(value / scale, 2)


@validate_call
def find_stock(conn, query: Annotated[str, Field(min_length=1, max_length=20, description="股票名稱或代號")]) -> dict:
    """用名稱或代號找股票,回傳代號、名稱、上市或上櫃。名稱支援部分比對。"""
    rows = []
    for market, tables in MARKET_TABLES.items():
        latest = _resolve_date(conn, tables["inst"], None)
        for r in conn.execute(
            f"SELECT code, name FROM {tables['inst']} WHERE data_date = ? AND (code = ? OR name LIKE ?)"
            " ORDER BY code = ? DESC, LENGTH(name), code LIMIT 10",
            (latest, query, f"%{query}%", query)):
            rows.append({"code": r["code"], "name": r["name"], "market": market})
    if not rows:
        return _empty(f"最新資料日找不到名稱或代號含「{query}」的股票(只涵蓋最新一日有法人進出的股票)")
    return {"rows": rows[:10], "source": "inst_stock, inst_otc_stock"}


@validate_call
def stock_institutional(conn, stock: Stock, days: Days = 5, date: Date = None) -> dict:
    """個股截至 date(不填則為最新)的近 N 個交易日三大法人買賣超(張),正數為買超、負數為賣超。
    stock 可填名稱或代號。問特定日期或期間時,date 填該期間的最後一天。"""
    found = _resolve_stock(conn, stock)
    if isinstance(found, dict):
        return found
    code, market, name = found
    table = MARKET_TABLES[market]["inst"]
    raw = _rows_until(conn, table, code, date, days)
    if not raw:
        return _no_data_before(conn, table, code, name, date)
    rows = [{"date": r["data_date"], **{k: _lots(r[c]) for k, c in INVESTOR_COL.items()}} for r in raw]
    # 先用股數加總再換張,避免逐日四捨五入的誤差累積
    totals = {k: _lots(sum(r[c] for r in raw)) for k, c in INVESTOR_COL.items()}
    summary = (f"{name}({code})近 {len(rows)} 個交易日({rows[0]['date']}~{rows[-1]['date']})合計:"
               + "、".join(f"{k}{'買超' if v >= 0 else '賣超'} {abs(v):,} 張" for k, v in totals.items()) + "。")
    return {"code": code, "name": name, "market": market, "unit": "張", "摘要": summary, "rows": rows,
            "sum": totals, "data_dates": [rows[0]["date"], rows[-1]["date"]],
            **_date_note(date, rows[-1]["date"]), "source": table,
            "note": "只列有法人進出紀錄的交易日"}


@validate_call
def stock_margin(conn, stock: Stock, days: Days = 5, date: Date = None) -> dict:
    """個股截至 date(不填則為最新)的近 N 個交易日融資、融券餘額(張)與借券賣出餘額(股),
    含與前一日相比的增減。stock 可填名稱或代號。問特定日期時,date 填該日。"""
    found = _resolve_stock(conn, stock)
    if isinstance(found, dict):
        return found
    code, market, name = found
    table = MARKET_TABLES[market]["margin"]
    rows = [{"date": r["data_date"],
             "融資餘額": r["fin_bal"], "融資增減": r["fin_bal"] - r["fin_prev"],
             "融券餘額": r["short_bal"], "融券增減": r["short_bal"] - r["short_prev"],
             "借券賣出餘額": r["sbl_bal"], "借券賣出增減": r["sbl_bal"] - r["sbl_prev"]}
            for r in _rows_until(conn, table, code, date, days)]
    if not rows:
        return _no_data_before(conn, table, code, name, date)
    last = rows[-1]
    # 融資、融券是張,借券賣出是股,單位不同;由程式寫好句子,避免模型混用(v1.3 曾答成 12,373,000 張)
    summary = (f"{name}({code}){last['date']}:融資餘額 {last['融資餘額']:,.0f} 張(較前一日 {last['融資增減']:+,.0f} 張)、"
               f"融券餘額 {last['融券餘額']:,.0f} 張(較前一日 {last['融券增減']:+,.0f} 張)、"
               f"借券賣出餘額 {last['借券賣出餘額']:,.0f} 股(較前一日 {last['借券賣出增減']:+,.0f} 股)。")
    return {"code": code, "name": name, "market": market, "摘要": summary,
            "unit": {"融資": "張", "融券": "張", "借券賣出": "股"}, "rows": rows,
            "data_dates": [rows[0]["date"], rows[-1]["date"]], **_date_note(date, rows[-1]["date"]),
            "source": table}


@validate_call
def top_institutional(conn, investor: Investor = "外資", side: Literal["買", "賣"] = "買",
                      n: Annotated[int, Field(ge=1, le=30)] = 10, date: Date = None) -> dict:
    """某交易日法人買超或賣超排行,依「股數 × 收盤價」估算金額排序。只涵蓋上市(上櫃沒有收盤價資料)。"""
    latest = _resolve_date(conn, "inst_stock", date)
    if latest is None:
        return _empty(f"{date} 之前沒有上市法人資料")
    # 收盤價比法人資料晚入庫,空檔內最新一天算不出金額,改用最近兩邊都有資料的那天
    day = _resolve_date(conn, "inst_stock", date, "EXISTS (SELECT 1 FROM stock_close c"
                        " WHERE c.data_date = inst_stock.data_date AND c.close IS NOT NULL)")
    if day is None:
        return _empty(f"{latest} 的收盤價尚未公布,更早的日期也沒有收盤價資料")
    pending = {} if day == latest else {
        "日期說明": f"{latest} 的收盤價尚未公布,以下是最近有收盤價的交易日 {day} 的資料"}
    col = INVESTOR_COL[investor]
    sign, order = (">", "DESC") if side == "買" else ("<", "ASC")
    rows = [{"code": r["code"], "name": r["name"], "張數": _lots(r["net"]), "收盤價": r["close"],
             "估算金額_億元": _yi(r["net"] * r["close"])}
            for r in conn.execute(
                f"SELECT i.code, i.name, i.{col} AS net, c.close FROM inst_stock i"
                " JOIN stock_close c USING (data_date, code)"
                f" WHERE i.data_date = ? AND i.{col} {sign} 0 AND c.close IS NOT NULL"
                f" ORDER BY i.{col} * c.close {order} LIMIT ?",
                (day, n))]
    if not rows:
        return _empty(f"{day} 沒有{investor}{side}超的上市股票", data_dates=[day], **pending)
    return {"investor": investor, "side": f"{side}超", "rows": rows, "data_dates": [day],
            **(pending or _date_note(date, day)), "source": "inst_stock JOIN stock_close",
            "note": "只涵蓋上市;金額為估算值"}


@validate_call
def market_summary(conn, date: Date = None) -> dict:
    """某交易日大盤摘要:加權指數、成交金額、上市與上櫃三大法人買賣超(億元)、全市場融資融券。"""
    latest = _resolve_date(conn, "market_index", date)
    if latest is None:
        return _empty(f"{date} 之前沒有大盤資料")
    # 證交所盤後先給開高低、稍後才給收盤,空檔內最新一列的 close 是 NULL,改用最近有收盤的那天
    day = _resolve_date(conn, "market_index", date, "close IS NOT NULL")
    if day is None:
        return _empty(f"{latest} 的收盤尚未公布,更早的日期也沒有收盤資料")
    date_note = _date_note(date, day) if day == latest else {
        "日期說明": f"{latest} 的收盤尚未公布,以下是最近有收盤的交易日 {day} 的資料"}
    idx = conn.execute("SELECT * FROM market_index WHERE data_date = ?", (day,)).fetchone()
    result = {"data_dates": [day], **date_note,
              "加權指數": {"收盤": idx["close"], "漲跌點數": idx["change_pts"], "漲跌幅%": idx["change_pct"],
                       "成交金額_億元": _yi(idx["amount"])},
              "source": "market_index, inst_spot, inst_otc, margin"}
    for label, table in (("上市法人_億元", "inst_spot"), ("上櫃法人_億元", "inst_otc")):
        r = conn.execute(f"SELECT * FROM {table} WHERE data_date = ?", (day,)).fetchone()
        result[label] = None if r is None else {k: _yi(r[c]) for k, c in INVESTOR_COL.items()}
    m = conn.execute("SELECT * FROM margin WHERE data_date = ?", (day,)).fetchone()
    result["融資融券"] = None if m is None else {
        "融資餘額_張": m["margin_bal"], "融資增減_張": m["margin_bal"] - m["margin_prev"],
        "融資金額_億元": _yi(m["amt_bal"], 1e5),
        "融券餘額_張": m["short_bal"], "融券增減_張": m["short_bal"] - m["short_prev"]}
    missing = [k for k in ("上市法人_億元", "上櫃法人_億元", "融資融券") if result[k] is None]
    if missing:
        result["note"] = f"{day} 缺少:{'、'.join(missing)}"
    return result


def _holding_units(r) -> dict:
    """持股換成張;期貨部位(名稱含「期貨」)的 shares 是口數。"""
    if "期貨" in (r["name"] or ""):
        return {"數量": r["shares"], "單位": "口"}
    return {"數量": _lots(r["shares"]), "單位": "張"}


def _changes_summary(etf, prev, day, increased, decreased, added, removed) -> str:
    """由程式組出摘要,小模型只要轉述,不必自己從巢狀結構歸納。"""
    def fmt(x, key="增減"):
        return f"{x['name']}({x['code']}){x[key]:+,} {x['單位']}"

    parts = [f"{etf} {ETF_NAMES[etf]}:{day} 與前一揭露日 {prev} 相比"]
    for label, items in (("加碼", increased), ("減碼", decreased)):
        top = "、".join(fmt(x) for x in items[:3])
        parts.append(f"{label} {len(items)} 檔" + (f",最多為 {top}" if items else ""))
    parts.append(f"新建倉 {len(added)} 檔" + (":" + "、".join(f"{x['name']}({x['code']}){x['數量']:,} {x['單位']}"
                                                               for x in added) if added else ""))
    parts.append(f"出清 {len(removed)} 檔" + (":" + "、".join(f"{x['name']}({x['code']})" for x in removed)
                                              if removed else ""))
    return ";".join(parts) + "。"


@validate_call
def etf_holding_changes(conn, etf: Etf, date: Date = None, n: Annotated[int, Field(ge=1, le=20)] = 10) -> dict:
    """主動式 ETF 與前一個揭露日相比的持股變化。

    分四類:加碼(原有持股、張數增加)、減碼(原有持股、張數減少)、新建倉(前一揭露日沒有的新持股,
    不算加碼)、出清(本次揭露日已沒有)。加碼與減碼各列張數變化最大的前 n 檔。回答請以「摘要」為準。
    """
    day = _resolve_date(conn, "holding", date, "etf = ?", (etf,))
    if day is None:
        return _empty(f"{etf} 在 {date} 之前沒有持股資料")
    prev = conn.execute("SELECT MAX(data_date) FROM holding WHERE etf = ? AND data_date < ?", (etf, day)).fetchone()[0]
    if prev is None:
        return _empty(f"{etf} 在 {day} 之前沒有可比較的揭露日", data_dates=[day])
    cur = {r["code"]: r for r in conn.execute("SELECT * FROM holding WHERE etf = ? AND data_date = ?", (etf, day))}
    old = {r["code"]: r for r in conn.execute("SELECT * FROM holding WHERE etf = ? AND data_date = ?", (etf, prev))}

    def item(r, **extra):
        return {"code": r["code"], "name": r["name"], **_holding_units(r), **extra}

    added = [item(cur[c], 權重=cur[c]["weight"]) for c in cur.keys() - old.keys()]
    removed = [item(old[c], 原權重=old[c]["weight"]) for c in old.keys() - cur.keys()]
    changed = []
    for c in cur.keys() & old.keys():
        diff = cur[c]["shares"] - old[c]["shares"]
        if diff:
            u = _holding_units(cur[c])
            changed.append({"code": c, "name": cur[c]["name"], "單位": u["單位"],
                            "增減": diff if u["單位"] == "口" else _lots(diff),
                            "增減股數": diff, "權重": cur[c]["weight"]})
    changed.sort(key=lambda x: x["增減股數"])
    for x in changed:
        del x["增減股數"]
    increased = [x for x in reversed(changed) if x["增減"] > 0]
    decreased = [x for x in changed if x["增減"] < 0]
    funds = {r["data_date"]: r for r in conn.execute(
        "SELECT * FROM fund_day WHERE etf = ? AND data_date IN (?, ?)", (etf, prev, day))}
    units = None
    if day in funds and prev in funds and funds[day]["units"] and funds[prev]["units"]:
        units = {"流通單位數": funds[day]["units"], "較前日增減": funds[day]["units"] - funds[prev]["units"]}
    return {"etf": etf, "name": ETF_NAMES[etf], "data_dates": [prev, day], **_date_note(date, day),
            "摘要": _changes_summary(etf, prev, day, increased, decreased, added, removed),
            "加碼": increased[:n], "減碼": decreased[:n], "新建倉": added, "出清": removed,
            "受益權單位": units, "source": "holding, fund_day",
            "note": "各投信揭露時間不同,data_dates 是這檔 ETF 實際比較的兩個揭露日;現金申贖不影響持股張數"}


@validate_call
def etf_holders(conn, stock: Stock, date: Date = None) -> dict:
    """哪幾檔主動式 ETF 持有這檔股票、權重與張數。stock 可填名稱或代號。每檔 ETF 用它自己不晚於 date 的最新揭露日。"""
    if CODE_RE.match(stock.strip()):
        code = stock.strip()
    else:
        found = _resolve_stock(conn, stock)
        if isinstance(found, dict):
            return found
        code = found[0]
    rows, stock_name = [], None
    for etf, name in ETF_NAMES.items():
        day = _resolve_date(conn, "holding", date, "etf = ?", (etf,))
        if day is None:
            continue
        r = conn.execute("SELECT * FROM holding WHERE etf = ? AND data_date = ? AND code = ?",
                         (etf, day, code)).fetchone()
        if r:
            stock_name = r["name"]
            rows.append({"etf": etf, "etf_name": name, "data_date": day, "權重%": r["weight"],
                         **_holding_units(r)})
    if not rows:
        return _empty(f"沒有主動式 ETF 持有 {code}(查 {len(ETF_NAMES)} 檔)")
    rows.sort(key=lambda x: -x["權重%"])
    top = rows[0]
    summary = (f"共 {len(rows)} 檔主動式 ETF 持有{stock_name}({code});權重最高為 {top['etf']} {top['etf_name']} "
               f"{top['權重%']}%({top['data_date']} 揭露)。各 ETF 揭露日不同,資料日期見每列 data_date。")
    return {"code": code, "name": stock_name, "摘要": summary, "rows": rows, "source": "holding",
            "note": "各 ETF 揭露日不同,見每列 data_date"}


TOOLS = [find_stock, stock_institutional, stock_margin, top_institutional,
         market_summary, etf_holding_changes, etf_holders]
