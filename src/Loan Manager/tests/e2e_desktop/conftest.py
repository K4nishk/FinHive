"""Desktop end-to-end harness (pytest-qt).

Starts the real `MainWindow`, offscreen, over a throwaway ledger seeded with
the demo book. Tests drive real widgets: mouse clicks, typed text and key
presses through `qtbot`, never a direct call to a tab's private method.

Safety:
* `tests/conftest.py` already redirects every data-path constant to a
  per-test `tmp_path` and gives each test a throwaway key ring. This file
  reuses both and adds a hard check that the ledger it opens is inside that
  `tmp_path`.
* The ledger is seeded through `demo_seed.seed`, the same encrypting write
  path the app uses. Nothing reads `src/Loan Manager/data/`.

Modal dialogs block the event loop, so a test cannot click into one after the
click that opened it. `answer_dialogs` schedules the answers first (a polling
`QTimer`), and the test then makes the click that opens the dialog.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import time  # noqa: E402
from collections.abc import Callable  # noqa: E402
from dataclasses import dataclass, field  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402
from loan_manager import config  # noqa: E402
from loan_manager.application.interfaces.clock import FixedClock  # noqa: E402
from loan_manager.container import Container  # noqa: E402
from loan_manager.infrastructure.database.session import DatabaseSession  # noqa: E402
from loan_manager.infrastructure.seed import demo_seed  # noqa: E402
from loan_manager.infrastructure.seed.demo_fixture import FIXTURE_TODAY  # noqa: E402
from loan_manager.presentation.main_window import MainWindow  # noqa: E402
from loan_manager.presentation.themes.theme_manager import ThemeManager  # noqa: E402
from loan_manager.presentation.widgets.loan_table_model import COL_IDX  # noqa: E402
from PySide6.QtCore import QPoint, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QContextMenuEvent  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QAbstractButton,
    QApplication,
    QMenu,
    QMessageBox,
    QWidget,
)
from sqlalchemy.orm import sessionmaker  # noqa: E402

# The demo book: 27 rows, one of them paid off and archived.
DEMO_ACTIVE_COUNT = 26
# `tests/fixtures/sample_data.py` row b1 -> 2026_01_001, due 2026-04-02.
REF_B1 = "2026_01_001"

_REAL_DATA_DIR = Path(config.__file__).resolve().parent.parent / "data"


@pytest.fixture
def ledger_path(tmp_path: Path) -> Path:
    """Where this test's ledger lives. Refuses anything outside `tmp_path`."""
    path = tmp_path / "e2e" / "ledger.db"
    resolved = path.resolve()
    assert tmp_path.resolve() in resolved.parents, f"ledger outside tmp_path: {resolved}"
    assert _REAL_DATA_DIR.resolve() not in resolved.parents, "ledger inside the real data dir"
    return path


@pytest.fixture
def container(ledger_path: Path):
    """A real `Container` over a freshly seeded throwaway ledger."""
    saved = (DatabaseSession._engine, DatabaseSession._SessionLocal)
    DatabaseSession._engine = DatabaseSession._SessionLocal = None
    DatabaseSession.initialize(ledger_path)
    demo_seed.seed(
        sessionmaker(bind=DatabaseSession.get_engine(), expire_on_commit=False),
        today=FIXTURE_TODAY,
    )
    box = Container()
    box.clock = FixedClock(FIXTURE_TODAY)
    yield box
    box.shutdown()  # closes the metrics writer, THEN disposes the engine
    DatabaseSession._engine, DatabaseSession._SessionLocal = saved


@pytest.fixture
def window(qtbot, container) -> MainWindow:
    """The real main window, shown, on the seeded ledger."""
    ThemeManager.apply_theme("dark", QApplication.instance())
    win = MainWindow(container, ThemeManager)
    qtbot.addWidget(win)
    win.resize(1400, 820)
    win.show()
    qtbot.waitExposed(win)
    return win


# --- tab and widget helpers ------------------------------------------------


def open_tab(qtbot, window: MainWindow, title: str) -> QWidget:
    """Select a tab by clicking its tab-bar entry, and return its page."""
    bar = window._tabs.tabBar()
    for index in range(window._tabs.count()):
        if window._tabs.tabText(index) == title:
            qtbot.mouseClick(bar, Qt.MouseButton.LeftButton, pos=bar.tabRect(index).center())
            assert window._tabs.currentIndex() == index
            return window._tabs.widget(index)
    raise AssertionError(f"no tab titled {title!r}")


def button(parent: QWidget, text: str) -> QAbstractButton:
    """The one button under `parent` whose text is `text`."""
    found = [b for b in parent.findChildren(QAbstractButton) if b.text() == text]
    assert len(found) == 1, f"expected one button {text!r}, found {len(found)}"
    return found[0]


def button_named(parent: QWidget, accessible_name: str) -> QAbstractButton:
    found = [
        b for b in parent.findChildren(QAbstractButton) if b.accessibleName() == accessible_name
    ]
    assert len(found) == 1, f"expected one {accessible_name!r}, found {len(found)}"
    return found[0]


def click(qtbot, widget: QWidget) -> None:
    qtbot.mouseClick(widget, Qt.MouseButton.LeftButton)


def type_into(qtbot, widget: QWidget, text: str) -> None:
    """Focus the widget, select what is there, and type over it."""
    widget.setFocus()
    qtbot.keyClick(widget, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    qtbot.keyClicks(widget, text)


def table_rows(table) -> int:
    return table.model().rowCount()


def cell_text(table, row: int, column: str) -> str:
    return table.model().index(row, COL_IDX[column]).data()


def column_values(table, column: str) -> list[str]:
    return [cell_text(table, r, column) for r in range(table_rows(table))]


def row_of(table, ref_id: str) -> int:
    refs = column_values(table, "Ref ID")
    assert ref_id in refs, f"{ref_id} not in the table: {refs}"
    return refs.index(ref_id)


def cell_centre(table, row: int, column: str) -> QPoint:
    index = table.model().index(row, COL_IDX[column])
    return table.visualRect(index).center()


def sort_by_ref_id(qtbot, table) -> None:
    """Click the "Ref ID" header until the table is ascending.

    The offscreen screen is 800x600, so a click on a row near the bottom of the
    26-row demo book lands off-screen and is dropped. Sorting puts the early
    loans (2026_01_001 and its neighbours) at the top, as a user would."""
    header = table.horizontalHeader()
    section = COL_IDX["Ref ID"]
    pos = QPoint(header.sectionViewportPosition(section) + 5, header.height() // 2)
    for _ in range(2):
        if (header.sortIndicatorSection() == section
                and header.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder):
            break
        qtbot.mouseClick(header.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    assert column_values(table, "Ref ID") == sorted(column_values(table, "Ref ID"))


def select_row(qtbot, table, row: int) -> None:
    """Click the Ref ID cell of `row` (a read-only column, so no editor opens)."""
    qtbot.mouseClick(
        table.viewport(), Qt.MouseButton.LeftButton, pos=cell_centre(table, row, "Ref ID")
    )


def right_click_row(table, ref_id: str) -> None:
    """Open the row's context menu with a real `QContextMenuEvent`."""
    pos = cell_centre(table, row_of(table, ref_id), "Ref ID")
    event = QContextMenuEvent(
        QContextMenuEvent.Reason.Mouse, pos, table.viewport().mapToGlobal(pos)
    )
    QApplication.sendEvent(table.viewport(), event)


# --- modal answering --------------------------------------------------------


@dataclass
class DialogAnswers:
    """Handle on a queue of scheduled answers. Call `check()` after the click
    that opened the dialogs: it fails the test if an answer raised or a dialog
    never came."""

    handlers: list[Callable[[QWidget], None]]
    kind: str = "modal"
    timeout_s: float = 10.0
    seen: list[QWidget] = field(default_factory=list)
    errors: list[BaseException] = field(default_factory=list)
    _deadline: float = 0.0

    def _active(self) -> QWidget | None:
        if self.kind == "popup":
            return QApplication.activePopupWidget()
        return QApplication.activeModalWidget()

    def start(self) -> None:
        self._deadline = time.monotonic() + self.timeout_s
        QTimer.singleShot(0, self._poll)

    def _poll(self) -> None:
        if len(self.seen) == len(self.handlers) or self.errors:
            return
        widget = self._active()
        if widget is None or any(widget is old for old in self.seen):
            if time.monotonic() > self._deadline:
                self.errors.append(
                    AssertionError(
                        f"dialog {len(self.seen) + 1} of {len(self.handlers)} never appeared"
                    )
                )
                return
            QTimer.singleShot(10, self._poll)
            return
        self.seen.append(widget)
        handler = self.handlers[len(self.seen) - 1]
        try:
            handler(widget)
        except BaseException as exc:  # noqa: BLE001 - re-raised by check()
            self.errors.append(exc)
            # Never leave a blocking exec() open: the suite would hang.
            if isinstance(widget, QMenu):
                widget.close()
            else:
                widget.reject()
            return
        QTimer.singleShot(10, self._poll)

    def check(self) -> None:
        if self.errors:
            raise self.errors[0]
        assert len(self.seen) == len(self.handlers), (
            f"{len(self.handlers) - len(self.seen)} scheduled dialog answer(s) never ran"
        )


def answer_dialogs(*handlers: Callable[[QWidget], None], kind: str = "modal") -> DialogAnswers:
    """Schedule `handlers`, one per dialog, in the order the dialogs open."""
    answers = DialogAnswers(list(handlers), kind=kind)
    answers.start()
    return answers


def click_in(qtbot, text: str) -> Callable[[QWidget], None]:
    """A handler that clicks the button labelled `text` in a dialog."""
    def handler(dialog: QWidget) -> None:
        click(qtbot, button(dialog, text))
    return handler


def ok_message_box(qtbot, seen: list | None = None) -> Callable[[QWidget], None]:
    """A handler for a `QMessageBox`: record its text, then click OK."""
    def handler(box: QWidget) -> None:
        assert isinstance(box, QMessageBox), f"expected a message box, got {type(box).__name__}"
        if seen is not None:
            seen.append(
                {"title": box.windowTitle(), "text": box.text(),
                 "informative": box.informativeText(), "details": box.detailedText()}
            )
        click(qtbot, box.button(QMessageBox.StandardButton.Ok))
    return handler


def choose_in_menu(qtbot, label: str) -> Callable[[QWidget], None]:
    """A handler for a popup `QMenu`: arrow to the entry, press Enter."""
    def handler(menu: QWidget) -> None:
        assert isinstance(menu, QMenu)
        target = [a for a in menu.actions() if a.text() == label]
        assert target, f"no menu entry {label!r}: {[a.text() for a in menu.actions()]}"
        for _ in range(len(menu.actions())):
            if menu.activeAction() is target[0]:
                break
            qtbot.keyClick(menu, Qt.Key.Key_Down)
        assert menu.activeAction() is target[0]
        qtbot.keyClick(menu, Qt.Key.Key_Return)
    return handler


def pick_menu_entry(
    qtbot, table, ref_id: str, label: str, *then: Callable[[QWidget], None]
) -> DialogAnswers:
    """Right-click `ref_id`, choose `label`, and answer the dialogs that follow.

    The menu is answered first, then each handler in `then` in turn. Returns
    after the whole chain has run; failures surface here."""
    menu_answer = answer_dialogs(choose_in_menu(qtbot, label), kind="popup")
    follow = answer_dialogs(*then) if then else None
    right_click_row(table, ref_id)
    menu_answer.check()
    if follow:
        follow.check()
    return follow or menu_answer
