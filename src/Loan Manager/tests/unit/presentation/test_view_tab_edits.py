"""R3: typed edits in the View tab are saved, or refused, never dropped.

Real ViewTab, real table, real delegates, driven through QTest. Only the
ledger (an in-memory repo) and the modal dialogs are replaced.
"""
from __future__ import annotations

from datetime import date

import pytest
from loan_manager.application.interfaces.clock import FixedClock
from loan_manager.domain.value_objects.status import LoanStatus
from loan_manager.presentation.dialogs.date_picker_dialog import DatePickerDialog
from loan_manager.presentation.tabs import view_tab as view_tab_module
from loan_manager.presentation.tabs.view_tab import ViewTab
from loan_manager.presentation.themes.theme_manager import ThemeManager
from loan_manager.presentation.widgets.loan_table_model import COL_IDX
from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QLineEdit, QMessageBox, QWidget

from tests.unit.application.agent.conftest import make_loan

TODAY = date(2026, 12, 1)


class _Repo:
    def __init__(self, loans):
        self.loans = loans

    def get_all_active(self, filters=None):
        return list(self.loans)

    def get_by_reference_id(self, ref):
        return next((x for x in self.loans if str(x.reference_id) == ref), None)

    def update(self, loan):
        return loan


class _Uow:
    def __init__(self, repo):
        self.loans = repo

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def commit(self):
        pass


class _Container:
    def __init__(self, loans):
        self.repo = _Repo(loans)
        self.clock = FixedClock(TODAY)

    def get_uow(self):
        return _Uow(self.repo)


class _Window(QWidget):
    def __init__(self):
        super().__init__()
        self.messages: list[str] = []

    def show_status(self, message, timeout=5000):
        self.messages.append(message)


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    ThemeManager.apply_theme("dark", app)
    return app


@pytest.fixture
def dialogs(monkeypatch):
    """Record every QMessageBox the tab raises instead of blocking on it."""
    shown: list[tuple[str, str]] = []
    for name in ("warning", "critical"):
        monkeypatch.setattr(
            QMessageBox, name,
            staticmethod(lambda parent, title, text, _n=name: shown.append((title, text))),
        )
    return shown


@pytest.fixture
def env(qapp, dialogs):
    active = make_loan(
        borrower_name="asha", borrower_group="g1", amount=10000,
        giving_date=date(2026, 11, 1), due_date=date(2027, 3, 1), status=LoanStatus.ACTIVE,
    )
    overdue = make_loan(
        borrower_name="ravi", borrower_group="g2", amount=20000,
        giving_date=date(2026, 6, 1), due_date=date(2026, 9, 1), status=LoanStatus.OVERDUE,
    )
    container = _Container([active, overdue])
    window = _Window()
    tab = ViewTab(container, ThemeManager, window)
    window.show()

    class Env:
        pass

    e = Env()
    e.tab, e.window, e.container, e.active, e.overdue = tab, window, container, active, overdue
    yield e
    window.close()


def _cell(env, ref, column):
    model = env.tab._model
    row = next(i for i in range(model.rowCount()) if model.loan_at(i).reference_id == str(ref))
    proxy = env.tab._proxy
    return proxy.mapFromSource(model.index(row, COL_IDX[column]))


def _type_into_cell(env, ref, column, text):
    index = _cell(env, ref, column)
    env.tab._table.edit(index)
    editor = env.tab._table.viewport().findChild(QLineEdit)
    assert editor is not None, "no line editor opened"
    editor.clear()
    QTest.keyClicks(editor, text)
    QTest.keyClick(editor, Qt.Key.Key_Return)
    _settle()


def _pick_status(env, ref, text):
    index = _cell(env, ref, "Status")
    table = env.tab._table
    table.edit(index)
    combo = table.viewport().findChild(QComboBox)
    assert combo is not None, "no status combo opened"
    combo.setCurrentText(text)
    table.commitData(combo)
    table.closeEditor(combo, table.itemDelegateForColumn(index.column()).EndEditHint.NoHint)
    _settle()


def _settle():
    # Closed editors are deleted lazily; flush so the next edit() can open.
    QApplication.processEvents()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


def _shown(env, ref, column):
    # A fresh index every time: the deferred refresh resets the model and
    # leaves any index taken before it dangling.
    return _cell(env, ref, column).data()


def _stored(env, ref):
    return env.container.repo.get_by_reference_id(str(ref))


def test_typed_borrower_name_is_saved(env):
    ref = env.active.reference_id
    _type_into_cell(env, ref, "B Name", "Meena")
    assert _stored(env, ref).borrower_name == "meena"
    assert _shown(env, ref, "B Name") == "meena"
    assert f"Loan {ref} updated." in env.window.messages


def test_invalid_amount_is_refused_and_old_value_stays(env, dialogs):
    ref = env.active.reference_id
    for bad in ("1500.50", "-5", "abc"):
        _type_into_cell(env, ref, "Amt", bad)
        assert int(_stored(env, ref).amount) == 10000, bad
        assert _shown(env, ref, "Amt") == "10000", bad
    assert [title for title, _ in dialogs] == ["Invalid value"] * 3
    assert env.window.messages == []


def test_whole_rupee_amount_is_saved(env):
    ref = env.active.reference_id
    _type_into_cell(env, ref, "Amt", "12,500")
    assert int(_stored(env, ref).amount) == 12500
    assert _shown(env, ref, "Amt") == "12500"


def test_blank_name_is_refused(env, dialogs):
    ref = env.active.reference_id
    _type_into_cell(env, ref, "B Name", "")
    assert _stored(env, ref).borrower_name == "asha"
    assert dialogs and "blank" in dialogs[0][1]


def test_status_change_through_the_delegate_is_saved(env):
    ref = env.active.reference_id
    _pick_status(env, ref, "Pending")
    assert _stored(env, ref).status == LoanStatus.PENDING
    assert _shown(env, ref, "Status") == "Pending"
    assert f"Loan {ref} updated." in env.window.messages


def test_active_on_overdue_asks_for_a_due_date_and_saves_it(env, monkeypatch):
    asked: list[date | None] = []

    class FakePicker:
        DialogCode = DatePickerDialog.DialogCode

        def __init__(self, current, parent=None):
            asked.append(current)

        def exec(self):
            return DatePickerDialog.DialogCode.Accepted

        def selected_date(self):
            return date(2027, 6, 1)

    monkeypatch.setattr(view_tab_module, "DatePickerDialog", FakePicker)
    ref = env.overdue.reference_id
    _pick_status(env, ref, "Active")
    assert asked == [date(2026, 9, 1)]
    stored = _stored(env, ref)
    assert stored.due_date == date(2027, 6, 1)
    assert stored.status == LoanStatus.ACTIVE
    assert _shown(env, ref, "Status") == "Active"


def test_active_on_overdue_without_a_date_saves_nothing(env, monkeypatch):
    class Cancelled:
        DialogCode = DatePickerDialog.DialogCode

        def __init__(self, current, parent=None):
            pass

        def exec(self):
            return DatePickerDialog.DialogCode.Rejected

    monkeypatch.setattr(view_tab_module, "DatePickerDialog", Cancelled)
    ref = env.overdue.reference_id
    _pick_status(env, ref, "Active")
    assert _stored(env, ref).status == LoanStatus.OVERDUE
    assert _shown(env, ref, "Status") == "Overdue"
    assert env.window.messages == []


def test_active_on_overdue_with_a_past_due_date_is_refused(env, monkeypatch, dialogs):
    class PastPicker:
        DialogCode = DatePickerDialog.DialogCode

        def __init__(self, current, parent=None):
            pass

        def exec(self):
            return DatePickerDialog.DialogCode.Accepted

        def selected_date(self):
            return date(2026, 10, 1)

    monkeypatch.setattr(view_tab_module, "DatePickerDialog", PastPicker)
    ref = env.overdue.reference_id
    _pick_status(env, ref, "Active")
    assert _stored(env, ref).due_date == date(2026, 9, 1)
    assert dialogs and dialogs[0][0] == "Invalid due date"


def test_failed_save_keeps_the_old_value(env, monkeypatch, dialogs):
    def boom(*a, **k):
        raise RuntimeError("db down")

    monkeypatch.setattr(env.container.repo, "update", boom)
    ref = env.active.reference_id
    _type_into_cell(env, ref, "B Name", "meena")
    assert _shown(env, ref, "B Name") == "asha"
    assert dialogs and dialogs[0][0] == "Error"
    assert env.window.messages == []
