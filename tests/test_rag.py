"""rag.py 的測試。

前半段是純函式(切段、bigram),不需要外部服務。
後半段需要 Postgres(docker compose up -d)、Ollama(bge-m3)與已建好的索引,沒有就略過。
"""

import pytest

from market_agent import rag

FOOTER = "統一台股增長主動式 ETF"


def _page(*lines: str) -> str:
    return "\n".join(lines) + f"\n\n      {FOOTER}\n   7\n"


# ---------- 切段 ----------

def test_tokens_bigram_and_ascii():
    assert rag.tokens("經理費率 0.9% ETF") == ["經理", "理費", "費率", "0.9", "etf"]
    assert rag.tokens("費") == ["費"]
    assert rag.tokens("?!") == []


def test_tsvector_literal_keeps_positions_and_escapes_quotes():
    assert rag.to_tsvector_literal("經理經理") == "'經理':1,3 '理經':2"
    assert rag.to_tsquery_literal("a'b") == "'a' | 'b'"
    assert rag.to_tsquery_literal("??") is None


def test_skip_toc_and_contract_comparison_pages():
    assert rag.skip_page("        目       錄\n壹、基金概況   5")
    assert rag.skip_page("內容\n條 項 款 內容 說明\n...")
    assert not rag.skip_page("壹、基金概況\n一、基金名稱")


def test_chunk_removes_footer_and_keeps_page_and_section():
    pages = [_page("壹、【基金概況】", "", "經理費 1.20%")] + [_page("內文")] * 2 + [_page("貳、【契約】", "", "保管費 0.12%")]
    chunks = rag.chunk_document("00981A", pages)
    assert all(FOOTER not in c.content and "\n7" not in c.content for c in chunks)
    first = chunks[0]
    assert (first.page, first.section) == (1, "壹、【基金概況】")
    assert "經理費 1.20%" in first.content
    last = chunks[-1]
    assert (last.page, last.section) == (4, "貳、【契約】")


def test_chunk_splits_on_three_heading_levels_with_path():
    pages = [_page("壹、【基金概況】", "二、基金性質：", "（一）設立依據：", "依據證券投資信託及顧問法。",
                   "（三）基金成立時間：本基金成立於 114 年 5 月 15 日")] + [_page("內文")] * 2
    chunks = rag.chunk_document("00981A", pages)
    # 連續標題(壹、二、(一))不切開,和第一段內文合在一起
    assert chunks[0].content.startswith("壹、【基金概況】\n二、基金性質：\n（一）設立依據：")
    assert chunks[0].section == "壹、【基金概況】 > 二、基金性質： > （一）設立依據："
    # 下一個小標題另起一段,路徑換成新的小標題
    founded = next(c for c in chunks if "114 年 5 月 15 日" in c.content)
    last = founded.section.split(" > ")[-1]
    assert last.startswith("（三）基金成立時間") and len(last) == 30  # 標題只取前 30 字
    assert "設立依據" not in founded.content


def test_cover_pages_use_item_list_rules():
    # v1.2:封面的「三、…請參閱 壹、」換行後剩「【基金概況】…」,不能當大標題;
    # 封裏每個機構各自一段(t14 把經理公司當成保管機構)
    pages = [_page("統一台股增長主動式 ETF 基金", "封面 公開說明書", "一、基金名稱：統一台股增長",
                   "三、基本投資方針：請參閱 壹、", "【基金概況】一、（八）之說明", "五、投資地區：本基金投資於中華民國地區"),
             _page("封裏", "證券投資信託事業", "名稱：統一證券投資信託股份有限公司",
                   "基金保管機構", "名稱：彰化商業銀行股份有限公司", "地址：台北市中山北路二段五十七號"),
             _page("壹、【基金概況】", "一、基金簡介", "內文")]
    chunks = rag.chunk_document("00981A", pages)
    cover = next(c for c in chunks if "投資地區" in c.content)
    assert cover.section == "封面" and "一、基金名稱" in cover.content
    custodian = next(c for c in chunks if "彰化商業銀行" in c.content)
    assert custodian.section == "封裏 > 基金保管機構" and "統一證券投資信託" not in custodian.content
    assert chunks[-1].section == "壹、【基金概況】 > 一、基金簡介"  # 進入正文後恢復一般規則


def test_index_text_includes_heading_path():
    c = rag.Chunk("00981A", 13, "壹、【基金概況】 > （三）基金成立時間", "本基金成立於 114 年 5 月 15 日")
    assert rag._index_text(c).startswith("壹、【基金概況】 > （三）基金成立時間\n")


def test_chunk_never_crosses_pages_and_respects_max_chars():
    long_para = "字" * 1500
    pages = [_page("壹、【基金概況】", "", long_para), _page("下一頁")]
    chunks = rag.chunk_document("00981A", pages, max_chars=600)
    assert all(len(c.content) <= 600 for c in chunks)
    assert {c.page for c in chunks if "字" in c.content} == {1}
    assert any(c.page == 2 and c.content == "下一頁" for c in chunks)


# ---------- 需要資料庫與 Ollama ----------

@pytest.fixture(scope="module")
def conn():
    try:
        c = rag.connect()
        c.execute("SELECT 1 FROM chunks LIMIT 1")
        rag.embed(["測試"])
    except Exception as e:
        pytest.skip(f"需要 Postgres、Ollama 與索引:{e}")
    return c


def test_search_prospectus_finds_fee_table(conn):
    out = rag.search_prospectus(conn, "經理費怎麼收", "00981A", k=5)
    assert any(r["page"] == 34 and "1.20%" in r["content"] for r in out["results"])
    assert out["source"] and "頁碼" in out["note"]


def test_search_prospectus_unindexed_etf(conn):
    out = rag.search_prospectus(conn, "經理費", "00990A")
    assert out["results"] == [] and out["note"].startswith("查無資料")


def test_search_filters_by_etf(conn):
    assert {r["etf"] for r in rag.search(conn, "基金經理人", "00403A", 5, "hybrid")} == {"00403A"}


def test_expand_query_adds_formal_terms():
    # v1.4:使用者說「投信、保管銀行」,公開說明書寫「證券投資信託事業、基金保管機構」
    assert rag.expand_query("00981A 的保管銀行是哪一家") == "00981A 的保管銀行是哪一家 基金保管機構"
    assert "證券投資信託事業" in rag.expand_query("經理公司是誰")
    assert rag.expand_query("經理費多少") == "經理費多少"  # 沒有口語說法就不動
