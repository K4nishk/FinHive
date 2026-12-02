# Desktop end-to-end tests (pytest-qt)

These tests start the real `MainWindow`, offscreen, over a throwaway ledger
seeded with the demo book. They drive real widgets with `qtbot`: clicks, typed
text and key presses. They never open `src/Loan Manager/data/`.

Run them from `src/Loan Manager`:

    QT_QPA_PLATFORM=offscreen python -m pytest tests/e2e_desktop -m e2e -q

Playwright is for the web app only. Desktop journeys stay here.

## Journeys covered

1. Import a file, read the preview, import, read the result box, see the loans.
2. Add a loan on the Entry tab.
3. Edit a cell in the View tab (date cells; see the xfail below).
4. Filter a column (bg3 gives 2, dg3 gives 4, bg1 stays exact).
5. Extend a loan.
6. Mark a loan paid off and see the pending report.
7. Calculate, generate the report, approve it.
8. Export to CSV.

## Known gap (xfail)

Text cells in the View tab look editable, but `LoanTableModel` has no
`setData`, so a typed edit is dropped. The xfail is strict: it flips to a
failure the day the app is fixed, which is the cue to remove the marker.
#82 (lane H) fixes it and removes the marker.

## Journeys still to come

- Ask FinHive, one journey per role. Waits for the roles work in another lane.
- Delete a loan from the context menu.
- Decline and undo a pending report.
- Theme change and custom status colours on the Settings tab.
- Cold start with a missing or unusable key (the startup gate in `main.py`).

## Helpers

`conftest.py` holds the fixtures (`container`, `window`) and the dialog
helpers. A modal dialog blocks the event loop, so call `answer_dialogs(...)`
first, then make the click that opens the dialog, then call `.check()`.
