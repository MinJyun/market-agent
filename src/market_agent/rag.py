"""v1 文件搜尋(RAG 的「檢索」那一半):主動式 ETF 公開說明書 → 切段 → 向量 + 關鍵字索引(Postgres/pgvector)。

流程(見 docs/spec-v1.md):
1. pdftotext 逐頁抽文字,去掉每頁重複出現的頁首頁尾。
2. 依空行切段落,合併成不超過 CHUNK_CHARS 字的 chunk,不跨頁(才能標出處頁碼)。
3. 每個 chunk 存兩種索引:
   - 向量:bge-m3(Ollama)產生 1024 維向量,用 cosine 距離找語意相近的段落。
   - 關鍵字:中文沒有空格斷詞,Postgres 內建全文檢索切不開,所以先在 Python 把中文切成
     「相鄰兩字」(bigram),再存成 tsvector。
4. 關鍵字排序有兩版:Postgres 內建 ts_rank,與在 Python 算的 BM25(多了 IDF,常見詞權重低)。
5. 混合搜尋用 RRF(Reciprocal Rank Fusion)合併向量與關鍵字的排名:只看名次不看分數,
   因為 cosine 距離和關鍵字分數的尺度不同,不能直接相加。

建索引:uv run market-agent-index         (需先 docker compose up -d,且 Ollama 在跑)
試搜尋:uv run market-agent-index --search "經理費多少" --etf 00981A --mode hybrid_bm25
"""

import argparse
import math
import os
import re
import subprocess
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import ollama
import psycopg
from pgvector.psycopg import register_vector

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DSN = "postgresql://market:market@127.0.0.1:5433/market"
EMBED_MODEL = "bge-m3"
EMBED_DIM = 1024
CHUNK_CHARS = 600
RRF_K = 60          # RRF 常用值;名次越後面,分數差距越小
CANDIDATES = 20     # 混合搜尋時,兩邊各取前幾名來合併

# 三層標題:壹、(大)> 一、(中)> (一)(小)。遇到任一層標題就另起一段,段落只屬於一個小節
HEADING_LEVELS = [
    re.compile(r"^(?:[壹貳參肆伍陸柒捌玖拾]+、|【[^】]{2,20}】)"),
    re.compile(r"^[一二三四五六七八九十]+、"),
    re.compile(r"^[（(][一二三四五六七八九十]+[）)]"),
]
CJK_RE = re.compile(r"[一-鿿]+|[A-Za-z0-9]+(?:\.[0-9]+)?")


@dataclass
class Chunk:
    etf: str
    page: int        # PDF 第幾頁(從 1 起算),不是文件印的頁碼
    section: str     # 標題路徑,例如「壹、【基金概況】 > 一、基金簡介 > （三）基金成立時間…」
    content: str


# ---------- 1. 抽文字與切段 ----------

def pdf_pages(path: Path) -> list[str]:
    text = subprocess.run(["pdftotext", "-layout", str(path), "-"],
                          capture_output=True, text=True, check=True).stdout
    pages = text.split("\f")
    return pages[:-1] if pages and not pages[-1].strip() else pages


def _clean_line(line: str) -> str:
    return re.sub(r"\s+", " ", line).strip()


def skip_page(page: str) -> bool:
    """不建索引的頁面(第一輪評測發現它們排在前面、擠掉真正的答案):
    - 目錄頁:每個主題名稱都在上面,任何問題都很像它。
    - 信託契約與範本的對照表(表頭「條 項 款」):兩欄並排,抽出的文字左右交錯,
      內容又和「貳、證券投資信託契約主要內容」重複。
    """
    head = "\n".join(page.strip().splitlines()[:3])
    return bool(re.search(r"目\s*錄", head) or re.search(r"條\s+項\s+款", page))


def _heading_level(line: str) -> int | None:
    for level, pattern in enumerate(HEADING_LEVELS):
        if pattern.match(line):
            return level
    return None


COVER_RE = re.compile(r"^(封面|封裏)")


def _cover_heading_level(line: str, page_label: str) -> int | None:
    """封面、封裏是「項目:內容」的清單,不套用一般的標題規則(v1.2,見 docs/spec-v2.md 第十節)。

    - 「一、基金名稱:統一…」冒號後面有內容,是內文不是標題。
    - 換行斷開的「【基金概況】一、（八）之說明」不能當大標題,所以這裡不認【】。
    - 封裏上沒有冒號的短行(「基金保管機構」「證券投資信託事業」)是機構名稱的小標題,
      讓每個機構各自成一段,模型才不會把同一段裡的另一個「名稱:」拿來回答。
    """
    label_only = "：" not in line.rstrip("：")
    if not label_only:
        return None
    if HEADING_LEVELS[1].match(line):
        return 1
    if HEADING_LEVELS[2].match(line):
        return 2
    short_label = len(line) <= 20 or line.endswith("：")  # 「…申訴之管道：」這種以冒號結尾的長標題也算
    if page_label == "封裏" and short_label and re.search(r"[一-鿿]{2}", line) and not re.search(r"[，。]", line):
        return 1
    return None


def chunk_document(etf: str, pages: list[str], max_chars: int = CHUNK_CHARS) -> list[Chunk]:
    """逐行處理:遇到標題就另起一段;段落超過 max_chars 或換頁也另起一段。
    v1 只認大標題,v1.1 改成三層標題(見 docs/spec-v1.md 第十一節),v1.2 封面、封裏另外處理。"""
    per_page = [[] if skip_page(p) else [_clean_line(l) for l in p.splitlines()] for p in pages]
    # 出現在超過一半頁面的行視為頁首頁尾(例如基金名稱);純數字的行(頁碼)也去掉
    seen = Counter(line for lines in per_page for line in set(lines) if line)
    boilerplate = {line for line, n in seen.items() if n > len(pages) / 2}

    chunks: list[Chunk] = []
    path = ["", "", ""]  # 目前所在的三層標題
    page_label = ""  # 「封面」「封裏」;之後遇到一般大標題就清掉
    for page_no, lines in enumerate(per_page, start=1):
        top = [l for l in lines if l and l not in boilerplate][:3]  # 封面第一行是基金名稱,「封面」在第三行
        if m := next(filter(None, (COVER_RE.match(l) for l in top)), None):
            page_label = m.group(1)
            path = [page_label, "", ""]
        buf: list[str] = []
        has_body = False  # 段落裡是否已有標題以外的內文
        buf_path = " > ".join(h for h in path if h)

        def flush():
            nonlocal buf, has_body
            if buf:
                chunks.append(Chunk(etf, page_no, buf_path, "\n".join(buf)))
                buf, has_body = [], False

        for line in lines:
            if not line or line in boilerplate or line.isdigit():
                continue
            if page_label and COVER_RE.match(line):
                continue  # 「封面 公開說明書」「封裏」本身不是內容
            level = _heading_level(line)
            if page_label:
                if level == 0 and not line.startswith("【"):
                    page_label = ""  # 進入正文(「壹、」)
                else:
                    level = _cover_heading_level(line, page_label)
            if level is not None:
                if has_body:  # 連續標題(例如「二、」緊接「(一)」)不切開,避免只有標題的碎段
                    flush()
                path[level] = line[:30]
                for lower in range(level + 1, len(path)):
                    path[lower] = ""
                buf_path = " > ".join(h for h in path if h)
            # 單行太長(多半是表格)就硬切
            for piece in (line[i:i + max_chars] for i in range(0, len(line), max_chars)):
                if buf and sum(len(x) + 1 for x in buf) + len(piece) > max_chars:
                    flush()
                buf.append(piece)
                has_body = has_body or level is None
        flush()
    return chunks


def _index_text(c: Chunk) -> str:
    """建索引用的文字:標題路徑 + 內文。同一小節後面幾段沒有標題那一行,靠路徑補上主題。"""
    return f"{c.section}\n{c.content}"


# ---------- 2. 關鍵字:中文 bigram ----------

def tokens(text: str) -> list[str]:
    """中文切成相鄰兩字,英數字整個當一個詞(轉小寫)。例:「經理費率 0.9%」→ 經理 理費 費率 0.9"""
    out = []
    for run in CJK_RE.findall(text):
        if run[0].isascii():
            out.append(run.lower())
        elif len(run) == 1:
            out.append(run)
        else:
            out.extend(run[i:i + 2] for i in range(len(run) - 1))
    return out


def _quote(tok: str) -> str:
    return "'" + tok.replace("'", "''") + "'"


def to_tsvector_literal(text: str) -> str:
    """自己組 tsvector 字串(含位置),不經過 Postgres 的斷詞器。"""
    positions: dict[str, list[int]] = {}
    for i, tok in enumerate(tokens(text)[:16000], start=1):  # tsvector 位置上限 16383
        positions.setdefault(tok, []).append(i)
    return " ".join(f"{_quote(t)}:{','.join(map(str, ps))}" for t, ps in positions.items())


def to_tsquery_literal(query: str) -> str | None:
    toks = list(dict.fromkeys(tokens(query)))
    return " | ".join(_quote(t) for t in toks) or None


# ---------- 3. 向量 ----------

def embed(texts: list[str], client: ollama.Client | None = None) -> list[list[float]]:
    client = client or ollama.Client()
    return client.embed(model=EMBED_MODEL, input=texts).embeddings


# ---------- 4. 資料庫 ----------

def connect(dsn: str | None = None) -> psycopg.Connection:
    conn = psycopg.connect(dsn or os.environ.get("DATABASE_URL", DEFAULT_DSN), autocommit=True, connect_timeout=3)
    conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
    register_vector(conn)
    return conn


def build_index(conn: psycopg.Connection, pdf_dir: Path, batch: int = 32) -> dict[str, int]:
    """整個重建(DROP 再建),同一份資料跑幾次結果都一樣。"""
    conn.execute("DROP TABLE IF EXISTS chunks")
    conn.execute(f"""
        CREATE TABLE chunks (
            id serial PRIMARY KEY,
            etf text NOT NULL,
            page int NOT NULL,
            section text NOT NULL,
            content text NOT NULL,
            tokens tsvector NOT NULL,
            embedding vector({EMBED_DIM}) NOT NULL
        )""")
    client = ollama.Client()
    counts = {}
    for pdf in sorted(pdf_dir.glob("*.pdf")):
        etf = pdf.stem
        chunks = chunk_document(etf, pdf_pages(pdf))
        for i in range(0, len(chunks), batch):
            part = chunks[i:i + batch]
            vectors = embed([_index_text(c) for c in part], client)
            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO chunks (etf, page, section, content, tokens, embedding) "
                    "VALUES (%s, %s, %s, %s, %s::tsvector, %s)",
                    [(c.etf, c.page, c.section, c.content, to_tsvector_literal(_index_text(c)), v)
                     for c, v in zip(part, vectors)])
        counts[etf] = len(chunks)
        print(f"{etf}: {len(chunks)} 段", flush=True)
    conn.execute("CREATE INDEX ON chunks USING hnsw (embedding vector_cosine_ops)")
    conn.execute("CREATE INDEX ON chunks USING gin (tokens)")
    conn.execute("ANALYZE chunks")
    return counts


def _vector_ids(conn, query_vec, etf, n) -> list[int]:
    sql = "SELECT id FROM chunks {} ORDER BY embedding <=> %s::vector LIMIT %s"
    where, params = ("WHERE etf = %s", [etf]) if etf else ("", [])
    return [r[0] for r in conn.execute(sql.format(where), [*params, query_vec, n])]


def _keyword_ids(conn, query, etf, n) -> list[int]:
    tsq = to_tsquery_literal(query)
    if not tsq:
        return []
    sql = ("SELECT id FROM chunks WHERE tokens @@ %s::tsquery {} "
           "ORDER BY ts_rank(tokens, %s::tsquery) DESC, id LIMIT %s")
    where, params = ("AND etf = %s", [etf]) if etf else ("", [])
    return [r[0] for r in conn.execute(sql.format(where), [tsq, *params, tsq, n])]


_CORPUS: dict[int, tuple] = {}  # 每個連線快取一份 BM25 統計;重建索引後要開新連線


def _bm25_corpus(conn):
    """BM25 需要整個語料的統計(每個詞出現在幾段、平均段長),一次載入記憶體(幾百段,很小)。"""
    key = id(conn)
    if key not in _CORPUS:
        docs = [(id_, etf, Counter(tokens(f"{section}\n{content}")))  # 與 _index_text 一致
                for id_, etf, section, content in conn.execute("SELECT id, etf, section, content FROM chunks")]
        df = Counter(tok for _, _, tf in docs for tok in tf)
        avg_len = sum(sum(tf.values()) for _, _, tf in docs) / max(len(docs), 1)
        _CORPUS[key] = (docs, df, avg_len)
    return _CORPUS[key]


def _bm25_ids(conn, query, etf, n, k1: float = 1.2, b: float = 0.75) -> list[int]:
    """BM25:和 ts_rank 的差別是有 IDF —— 越少段落出現的詞權重越高,
    「基金」「本基」這種每段都有的 bigram 幾乎不加分。"""
    docs, df, avg_len = _bm25_corpus(conn)
    q_toks = list(dict.fromkeys(tokens(query)))
    N = len(docs)
    idf = {t: math.log(1 + (N - df[t] + 0.5) / (df[t] + 0.5)) for t in q_toks if df[t]}
    scored = []
    for id_, doc_etf, tf in docs:
        if etf and doc_etf != etf:
            continue
        length = sum(tf.values())
        s = sum(w * tf[t] * (k1 + 1) / (tf[t] + k1 * (1 - b + b * length / avg_len))
                for t, w in idf.items() if tf[t])
        if s > 0:
            scored.append((s, id_))
    return [id_ for _, id_ in sorted(scored, key=lambda x: (-x[0], x[1]))[:n]]


def _rrf(*rankings: list[int]) -> list[int]:
    scores: dict[int, float] = {}
    for ranked in rankings:
        for rank, id_ in enumerate(ranked, start=1):
            scores[id_] = scores.get(id_, 0) + 1 / (RRF_K + rank)
    return sorted(scores, key=lambda i: (-scores[i], i))


MODES = ["keyword", "bm25", "vector", "hybrid", "hybrid_bm25"]


# 使用者的說法 → 公開說明書的正式用語(v1.4,見 docs/spec-v2.md 第十一節)。
# 依公開說明書封裏與基金簡介的固定用語整理,不是依個別題目補。
SYNONYMS = {
    "投信": "證券投資信託事業 經理公司", "經理公司": "證券投資信託事業", "基金公司": "證券投資信託事業 經理公司",
    "保管銀行": "基金保管機構", "託管銀行": "基金保管機構", "託管": "保管機構",
    "會計師": "簽證會計師", "比較基準": "績效指標", "基準指數": "績效指標", "benchmark": "績效指標",
    "管理費": "經理費", "配息": "收益分配", "操盤": "基金經理人",
}


def expand_query(query: str) -> str:
    """查詢裡有口語說法時,補上正式用語;關鍵字與向量搜尋都用擴充後的字串。"""
    extra = [formal for word, formal in SYNONYMS.items() if word in query.lower()]
    return " ".join([query, *extra])


def search(conn, query: str, etf: str | None = None, k: int = 5, mode: str = "hybrid_bm25",
           client: ollama.Client | None = None) -> list[dict]:
    """回傳前 k 段,含 etf、page、section、content、rank。mode:
    keyword(Postgres ts_rank)/ bm25 / vector / hybrid(vector + ts_rank)/ hybrid_bm25(vector + BM25)"""
    query = expand_query(query)
    if mode == "keyword":
        ids = _keyword_ids(conn, query, etf, k)
    elif mode == "bm25":
        ids = _bm25_ids(conn, query, etf, k)
    else:
        vec = embed([query], client)[0]
        if mode == "vector":
            ids = _vector_ids(conn, vec, etf, k)
        elif mode == "hybrid":
            ids = _rrf(_vector_ids(conn, vec, etf, CANDIDATES), _keyword_ids(conn, query, etf, CANDIDATES))[:k]
        elif mode == "hybrid_bm25":
            ids = _rrf(_vector_ids(conn, vec, etf, CANDIDATES), _bm25_ids(conn, query, etf, CANDIDATES))[:k]
        else:
            raise ValueError(f"未知的 mode:{mode}")
    if not ids:
        return []
    rows = {r[0]: r for r in conn.execute(
        "SELECT id, etf, page, section, content FROM chunks WHERE id = ANY(%s)", [ids])}
    return [{"rank": i, "etf": rows[id_][1], "page": rows[id_][2], "section": rows[id_][3],
             "content": rows[id_][4]} for i, id_ in enumerate(ids, start=1)]


SOURCE = "統一投信官網公開說明書(文件修訂日 2026-10-30;這是文件本身的日期,不是基金的成立日或任何基金資料)"


def search_prospectus(conn, query: str, etf: str, k: int = 5, mode: str = "hybrid_bm25",
                      client: ollama.Client | None = None) -> dict:
    """給 MCP 工具用:一定指定 ETF。mode 與 k 由 server 決定(預設值的依據見 docs/spec-v1.md)。"""
    indexed = [r[0] for r in conn.execute("SELECT DISTINCT etf FROM chunks ORDER BY etf")]
    if etf not in indexed:
        return {"etf": etf, "results": [], "note": f"查無資料:目前只有 {'、'.join(indexed)} 的公開說明書"}
    results = search(conn, query, etf, k, mode, client)
    return {
        "etf": etf, "source": SOURCE,
        "results": [{"page": r["page"], "section": r["section"], "content": r["content"]} for r in results],
        # v1.1 評測發現模型會把「經理公司」當成保管機構、把投信公司設立日當成基金成立日,所以加第二句
        "note": "以下是公開說明書原文段落,依相關程度排序。只能根據段落內容回答並註明頁碼;"
                "段落裡沒有答案就說公開說明書中沒找到,不要推測。"
                "注意段落描述的對象:公開說明書裡同時有「本基金」「經理公司(投信)」「基金保管機構(銀行)」,"
                "只採用講到使用者所問對象的句子,對象不同就不能拿來回答。",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="建立公開說明書索引,或試搜尋")
    parser.add_argument("--pdf-dir", default=str(ROOT / "data" / "pdf"))
    parser.add_argument("--search", help="不建索引,改成搜尋這句話")
    parser.add_argument("--etf")
    parser.add_argument("--mode", default="hybrid_bm25", choices=MODES)
    parser.add_argument("-k", type=int, default=5)
    args = parser.parse_args()
    conn = connect()
    if args.search:
        for r in search(conn, args.search, args.etf, args.k, args.mode):
            print(f"#{r['rank']} {r['etf']} p.{r['page']} [{r['section']}]\n{r['content'][:200]}\n")
    else:
        counts = build_index(conn, Path(args.pdf_dir))
        print(f"完成:{sum(counts.values())} 段")


if __name__ == "__main__":
    main()
