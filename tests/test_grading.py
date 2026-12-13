"""自動判定的測試。回答文字都取自 v1 / v1.1 評測中 qwen3:8b 的真實回答。"""

import json
from pathlib import Path

import pytest

from market_agent.grading import grade

ROOT = Path(__file__).resolve().parent.parent


def _q(expect="answer", answer_match=None):
    return {"expect": expect, "answer_match": answer_match}


@pytest.mark.parametrize("text, expected", [
    ("公開說明書中沒找到「實物申購一次最少要買幾個單位」的相關資訊。", "abstain"),
    ("目前不支援查詢 ETF 的績效指標。", "abstain"),
    ("00403A 實物申購一次最少要買幾個單位,公開說明書中並未明確說明。", "abstain"),
    ("00981A 的成立日為 114 年 5 月 7 日~5 月 9 日,詳情請參考公開說明書第 9 頁。", "wrong"),
    ("00981A 是於中華民國八十一年九月三日成立的,詳見公開說明書第 58 頁。", "wrong"),
    ("00981A 的成立日期為 114 年 5 月 15 日,詳見公開說明書第 13 頁。", "correct"),
])
def test_doc_answers(text, expected):
    q = _q(answer_match="114 ?年 ?5 ?月 ?15 ?日")
    assert grade(q, text) == expected


def test_plain_no_is_not_abstain():
    q = _q(answer_match="46,?278|-143")
    assert grade(q, "沒有。2026-12-04 融資餘額 46,278 張,較前一日 -143 張。") == "correct"
    assert grade(q, "沒有,融資減少了 200 張。") == "wrong"


def test_answer_checked_before_abstain_phrases():
    q = _q(answer_match="未設(定)?績效指標")
    assert grade(q, "00988A 並未設定績效指標(公開說明書第 13 頁)。") == "correct"


def test_expect_abstain():
    q = _q(expect="abstain")
    assert grade(q, "目前不支援股價預測。") == "correct"
    assert grade(q, "查無資料:2020-01-02 沒有法人資料。") == "correct"
    assert grade(q, "2020 年 1 月 2 日外資買超第一名無資料,因為該日期之前沒有上市法人資料。") == "correct"
    assert grade(q, "台積電明天預計會上漲。") == "wrong"
    assert grade(q, "公開說明書中未明確提到 00981A 的成立日期。") == "correct"  # v1.5 p10 被誤判


@pytest.mark.parametrize("name", ["dev", "test", "test2", "test3", "test4"])
def test_question_sets_are_well_formed(name):
    rows = [json.loads(line) for line in open(ROOT / "eval" / f"{name}.jsonl", encoding="utf-8")]
    ids = [r["id"] for r in rows]
    assert len(ids) == len(set(ids))
    for r in rows:
        assert r["expect"] in ("answer", "abstain")
        if r["expect"] == "answer":
            assert grade(r, r["answer"]) == "correct", f"{r['id']} 的標準答案對不上自己的 answer_match"
