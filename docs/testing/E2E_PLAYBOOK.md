# End-to-end test playbook: the web app, the database, the key and the passwords

## What it is

This playbook tests FinHive as a whole, in the three ways that it can run. A script does most of the work: it starts the real programs, uses them, and prints PASS or FAIL. You then do a few checks by hand.

| Way to run | Data | Sign-in | Encryption key |
|---|---|---|---|
| **PC** | A ledger file on the PC | FinHive's own | A key file on your drive |
| **Server, made-up data** | A separate Postgres database | FinHive's own | In the server's settings |
| **Server, real data** | A separate Postgres database | Supabase | In the server's settings |

All data in these tests is made up. **Never point them at a real ledger.**

## In everyday words

FinHive is a shop. The web app is the counter, the database is the safe, and the key opens the safe. In the PC version all three are in one room. In the online version the safe is in another building. This test closes the counter, changes the lock, loses the key and moves the safe. Each time it checks that nothing is gone, and that nobody else can look inside.

## A real example

On 24 December 2026 this test found a real fault. After a key change on a server, one empty record still said "old key". The server then refused to start without the old key, although our own guide tells you to remove it. No other test had found it, because no other test did the steps in the real order.

## The direct answer: the steps

| Stage | What you do | Where |
|---|---|---|
| 1 | The automatic test, PC version | Windows or Mac |
| 2 | The automatic test, server version | Mac |
| 3 | The key and the passwords, by hand on the screen | Windows or Mac |
| 4 | The feature checks on Windows | `WINDOWS_TEST_PLAYBOOK.md`, Parts 1 to 7 |
| 5 | The online demo | `WINDOWS_TEST_PLAYBOOK.md`, Part 8B |

### Stage 1: the automatic test, PC version

Do Parts 1 and 2 of `WINDOWS_TEST_PLAYBOOK.md` first. The test uses a temporary folder and a port of its own, so it does not touch your demo.

On Windows, in PowerShell:

```powershell
cd E:\FinHive\src\FinHive
.\.venv\Scripts\python.exe tests\e2e_run\run.py pc
```

On a Mac, in the folder of the checkout. The first line makes the Python environment, and is needed only once:

```bash
cd src/FinHive && ./run_mac.sh --smoke
.venv/bin/python tests/e2e_run/run.py pc
```

**You must see** `pc: 39 of 39 passed. Failed: none`. It takes less than a minute. After a FAIL, the line below it shows what FinHive answered. Send both lines to Claude.

### Stage 2: the automatic test, server version

This needs Postgres 16 on the Mac (`brew install postgresql@16`). The first two commands start an empty database server for this test only, on port 54330:

```bash
initdb -D /tmp/finhive-e2e-pg -U postgres -A trust --locale=C -E UTF8
pg_ctl -D /tmp/finhive-e2e-pg -o "-p 54330 -c listen_addresses=127.0.0.1" -l /tmp/finhive-e2e-pg/log -w start
export FINHIVE_TEST_POSTGRES_URL=postgresql://postgres@127.0.0.1:54330/postgres
.venv/bin/python tests/e2e_run/run.py server
.venv/bin/python tests/e2e_run/run.py real
```

**You must see** `server: 43 of 43 passed` and `real: 39 of 39 passed`.

Then stop that database server and delete its folder:

```bash
pg_ctl -D /tmp/finhive-e2e-pg stop
rm -r /tmp/finhive-e2e-pg
```

What the two stages check:

| Subject | PC | Server | Real data |
|---|---|---|---|
| First start, newest database version, refusal of a wrong setting | Yes | Yes | Yes |
| Password change, temporary password, reset, switch off | Yes | Yes | Yes, at the Supabase stand-in |
| Lock after 5 wrong tries | Yes | Yes | Yes |
| New password changes nothing until you save it; a hand-made or weak one is refused | No | No | Yes |
| Server without the Supabase secret key: add and reset are refused, the rest works | Not used there | Not used there | Yes |
| Supabase down or over its limit: 503, never "wrong password" | Not used there | Not used there | Yes |
| Roles: owner, bookkeeper, viewer | Yes | Yes | Yes |
| Securities, deposits, extension, approval, revert, paid-off, import, PAN, interest figures | Yes | Yes | Yes |
| Key change, and the old key no longer opens the data | Yes | Yes | No |
| Lost key drive, and the restore from the backup | Yes | Not used there | Not used there |
| The stored data shows no name and no PAN | Yes | Yes | No |
| A database backup restored into a new database | No | Yes | No |
| The web app is deleted and started again, and the data is still there | No | No | Yes |
| The logs hold no password, PAN, name or key | Yes | Yes | Yes |

"Real data" uses a stand-in for Supabase on your own computer. It does not call Supabase. It makes up its own secret key on each run.

### Stage 3: the key and the passwords, by hand

Start the demo (`run_windows.bat demo` or `run_mac.sh demo`). On a first start, do Part 4 of `WINDOWS_TEST_PLAYBOOK.md`: the owner, the place for the key, the new key and its backup.

| # | Do this | Expected result |
|---|---|---|
| E1 | **Account settings**, **Your password**: type your current password and click **Make a new password** | The new password is hidden until you click **Reveal**. **Done** works only after you tick "I saved it in a safe place" |
| E2 | Sign out, and sign in with the **old** password | It still works, because you did not use the new one yet |
| E3 | Sign out, and sign in with the **new** password. Then try the old one again | The new one works. The old one now says "Email or password is wrong." |
| E4 | **My team**, **Add a member**: `book@example.test`, bookkeeper | FinHive shows a temporary password once |
| E5 | Sign in as that member | "Choose a new password" shows, and nothing else opens until they do |
| E6 | As the owner, click **Switch off** beside the member | The member cannot sign in |
| E7 | **Encryption key**, **Rotate now** | You sign in again, **Version** goes up by 1, and FinHive asks for a new key backup |

#### Supabase mode, on a test project

Do these checks on the online app with Supabase sign-in, with made-up data and a test Supabase project. The set-up is in `docs/security/supabase-accounts.md`. Nobody has done these checks yet.

| # | Do this | Expected result |
|---|---|---|
| S1 | **Your password**: make a new password, and close the dialog before you say that you saved it | The old password still signs in |
| S2 | Make a new password again, and say that you saved it | You sign in again. Only the new password works |
| S3 | **My team**, **Add a member**: a test address, bookkeeper. Sign in as that member in a private window | "Choose a new password" shows, and nothing else opens until they do |
| S4 | As the owner, reset that member | Their open window asks them to sign in. The old password does not work |
| S5 | Switch the member off, then on | Off: their next click is refused. On: they can work again |
| S6 | Deploy without `SUPABASE_SECRET_KEY`, then add a member and reset one | **Add a member** is greyed out and **Reset password** is not there. Your own password change and the switch still work |
| S7 | Read the log of the service | No email address, password or key |

## Result of the run on 24 December 2026

Claude ran this on a Mac, on the branch `stack/next-10`.

| Check | Result |
|---|---|
| Stage 1, PC | 39 of 39 passed |
| Stage 2, server | 43 of 43 passed, after the fix of the fault above |
| Stage 2, real data | 39 of 39 passed, with the Supabase password and team screens (stand-in) |
| Stage 3 | E1 to E5 passed in a browser. E6 and E7 passed in the automatic test. The new key was also made on the screen, during the first start |
| All other tests | 9,701 server tests and 744 screen tests passed. One of them failed first, and passed after a fix. On Postgres, 720 tests passed. A part of the server tests also ran on Python 3.11: 1,269 passed |

Stage 2 ran on a Postgres server that was already there. The `initdb` and `pg_ctl` commands above have not been run in this form.

A walk with a browser in real-data mode found one more fault: after sign-in, the online app never got past "Loading...". The fault was in `web/src/features/key/useKeyState.ts` and is fixed. The automatic test did not see it, because it does not use a browser.

The online demo with made-up data was then opened in a browser on the same Mac: every screen opened, a deposit was extended and approved, the viewer role worked, and the page fits a phone. The page came through the same forwarder code that Cloudflare runs. A direct call to the server was refused. The password and team screens were also used in a browser, with the stand-in for Supabase.

**Not run:** the Supabase checks S1 to S7, anything on Windows, the real Google Cloud, Cloudflare and Supabase, a live Ask FinHive question, and a page on paper.

## Go or no-go

| For | Decision |
|---|---|
| Your own test on Windows | **Go** |
| The online demo with made-up data | **Go** for the redeploy, from a commit that contains `2df3e90`, then check D1 to D3 |
| The zip for the client | **Wait** for a passed Windows test and Kanishk's OK |
| Real client data online | **No-go.** See the list below |

What is missing before real data goes online:

1. **A run of the passwords and team screens on a real Supabase project.** The screens work with Supabase sign-in, but only a stand-in tested them. Do the set-up in `docs/security/supabase-accounts.md`, then the checks S1 to S7. It includes "Require current password when changing password" and a review of the Supabase rate limits.
2. **A rehearsal of the ledger move.** `move_ledger` copies a PC ledger to an empty server database. It was tested on a Postgres server on one Mac only. Do the rehearsal in `docs/CLOUD_MIGRATION.md` on a separate Supabase project first.
3. **The go-live list is not done:** the client's written OK, the data-protection check, a backup and restore on the real database, and a test on the real servers.

Also good to know: on a PC and online, 5 wrong passwords in 15 minutes lock that internet address, not only that person. In an office that shares one address, one person can lock out the others for 15 minutes.

## Takeaway

Run stage 1 on the Windows PC first: one command shows if the whole PC version works there. Then do the Windows playbook, and send Claude the results.
