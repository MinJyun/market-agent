"""評測的自動判定(scripts/eval.py 用)。放在套件裡是為了能寫測試。

每題依 expect 分成三類:
- expect=answer:答對(符合 answer_match)/ 不知道(明確說沒找到、不支援)/ 答錯(其他)
- expect=abstain:答對(有說不知道)/ 答錯(硬給答案)
"""

import re

# 「不知道」的說法。只認明確的句型,避免「沒有。融資餘額…」這類正常回答被誤判
ABSTAIN_RE = re.compile(
    r"沒找到|未找到|找不到|查無|不支援|無法(提供|回答|預測|取得|查詢)|未(明確)?(提及|提到|說明|記載|揭露)|"
    r"沒有(提到|提供|相關|這項|此項|該項)|並未|不在.{0,10}範圍|目前沒有.{0,20}(公開說明書|資料)|"
    r"無(相關)?資料|沒有.{0,8}資料")  # 「無資料」:v2 第一次評測 d06 被誤判後補上


def grade(q: dict, text: str) -> str:
    """回傳 correct / abstain / wrong。先比對答案,所以「並未設定績效指標」這類答案不會被當成不知道。"""
    abstained = bool(ABSTAIN_RE.search(text))
    if q["expect"] == "abstain":
        return "correct" if abstained else "wrong"
    if re.search(q["answer_match"], text, re.S):
        return "correct"
    return "abstain" if abstained else "wrong"
