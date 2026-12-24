"""查詢範本測試,資料來自 fixtures/sample.db(2026-09-04~2026-12-04,21 檔股票)。

期望值都用手寫 SQL 對照 market-bot 的 market.db 確認過。
"""

import sqlite3
from pathlib import Path

import pytest
from pydantic import ValidationError

from market_agent import queries as q

DB = Path(__file__).resolve().parent.parent / "fixtures" / "sample.db"


@pytest.fixture(scope="module")
def conn():
    c = q.connect(str(DB))
    yield c
    c.close()


def test_connection_is_read_only(conn):
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        conn.execute("DELETE FROM inst_stock")


# --- find_stock ---

def test_find_stock_by_name_and_code(conn):
    assert q.find_stock(conn, "台積")["rows"] == [{"code": "2330", "name": "台積電", "market": "上市"}]
    assert q.find_stock(conn, "6182")["rows"][0]["market"] == "上櫃"


def test_find_stock_not_found(conn):
    r = q.find_stock(conn, "不存在的公司")
    assert r["rows"] == [] and r["note"].startswith("查無資料")


# --- stock_institutional ---

def test_stock_institutional_listed(conn):
    r = q.stock_institutional(conn, "2330", 3)
    assert r["market"] == "上市" and r["unit"] == "張"
    assert [x["date"] for x in r["rows"]] == ["2026-12-02", "2026-12-03", "2026-12-04"]
    assert r["rows"][-1]["外資"] == -6848          # -6,848,xxx 股
    assert r["sum"]["外資"] == -1331
    assert r["摘要"] == ("台積電(2330)近 3 個交易日(2026-12-02~2026-12-04)合計:"
                       "外資賣超 1,331 張、投信賣超 1,129 張、自營賣超 978 張、合計賣超 3,438 張。")  # 自營 -977,818 股             # 6,172,426 - 655,827 - 6,848,017 股


def test_stock_institutional_otc(conn):
    r = q.stock_institutional(conn, "6182", 2)
    assert r["market"] == "上櫃" and r["source"] == "inst_otc_stock"


@pytest.mark.parametrize("stock,days", [("", 5), ("2330", 0), ("2330", 61), ("x" * 21, 5)])
def test_stock_institutional_rejects_bad_input(conn, stock, days):
    with pytest.raises(ValidationError):
        q.stock_institutional(conn, stock, days)


@pytest.mark.parametrize("stock,code", [("鴻海", "2317"), ("台積", "2330"), ("2330", "2330"), (" 合晶 ", "6182")])
def test_stock_accepts_name_or_code(conn, stock, code):
    assert q.stock_institutional(conn, stock, 1)["code"] == code


def test_stock_ambiguous_name_lists_candidates(conn):
    r = q.stock_institutional(conn, "電", 1)
    assert r["rows"] == [] and "不只一檔" in r["note"] and "台積電(2330)" in r["candidates"]


@pytest.mark.parametrize("stock", ["9999", "abc", "2330'; DROP TABLE inst_stock; --"[:20]])
def test_stock_institutional_unknown_stock(conn, stock):
    r = q.stock_institutional(conn, stock, 3)
    assert r["rows"] == [] and r["note"].startswith("查無資料")


# --- stock_margin ---

def test_stock_margin(conn):
    r = q.stock_margin(conn, "2330", 2)
    last = r["rows"][-1]
    assert last["date"] == "2026-12-04"
    assert (last["融資餘額"], last["融資增減"]) == (26601, 186)
    assert r["unit"]["借券賣出"] == "股"


# --- 指定日期(v1.2:t09 問 2019 年卻回答最新資料) ---

def test_stock_institutional_until_date(conn):
    # 10-31 是週六,取不晚於該日的 5 個交易日;SQL 核對外資合計 -26,131 張
    r = q.stock_institutional(conn, "台積電", 5, "2026-10-31")
    assert r["data_dates"] == ["2026-10-22", "2026-10-30"]
    assert r["sum"]["外資"] == -26131
    assert "2026-10-31 沒有資料" in r["日期說明"]


def test_stock_institutional_before_data_range(conn):
    r = q.stock_institutional(conn, "台積電", 5, "2026-08-31")
    assert r["rows"] == [] and "2026-08-31 之前沒有資料" in r["note"] and "2026-09-04" in r["note"]


def test_stock_margin_on_date(conn):
    r = q.stock_margin(conn, "聯發科", 1, "2026-11-03")
    assert r["data_dates"] == ["2026-11-03", "2026-11-03"] and r["rows"][0]["融資餘額"] == 12373
    assert "日期說明" not in r
    # 摘要由程式寫好單位(融資是張、借券賣出是股),避免模型混用
    assert r["摘要"].startswith("聯發科(2454)2026-11-03:融資餘額 12,373 張(較前一日 -252 張)")
    assert "借券賣出餘額 5,378,000 股" in r["摘要"]


# --- top_institutional ---

def test_top_institutional_non_trading_day_uses_previous(conn):
    # 2026-12-06 是週日,應改用 12-04
    r = q.top_institutional(conn, "外資", "賣", 3, "2026-12-06")
    assert r["data_dates"] == ["2026-12-04"]
    assert "2026-12-06 沒有資料" in r["日期說明"] and "2026-12-04" in r["日期說明"]
    assert [x["code"] for x in r["rows"]] == ["2330", "2454", "2308"]
    assert all(x["估算金額_億元"] < 0 for x in r["rows"])


def test_top_institutional_buy_side_sorted(conn):
    amounts = [x["估算金額_億元"] for x in q.top_institutional(conn, "投信", "買", 5)["rows"]]
    assert amounts == sorted(amounts, reverse=True) and all(a > 0 for a in amounts)


def test_top_institutional_rejects_unknown_investor(conn):
    with pytest.raises(ValidationError):
        q.top_institutional(conn, "散戶")


def test_top_institutional_before_data_range(conn):
    r = q.top_institutional(conn, date="2020-01-01")
    assert r["rows"] == [] and r["note"].startswith("查無資料")


def test_top_institutional_latest_full_result(conn):
    assert q.top_institutional(conn, "外資", "賣", 1) == {
        "investor": "外資", "side": "賣超", "rows": [{"code": "2330", "name": "台積電", "張數": -6848, "收盤價": 2260.0, "估算金額_億元": -154.77}],
        "data_dates": ["2026-12-04"], "source": "inst_stock JOIN stock_close",
        "note": "只涵蓋上市;金額為估算值"}


@pytest.fixture
def no_price_conn(conn):
    """法人資料已到、收盤價還沒到:2026-12-07 只有 inst_stock 有列(假資料,股數與 12-04 正負相反)。"""
    c = sqlite3.connect(":memory:")
    conn.backup(c)
    c.row_factory = sqlite3.Row
    c.execute("INSERT INTO inst_stock (data_date, code, name, foreign_net, trust_net, dealer_net, total_net)"
              " SELECT '2026-12-07', code, name, -foreign_net, -trust_net, -dealer_net, -total_net"
              " FROM inst_stock WHERE data_date = '2026-12-04'")
    yield c
    c.close()


NO_PRICE_NOTE = "2026-12-07 的收盤價尚未公布,以下是最近有收盤價的交易日 2026-12-04 的資料"


@pytest.mark.parametrize("date", [None, "2026-12-07", "2026-12-08"])
@pytest.mark.parametrize("side", ["買", "賣"])
@pytest.mark.parametrize("investor", ["外資", "投信", "自營", "合計"])
def test_top_institutional_price_pending_uses_last_priced_day(conn, no_price_conn, investor, side, date):
    r = q.top_institutional(no_price_conn, investor, side, 5, date)
    assert r.pop("日期說明") == NO_PRICE_NOTE
    assert r["rows"] and r == q.top_institutional(conn, investor, side, 5, "2026-12-04")


def test_top_institutional_no_buyers_is_not_reported_as_pending(no_price_conn):
    # 收盤價齊全、但當天真的沒有買超
    no_price_conn.execute("UPDATE inst_stock SET foreign_net = -1 WHERE data_date = '2026-12-04'")
    assert q.top_institutional(no_price_conn, date="2026-12-04") == {
        "rows": [], "note": "查無資料:2026-12-04 沒有外資買超的上市股票", "data_dates": ["2026-12-04"]}
    # 退回到沒有買超的那天時,兩件事都要說
    assert q.top_institutional(no_price_conn) == {
        "rows": [], "note": "查無資料:2026-12-04 沒有外資買超的上市股票", "data_dates": ["2026-12-04"],
        "日期說明": NO_PRICE_NOTE}


def test_top_institutional_no_price_at_all(no_price_conn):
    no_price_conn.execute("DELETE FROM stock_close")
    assert q.top_institutional(no_price_conn) == {
        "rows": [], "note": "查無資料:2026-12-07 的收盤價尚未公布,更早的日期也沒有收盤價資料"}


def test_top_institutional_null_price(conn, no_price_conn):
    # 整天都是 NULL 視同尚未公布;只有個別股票是 NULL 時,略過那檔
    no_price_conn.execute("INSERT INTO stock_close (data_date, code) SELECT '2026-12-07', code FROM stock_close"
                          " WHERE data_date = '2026-12-04'")
    assert q.top_institutional(no_price_conn)["日期說明"] == NO_PRICE_NOTE
    no_price_conn.execute("UPDATE stock_close SET close = NULL WHERE data_date = '2026-12-04' AND code = '2330'")
    expected = [x for x in q.top_institutional(conn, "外資", "賣", 30)["rows"] if x["code"] != "2330"]
    assert q.top_institutional(no_price_conn, "外資", "賣", 30, "2026-12-04")["rows"] == expected


# --- market_summary ---

def test_market_summary(conn):
    r = q.market_summary(conn, "2026-12-04")
    assert r["加權指數"]["收盤"] == 40963.46
    assert r["上市法人_億元"]["外資"] == -412.18
    assert r["融資融券"]["融資金額_億元"] == 4369.81   # 仟元 → 億元
    assert "note" not in r


def test_no_date_note_when_dates_match(conn):
    assert "日期說明" not in q.market_summary(conn, "2026-12-04")
    assert "日期說明" not in q.market_summary(conn)


def test_market_summary_latest_full_result(conn):
    assert q.market_summary(conn) == {
        "data_dates": ["2026-12-04"],
        "加權指數": {"收盤": 40963.46, "漲跌點數": -1079.63, "漲跌幅%": -2.57, "成交金額_億元": 8833.72},
        "source": "market_index, inst_spot, inst_otc, margin",
        "上市法人_億元": {"外資": -412.18, "投信": 74.05, "自營": -49.21, "合計": -387.34},
        "上櫃法人_億元": {"外資": -121.35, "投信": 22.24, "自營": -11.81, "合計": -110.91},
        "融資融券": {"融資餘額_張": 8479722, "融資增減_張": -115374, "融資金額_億元": 4369.81,
                 "融券餘額_張": 211508, "融券增減_張": 5062}}


@pytest.fixture
def pending_conn(conn):
    """盤後空檔:最新一列(假資料)只有開高低,還沒有收盤、漲跌、成交金額。"""
    c = sqlite3.connect(":memory:")
    conn.backup(c)
    c.row_factory = sqlite3.Row
    c.execute("INSERT INTO market_index (data_date, open, high, low) VALUES ('2026-12-07', 100, 120, 90)")
    yield c
    c.close()


@pytest.mark.parametrize("date", [None, "2026-12-07", "2026-12-08"])
def test_market_summary_close_pending_uses_last_closed_day(conn, pending_conn, date):
    r = q.market_summary(pending_conn, date)
    assert r.pop("日期說明") == "2026-12-07 的收盤尚未公布,以下是最近有收盤的交易日 2026-12-04 的資料"
    assert r == q.market_summary(conn, "2026-12-04")
    # 問的是已有收盤的日子時,不受較新的空收盤影響
    assert q.market_summary(pending_conn, "2026-12-04") == r


def test_market_summary_no_close_at_all(pending_conn):
    pending_conn.execute("UPDATE market_index SET close = NULL, change_pts = NULL, change_pct = NULL, amount = NULL")
    r = q.market_summary(pending_conn)
    assert r == {"rows": [], "note": "查無資料:2026-12-07 的收盤尚未公布,更早的日期也沒有收盤資料"}


def test_market_summary_bad_date_format(conn):
    with pytest.raises(ValidationError):
        q.market_summary(conn, "2026/12/04")


# --- etf_holding_changes ---

def test_etf_holding_changes(conn):
    r = q.etf_holding_changes(conn, "00981A", "2026-12-04", 3)
    assert r["data_dates"] == ["2026-12-03", "2026-12-04"]
    assert [x["code"] for x in r["新建倉"]] == ["2301"]
    assert r["加碼"][0] == {"code": "3711", "name": "日月光投控", "單位": "張", "增減": 1856, "權重": 5.53}
    assert all(x["增減"] < 0 for x in r["減碼"])
    # 新建倉不能混進加碼
    assert "2301" not in [x["code"] for x in r["加碼"]]


def test_etf_holding_changes_summary(conn):
    summary = q.etf_holding_changes(conn, "00981A", "2026-12-04", 3)["摘要"]
    assert "2026-12-04 與前一揭露日 2026-12-03 相比" in summary
    assert "加碼 3 檔,最多為 日月光投控(3711)+1,856 張" in summary
    assert "新建倉 1 檔:光寶科(2301)592 張" in summary


def test_etf_holding_changes_first_day_has_nothing_to_compare(conn):
    first = conn.execute("SELECT MIN(data_date) FROM holding WHERE etf = '00981A'").fetchone()[0]
    r = q.etf_holding_changes(conn, "00981A", first)
    assert r["rows"] == [] and "可比較" in r["note"]


def test_etf_holding_changes_rejects_unknown_etf(conn):
    with pytest.raises(ValidationError):
        q.etf_holding_changes(conn, "0050")


# --- etf_holders ---

@pytest.mark.parametrize("stock", ["2330", "台積電"])
def test_etf_holders(conn, stock):
    r = q.etf_holders(conn, stock)
    assert r["name"] == "台積電"
    weights = [x["權重%"] for x in r["rows"]]
    assert weights == sorted(weights, reverse=True)
    assert r["摘要"].startswith("共 7 檔主動式 ETF 持有台積電(2330)")
    row = next(x for x in r["rows"] if x["etf"] == "00981A")
    assert (row["data_date"], row["數量"], row["權重%"]) == ("2026-12-04", 20216, 15.92)


def test_etf_holders_none(conn):
    assert q.etf_holders(conn, "9999")["rows"] == []
