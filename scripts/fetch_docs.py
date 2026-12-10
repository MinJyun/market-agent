"""下載主動式 ETF 公開說明書到 data/pdf/(不進 git,著作權屬各投信)。

目前只有統一投信 3 檔:官網提供固定網址的 zip,內含一份 PDF。
其他投信的下載連結由網頁程式產生,要手動下載後放進 data/pdf/<代號>.pdf。

用法:uv run python scripts/fetch_docs.py
"""

import http.cookiejar
import io
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE = "https://www.ezmoney.com.tw/docUpload/ETF/Prospectus/P-{}.zip"
SOURCES = {"00981A": "49YTW", "00403A": "63YTW", "00988A": "61YTW"}


def main() -> None:
    out = ROOT / "data" / "pdf"
    out.mkdir(parents=True, exist_ok=True)
    # 網站第一次回 302 並設 cookie,帶著 cookie 重新請求才會拿到檔案
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    opener.addheaders = [("User-Agent", "Mozilla/5.0")]
    for etf, code in SOURCES.items():
        data = opener.open(BASE.format(code), timeout=60).read()
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            pdfs = [n for n in zf.namelist() if n.lower().endswith(".pdf")]
            if len(pdfs) != 1:
                raise SystemExit(f"{etf}: zip 內應該只有一份 PDF,實際 {len(pdfs)} 份")
            (out / f"{etf}.pdf").write_bytes(zf.read(pdfs[0]))  # 不用 zip 內的檔名,避免路徑問題
        print(f"{etf}: {len(data):,} bytes → data/pdf/{etf}.pdf")


if __name__ == "__main__":
    main()
