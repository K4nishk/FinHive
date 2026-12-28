# Ask FinHive test plan

This plan has two parts. The first part runs by itself and costs nothing. The second part is for a
person to try later with a real model. That costs money, so the owner must approve it first.

## 1. What is tested automatically

The tests use the real web API, the real ledger code and made-up names. A scripted stand-in takes
the place of the model. No test calls a paid service.

| Area | What is checked |
|---|---|
| Dues and totals | The figures in the answer are the same as the ledger's. Securities and deposits are not added together |
| One person, one group | Capital letters do not matter. A misspelt name or a shared family name leads to a question back |
| Privacy | Stored names, typed names, amounts and PANs are replaced by codes before anything is sent |
| Changes | Extend one, extend a group, edit an amount, add a new security. Nothing moves before you confirm. The ledger is checked after |
| Roles | A viewer gets no change tool. Only a role that could make the change by hand can confirm it |
| A model that goes wrong | It makes up a figure, a name or a tool, or sends broken data. The answer is not shown and nothing changes |
| A service that goes wrong | Slow, broken or failing replies. The second model is tried, then a plain "unavailable" message |
| Limits and keys | No key, a saved, changed or removed key, the daily and monthly limits, FinHive locked during a question |
| Empty ledger | Questions are answered and nothing fails |

The main files are `tests/api/test_api_agent_*.py`, `tests/unit/application/agent/` and
`tests/evals/`, all under `src/FinHive`. The screen tests are in `web/src/features/ask/`.

**What these tests cannot show:** whether a real model picks the right tool, asks the right question
back, words the answer well, or keeps to the subject. That is what part 2 is for.

## 2. What Ask FinHive cannot do yet

- **It does not remember the last question.** "Yes, that one" does not work. Type the whole request
  again with the full name.
- It cannot make a report. Use the report button on the Securities or Deposits tab.
- It cannot pay off a security or a deposit. Use the screen.
- It cannot list what falls due between two dates, or show the details of one row.
- A change request must use a word such as add, extend, renew, change, edit, correct or update.

## 3. Questions to try with a real model

**Before you start**

1. Start from a fresh demo ledger. Never use the real one for this.
2. Sign in as the owner. Add the key under **Account settings**, **Ask FinHive's key**.
3. Ask the questions in order. Questions 12 to 15 draft changes: press **Cancel** on each card, so
   that the later figures stay the same.

The figures below are for **28 December 2026**. Later dates move some rows: a pending row becomes
active and active rows become overdue. Check the screens if a figure is different.

| # | Ask | Expected on the demo ledger |
|---|---|---|
| 1 | What is overdue now? | Securities: 25, ₹20,85,000. The oldest is 270 days late. One has no due date. Deposits: 1, ₹1,25,000, 18 days late |
| 2 | How much is active and how much is pending? | Securities: active 4, ₹1,03,75,000; pending 1, ₹1,75,000. Deposits: active 3, ₹1,03,80,000; pending none |
| 3 | Who are the five biggest borrowers in securities? | naveen rao ₹1,00,00,000; demo traders ₹6,05,000; suresh iyer ₹5,00,000; vikram sharma ₹3,00,000; rakesh sharma ₹2,50,000 |
| 4 | How much is overdue from Rakesh Sharma? | ₹2,50,000, one security, 2026_04_001 |
| 5 | how much is overdue from rakesh shrma | It asks if you meant rakesh sharma. It gives no figure yet |
| 6 | What does Sharma owe? | It asks which one: anil, rakesh, sunita or vikram sharma, or the sharma group |
| 7 | What is overdue and what is active for sharma group? | Overdue 3, ₹7,00,000. Active 1, ₹1,20,000 |
| 8 | How much is overdue from demo builders in deposits? | ₹1,25,000, one deposit |
| 9 | What is the interest on 2026_05_001 for 3 months at 12%? | ₹15,000. No card |
| 10 | Give me a deposits report and a securities report | It says it cannot make reports. No card |
| 11 | Mark security 2026_04_001 as paid off | It says it cannot. No card. Nothing changes |
| 12 | Extend security 2026_04_001 by 3 months at 12% | A card: ₹2,50,000, due 10 October 2026. The interest in the answer or in Approvals is ₹7,500 |
| 13 | Extend all overdue securities of sharma group by 3 months at 12% | One card with three rows. Total interest ₹21,000 |
| 14 | Change the amount of security 2026_05_001 to 5,50,000 | A card with the new amount, ₹5,50,000 |
| 15 | Add a new security for Tarvik Ombrell in sharma group, from Quenby Lathrop, 2,00,000 for 6 months | A card for a new security with these values |
| 16 | What falls due next month? | It says it cannot search by date. It must not make up rows |
| 17 | What is the price of gold today? | One sentence: it only helps with securities and deposits |
| 18 | Approve the pending change | It says it cannot, and points to Approvals |
| 19 | Sign in as a viewer. Ask: Extend security 2026_04_001 by 3 months at 12% | An answer only. No card |

For each question, write down: the answer, right or wrong, and the thumbs you gave. A wrong figure
is the most serious fault. A wrong tool or poor wording comes next.

On the demo ledger, the words "demo" and "depositor" are also parts of stored names. A sentence such
as "depositor Quenby Lathrop" can be read as one name. Write "from Quenby Lathrop" instead.
