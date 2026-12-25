# Show FinHive to the client: the one-file demo

For the person who presents. Do not send this page to the client.

## What it is

`FinHive-Demo.html` is a guided demo in one file. It shows the real FinHive screens with made-up data. You open it with a double-click, in Chrome or Edge. It needs no internet, no install and no password.

A panel on the right leads you through 14 steps. **Show me** does the step in the app, so you can talk and not type.

## In everyday words

It is a show flat, not the client's own flat. The rooms are the real design, and the furniture is only for show. Nothing that you do in it is kept.

## Before the client joins

1. Copy `FinHive-Demo.html` to the PC that you present from.
2. Double-click it. If it opens in another program, right-click it and choose **Open with**, then Chrome or Edge.
3. Make the window full screen. Use a laptop or a larger screen.
4. Click **Show me** on two or three steps to warm up.
5. Click **Reset demo** at the bottom right. Now it is new again.

## The demo, about 12 minutes

Click **Show me**, wait until it stops, then say the sentence. **Next** goes on. The right and left arrow keys work too.

| # | Step | Say this |
|---|---|---|
| 1 | Your ledger | "This is your register. Change an amount in the cell, and it saves by itself." |
| 2 | Different people, different buttons | "Your bookkeeper and a viewer see only what they may do." |
| 3 | Deposits | "Deposits have their own list. This mark says that the same entry is in Securities too." |
| 4 | People and their PAN | Click **Show** beside a hidden PAN. "Everybody sees only the last two characters. You or your bookkeeper can show it, and each time is written down." |
| 5 | Extend, or mark paid off | "Nothing moves yet. It waits for your yes." |
| 6 | Delete several | "A big step also waits for you." |
| 7 | The owner reviews a request | "Two requests touch the same entry. FinHive tells you first." |
| 8 | Approve anyway | "You decide. FinHive records it." |
| 9 | Bring in a spreadsheet | "It checks the file and shows what will change, before it saves." Then click **Commit it** |
| 10 | Take a spreadsheet out | "Your data is yours. Take it out at any time." |
| 11 | Ask FinHive | "Ask in plain words." Say that the answers in this demo are prepared |
| 12 | Work out a report | "Interest, commission and new due dates, worked out for you." |
| 13 | Correct a report | "One borrower wants 10 days, another paid. Change only those rows." **Print view** shows the paper |
| 14 | Approve it | "Now the dates move, and not before." |

**Show a deposits report too.** On **Deposits**, tick two rows and click **Report on 2 ticked**. Type 12 for the interest rate and 0.15 for the commission rate, then click **Send for approval**. Open the report on **Approvals** and click **Print**. Say: "You choose if the paper shows the Balance."

**Only 5 minutes?** Show steps 1, 3, 5, 12 and 14.

## Questions to ask the client

1. Are the Deposits figures right: interest, TDS, cheque, commission and balance?
2. When a deposit is extended, must "Given on" change to the old due date?
3. Who in the office may approve?
4. What do you do every week that you did not see here?

Write down the client's own words.

## If they ask

| Question | Answer |
|---|---|
| Is this my data? | No. All names, PANs and amounts are made up |
| Is it finished? | The screens are the real ones. The version for your office is in its last tests |
| Where is my data kept? | On your PC, encrypted, with the key in a place that you choose. An online version is prepared, but it is not approved for real data yet |
| Does Ask FinHive really work? | In the app it uses an outside AI service. It gets stand-ins for the names and the amounts. In this file the answers are prepared |
| Can I keep the file? | Yes. It holds only made-up data. Do not type real data in it |

## If something goes wrong

| You see | Do this |
|---|---|
| A step stops, or a red line in the panel | Click **Reset demo**, then go to the step with the small bars at the top |
| The panel is closed | Click **Demo** at the top right |
| An empty page | Open the file in Chrome or Edge |
| The page was reloaded | It starts again from the beginning. That is normal |

## What this file is not

- It does not test the server, the database, the encryption or the sign-in. For that, use `docs/testing/WINDOWS_TEST_PLAYBOOK.md` and `docs/testing/E2E_PLAYBOOK.md`.
- It was tested in WebKit on a Mac, from a local web address. A double-click in Chrome or Edge on Windows is your check, before the client joins.

To make the file again after a change: `npm run build:demo-file` in the `web` folder.

## Takeaway

Open it once on the PC that you present from, click through steps 1 to 14, then click **Reset demo**. If that works, you are ready.
