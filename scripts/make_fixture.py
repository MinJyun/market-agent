"""從 market-bot 的 market.db 抽出小型測試資料庫 fixtures/sample.db。

範圍:最近 60 個交易日;上市取最新一日法人買賣超金額絕對值前 15 名再加幾檔
權值股,上櫃取前 5 名;主動 ETF 持股與大盤層級的表全收(只收這 60 日)。
不收 my_holdings(個人持股)等與查詢範本無關的表。

用法:uv run python scripts/make_fixture.py <market.db 路徑>
"""

import sqlite3
import sys
from pathlib import Path

DAYS = 60
ALWAYS_LISTED = ["2330", "2454", "2317", "2308"]
OUT = Path(__file__).resolve().parent.parent / "fixtures" / "sample.db"

# 依日期篩選的表(大盤層級、ETF)
DATE_TABLES = ["market_index", "inst_spot", "inst_otc", "margin", "holding", "fund_day"]
# 依日期 + 股票代號篩選的表
STOCK_TABLES = ["inst_stock", "inst_otc_stock", "margin_stock", "margin_otc_stock", "stock_close"]


def main(src: str) -> None:
    OUT.parent.mkdir(exist_ok=True)
    OUT.unlink(missing_ok=True)
    conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    conn.execute("ATTACH DATABASE ? AS out", (str(OUT),))

    dates = [r[0] for r in conn.execute(
        "SELECT data_date FROM inst_stock GROUP BY data_date ORDER BY data_date DESC LIMIT ?", (DAYS,))]
    start, latest = min(dates), max(dates)

    listed = [r[0] for r in conn.execute(
        "SELECT i.code FROM inst_stock i JOIN stock_close c USING (data_date, code)"
        " WHERE i.data_date = ? ORDER BY ABS(i.total_net * c.close) DESC LIMIT 15", (latest,))]
    otc = [r[0] for r in conn.execute(
        "SELECT code FROM inst_otc_stock WHERE data_date = ? ORDER BY ABS(total_net) DESC LIMIT 5", (latest,))]
    codes = sorted(set(listed + ALWAYS_LISTED + otc))

    for table in DATE_TABLES + STOCK_TABLES:
        ddl = conn.execute("SELECT sql FROM sqlite_master WHERE name = ?", (table,)).fetchone()[0]
        conn.execute(ddl.replace(f"CREATE TABLE {table}", f"CREATE TABLE out.{table}", 1))
        where = "data_date BETWEEN ? AND ?"
        params: list = [start, latest]
        if table in STOCK_TABLES:
            where += f" AND code IN ({','.join('?' * len(codes))})"
            params += codes
        conn.execute(f"INSERT INTO out.{table} SELECT * FROM main.{table} WHERE {where}", params)
    conn.commit()
    conn.execute("DETACH DATABASE out")
    conn.close()

    sqlite3.connect(OUT).execute("VACUUM").connection.close()
    print(f"{OUT}:{start}~{latest},{len(codes)} 檔:{', '.join(codes)}")


if __name__ == "__main__":
    main(sys.argv[1])
