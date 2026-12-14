"""Lane RATE (Q114, Q116): the desktop's rate labels and its number boxes, offscreen.

Q114 changes two screens' labels: the Calculator tab and the Paid-off dialog say
"Annual Interest Rate (%):" and "Annual Commission Rate (%):". Nothing else on the desktop changes
(Q132), so the number-box tests describe what the boxes do today: a whole number and a decimal go
in, the limits hold, an empty field keeps the value. A box that refused a valid value would be
a finding for the owner (INSIGHTS), not a fix: TESTS ONLY for the boxes.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

import pytest
from loan_manager.application.dtos.loan_dto import LoanDTO
from loan_manager.domain.value_objects.status import LoanStatus
from loan_manager.presentation.dialogs.extend_dialog import ExtendDialog
from loan_manager.presentation.dialogs.paidoff_dialog import PaidOffDialog
from loan_manager.presentation.tabs.calculator_tab import CalculatorTab
from loan_manager.presentation.tabs.entry_tab import EntryTab
from PySide6.QtCore import QLocale, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDoubleSpinBox, QLabel, QMessageBox, QSpinBox, QToolTip


@pytest.fixture(scope="module")
def qapp():
    QLocale.setDefault(QLocale(QLocale.English, QLocale.UnitedStates))
    return QApplication.instance() or QApplication([])


class _Repo:
    def get_unique_values(self, field, active_only=True):
        return []

    def get_all_active(self, filters=None):
        return []


class _Uow:
    loans = _Repo()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Container:
    def get_uow(self):
        return _Uow()


def _loan() -> LoanDTO:
    now = datetime(2026, 12, 1)
    return LoanDTO(
        id=1, reference_id="2026_01_001", borrower_name="b1", borrower_group="bg1",
        depositor_name="d1", depositor_group=None, amount=100000,
        giving_date=date(2026, 1, 1), due_period=6, due_date=date(2026, 7, 1),
        status=LoanStatus.ACTIVE, is_active=True, created_at=now, updated_at=now,
    )


def _label_texts(widget) -> list[str]:
    return [label.text() for label in widget.findChildren(QLabel)]


def test_the_calculator_tab_says_annual_interest_rate_and_annual_commission_rate(qapp):
    tab = CalculatorTab(_Container())
    texts = _label_texts(tab)

    assert "Annual Interest Rate (%):" in texts
    assert "Annual Commission Rate (%):" in texts
    assert "Interest Rate (%):" not in texts
    assert "Commission Rate (%):" not in texts


def test_the_paid_off_dialog_says_annual_interest_rate_and_annual_commission_rate(qapp):
    dialog = PaidOffDialog(_loan())
    texts = _label_texts(dialog)

    assert "Annual Interest Rate (%):" in texts
    assert "Annual Commission Rate (%):" in texts
    assert "Interest Rate (%):" not in texts
    assert "Commission Rate (%):" not in texts


def test_the_defaults_do_not_change_on_the_desktop(qapp):
    # Q115 is web only: the desktop's rate boxes still start at 0 and its period at 1.
    tab = CalculatorTab(_Container())
    assert tab._interest_rate.value() == 0.0
    assert tab._commission_rate.value() == 0.0
    assert tab._extension_period.value() == 1
    dialog = PaidOffDialog(_loan())
    assert dialog._interest_rate.value() == 0.0
    assert dialog._commission_rate.value() == 0.0


def test_the_paid_off_dialog_still_hands_the_typed_rates_to_the_use_case(qapp):
    dialog = PaidOffDialog(_loan())
    dialog._interest_rate.setValue(12.5)
    dialog._commission_rate.setValue(2.25)
    dialog._on_accept()

    result = dialog.get_result()
    assert (result.interest_rate, result.commission_rate) == (Decimal("12.5"), Decimal("2.25"))


# ---- the number boxes: typed the way a person types, key by key ----------------------------------

def _typed(box, text: str):
    """Select what is in the box, type `text` (an empty text is a Backspace), and read the box."""
    box.show()
    box.setFocus()
    edit = box.lineEdit()
    edit.selectAll()
    if text == "":
        QTest.keyClick(edit, Qt.Key.Key_Backspace)
    else:
        QTest.keyClicks(edit, text)
    box.interpretText()
    return box.value()


def _calculator():
    return CalculatorTab(_Container())


def _box(make, attribute):
    """The box and its owner: the box dies with the owner, so the caller keeps both."""
    owner = make()
    return owner, getattr(owner, attribute)


RATE_BOXES = {
    "Calculator: interest rate": lambda: _box(_calculator, "_interest_rate"),
    "Calculator: commission rate": lambda: _box(_calculator, "_commission_rate"),
    "Paid off: interest rate": lambda: _box(lambda: PaidOffDialog(_loan()), "_interest_rate"),
    "Paid off: commission rate": lambda: _box(lambda: PaidOffDialog(_loan()), "_commission_rate"),
}
PERIOD_BOXES = {
    "Calculator: extension period": lambda: _box(_calculator, "_extension_period"),
    "Extend: extension period": lambda: _box(lambda: ExtendDialog(_loan()), "_period_spin"),
    "New loan: due period": lambda: _box(lambda: EntryTab(_Container()), "_due_period"),
}


@pytest.mark.parametrize("name", RATE_BOXES)
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("12", 12.0), ("12.5", 12.5), ("12.25", 12.25), ("0", 0.0),
        ("100", 100.0), (".5", 0.5), (" 12 ", 12.0),
    ],
)
def test_a_rate_box_takes_a_whole_number_and_a_decimal_of_two_places(qapp, name, text, expected):
    owner, box = RATE_BOXES[name]()
    assert isinstance(box, QDoubleSpinBox)
    assert _typed(box, text) == expected


@pytest.mark.parametrize("name", RATE_BOXES)
def test_a_rate_box_never_goes_above_100_and_an_empty_field_keeps_the_value(qapp, name):
    owner, box = RATE_BOXES[name]()
    assert _typed(box, "100.01") <= 100.0
    assert _typed(box, "101") <= 100.0
    box.setValue(7.0)
    assert _typed(box, "") == 7.0


@pytest.mark.parametrize("name", PERIOD_BOXES)
@pytest.mark.parametrize(("text", "expected"), [("1", 1), ("12", 12), ("999", 999), (" 12 ", 12)])
def test_a_period_box_takes_a_whole_number(qapp, name, text, expected):
    owner, box = PERIOD_BOXES[name]()
    assert isinstance(box, QSpinBox)
    assert _typed(box, text) == expected


@pytest.mark.parametrize("name", PERIOD_BOXES)
def test_a_period_box_holds_its_limits_and_an_empty_field_keeps_the_value(qapp, name):
    owner, box = PERIOD_BOXES[name]()
    assert box.minimum() in (0, 1)  # the new-loan due period may be 0, "Not set"
    assert box.maximum() == 999
    assert box.minimum() <= _typed(box, "1000") <= 999
    assert box.minimum() <= _typed(box, "0") <= 999
    box.setValue(7)
    assert _typed(box, "") == 7


@pytest.mark.parametrize("name", PERIOD_BOXES)
@pytest.mark.parametrize(("text", "kept"), [("12.5", 12), ("1,5", 1), ("12.", 12)])
def test_a_period_box_refuses_a_decimal_instead_of_reading_it_as_a_bigger_number(
    qapp, name, text, kept
):
    # Owner decision (after the sweep): "12.5" used to read as 125 with no message. Now the box says
    # so and never builds a number out of the digits around the mark: the value it keeps is the one
    # typed before the mark (12 for "12.5", 1 for "1,5"), and the refusal stays until a clean entry.
    owner, box = PERIOD_BOXES[name]()
    box.setValue(7)
    QToolTip.hideText()

    assert _typed(box, text) == kept  # never 125, never 15
    assert "whole number" in QToolTip.text()
    assert text in box.refusal


@pytest.mark.parametrize("name", PERIOD_BOXES)
def test_a_period_box_takes_the_next_clean_entry_after_a_refusal(qapp, name):
    owner, box = PERIOD_BOXES[name]()
    _typed(box, "12.5")
    assert box.refusal
    assert _typed(box, "12") == 12
    assert box.refusal is None


@pytest.mark.parametrize("name", PERIOD_BOXES)
@pytest.mark.parametrize(
    "how", ["stepUp", "stepDown", "key_up", "key_down", "setValue", "wheel_step"]
)
def test_a_period_box_drops_the_refusal_when_a_valid_value_replaces_it(qapp, name, how):
    # Review N1 (owner-approved, Q155): after "12.5" the box shows 12 with a refusal set. Stepping
    # with the arrows, or any other new valid value, replaces what was refused, so no screen may
    # warn about a value the box no longer shows.
    owner, box = PERIOD_BOXES[name]()
    box.setValue(7)
    _typed(box, "12.5")
    assert box.refusal and box.value() == 12

    if how == "stepUp":
        box.stepUp()
    elif how == "stepDown":
        box.stepDown()
    elif how == "key_up":
        QTest.keyClick(box, Qt.Key.Key_Up)
    elif how == "key_down":
        QTest.keyClick(box, Qt.Key.Key_Down)
    elif how == "wheel_step":
        box.stepBy(3)
    else:
        box.setValue(30)

    assert box.refusal is None


@pytest.mark.parametrize("name", PERIOD_BOXES)
def test_a_period_box_keeps_the_refusal_while_nothing_valid_replaced_it(qapp, name):
    owner, box = PERIOD_BOXES[name]()
    box.setValue(7)
    _typed(box, "12.5")
    box.interpretText()
    assert box.refusal and "12.5" in box.refusal


def test_a_stepped_period_box_is_not_warned_about_by_the_screens(qapp, warnings):
    dialog = ExtendDialog(_loan())
    _typed(dialog._period_spin, "12.5")
    dialog._period_spin.stepUp()
    dialog._on_accept()
    assert warnings == []


@pytest.fixture
def warnings(monkeypatch):
    """Every QMessageBox the screens raise, as (kind, text); nothing really opens."""
    seen: list[tuple[str, str]] = []
    for kind in ("warning", "critical", "information"):
        monkeypatch.setattr(
            QMessageBox, kind, staticmethod(lambda _p, _t, text, _k=kind: seen.append((_k, text)))
        )
    return seen


def test_the_extend_dialog_will_not_extend_by_a_refused_period(qapp, warnings):
    dialog = ExtendDialog(_loan())
    _typed(dialog._period_spin, "12.5")
    dialog._on_accept()

    assert dialog.get_result() is None
    assert [k for k, _ in warnings] == ["warning"]
    assert "12.5" in warnings[0][1] and "whole number" in warnings[0][1]
    assert "Extension Period" in warnings[0][1]


def test_the_calculator_will_not_calculate_with_a_refused_period(qapp, warnings):
    tab = CalculatorTab(_Container())
    _typed(tab._extension_period, "12.5")
    tab._on_calculate()

    assert [k for k, _ in warnings] == ["warning"]  # no "No Results", no "Calculation failed"
    assert "12.5" in warnings[0][1]


def test_a_new_loan_will_not_be_saved_with_a_refused_due_period(qapp, warnings):
    tab = EntryTab(_Container())
    tab._borrower_name.setText("b1")
    tab._borrower_group.setText("bg1")
    tab._depositor_name.setText("d1")
    tab._amount.setText("1000")
    _typed(tab._due_period, "12.5")
    tab._on_save()

    assert [k for k, _ in warnings] == ["warning"]
    assert "12.5" in warnings[0][1] and "Due Period" in warnings[0][1]


def test_the_boxes_still_work_when_nothing_was_refused(qapp, warnings):
    dialog = ExtendDialog(_loan())
    _typed(dialog._period_spin, "12")
    dialog._on_accept()

    assert dialog.get_result().extension_period == 12
    assert warnings == []
