import pytest
from loan_manager.application.agent.llm_router import MaskingViolation
from loan_manager.infrastructure.tracing import PatternMaskingGate


def _gate():
    return PatternMaskingGate(["rakesh sharma", "sharma group"], [250000])


def test_tokens_and_counts_pass():
    _gate().check([{"content": "G001 owes AMOUNT_3 across 2 securities, ref 2026_04_001"}])


@pytest.mark.parametrize(
    "text",
    [
        "Rakesh Sharma is late",
        "the SHARMA GROUP owes",
        "owes 2,50,000",
        "owes 250000.00",
        "owes Rs. 5000",
        "owes ₹90",
    ],
)
def test_names_and_amounts_are_refused(text):
    with pytest.raises(MaskingViolation):
        _gate().check([{"content": text}])


def test_violation_text_does_not_hold_the_leak():
    with pytest.raises(MaskingViolation) as info:
        _gate().check([{"content": "rakesh sharma"}])
    assert "rakesh" not in str(info.value).lower()


def test_a_name_inside_a_longer_word_is_not_a_hit():
    _gate().check([{"content": "sharmas groupsx"}])  # whole words only: documented limit
