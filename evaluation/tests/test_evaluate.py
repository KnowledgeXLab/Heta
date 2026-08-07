from __future__ import annotations

import pytest

from evaluation.stage4_evaluate import normalize_answer, strip_heta_references, token_f1


def test_heta_citations_and_references_are_removed():
    text = "Paris [1, 2].\n\n## References\n[1] France"
    assert strip_heta_references(text) == "Paris  ."
    assert normalize_answer(text) == "paris"


def test_multiset_token_f1_matches_reference_behavior():
    assert token_f1("a a b", "a b b") == pytest.approx(2 / 3)
    assert token_f1("The, Answer!", "the answer") == 1.0
    assert token_f1("", "") == 0.0
    assert token_f1("", "answer") == 0.0

