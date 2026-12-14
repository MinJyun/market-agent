"""ask.py 的純函式測試(不需要 Ollama)。"""

from market_agent.ask import QUERY_MAX_CHARS, merge_query


def test_merge_query_adds_original_question():
    # v1.5:m10 模型查「基金經理人」,原始問題問的是投信發言人
    assert merge_query("00988A 的投信發言人是誰?", "基金經理人") == "基金經理人 00988A 的投信發言人是誰?"


def test_merge_query_skips_duplicate_and_caps_length():
    assert merge_query("00981A 的經理費怎麼收?", "經理費") == "00981A 的經理費怎麼收?"
    assert len(merge_query("問" * 120, "經理費")) == QUERY_MAX_CHARS
