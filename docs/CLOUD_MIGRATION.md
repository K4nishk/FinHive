# Move a PC ledger to the server

For Kanishk. The command is `python -m finhive_app.tools.move_ledger`. The code is in `src/FinHive/finhive_app/tools/`.

**Not run on a real Supabase project.** Nobody ran this command against a real Supabase or Google Cloud project, and nobody ran it on Windows. The automatic tests and one rehearsal with the demo ledger used a Postgres server on one Mac. Do the rehearsal below on a real Supabase project before you move real data.

## What it is

The command copies the ledger of one PC into an empty server database. The PC ledger is a SQLite file, encrypted with the key of the PC. The server is a Postgres database with a key of its own. The command opens each value with the PC's key and seals it again with the server's key.

Everything goes in as one step. Before it saves, the command reads all the rows back from the server and compares each value. If one value is different, or if the connection breaks, the server stays empty.

The command never changes the PC ledger.

## In everyday words

Think of a move from one office to another. Each file is in a locked cabinet. You open the old cabinet, copy each page, and lock the copies in the new cabinet, which has a new lock. Then you put the old page and the new page side by side and compare them. Only when each page is the same do you hang the sign on the new door.

The old cabinet stays full and locked in the old office. You throw nothing away until you are sure.

## A real example

An office has used FinHive on one PC for a year. The owner now wants to work from home too. On a Friday evening everybody stops. You close FinHive, run the command, and check the lists online. On Monday the office works online, and nobody uses the PC ledger again.

## The direct answer: what moves and what does not

| Moves | Stays on the PC |
|---|---|
| Securities, deposits and closed securities | Accounts, passwords and roles |
| Reports, their rows, who changed them and who approved them | Sessions |
| People, their PAN and the PAN history | Both keys: each side keeps its own |
| The last number of each month, so that no reference number is used twice | Spend counts of Ask FinHive |
| Questions to Ask FinHive, with the feedback. Each one keeps its own cost figure as history. It does not count as spend on the server | Timings and usage totals of the app |
| The theme and colours of each person | Log files, exports and backups |

The row numbers and the version numbers stay the same. The records have no organisation of their own. They belong to the one organisation of the server.

### People

A PC account does not exist on the server. The records keep a long user id and not a name. So you tell the command who each person is online, one time for each person:

```text
--map-user <PC user id>=<server user id>
```

- The dry run shows each PC user id, with the user number and the role from **Account settings**.
- The server user id is the `UID` in Supabase.
- Each person on the PC needs a member of their own online. Two people cannot become one, because the record must still say who approved what.
- For a person who left, make an account in Supabase and add it as a viewer. After the move, switch it off. Their name stays with their work, and they cannot sign in.

## What you need

1. The PC with the ledger, and its key. If the key is on a drive, plug the drive in.
2. The same release of FinHive on the PC and on the server.
3. An empty server database with its first owner. Follow `docs/security/supabase-accounts.md`, steps 1 to 3.
4. An account and a role on the server for each person in the PC records.
5. The address of the Supabase **Session pooler** (port 5432), with `?sslmode=verify-full` at the end, and the CA certificate file.
6. The server's own key, in Secret Manager. It must not be the key of the PC. The command refuses that.
7. A PC that you trust. During the move it can read the ledger, the server database and both keys.

**Caution:** Do not type an address or a key in the command itself. The command has no option for them. It takes them from the environment, or it asks for them and shows nothing while you type.

## Rehearsal with made-up data

Use a separate Supabase project for this, and delete the project after it. Do not use the project for the real data.

These are the commands for a Mac. The commands for Windows are in the next section.

1. Start the demo ledger with `./run_local_mac.sh demo`.
2. Make the owner's account when the browser asks for it.
3. Approve the report that waits. The rehearsal then has a person to map.
4. Stop FinHive with Ctrl+C.
5. Prepare the rehearsal project: `docs/security/supabase-accounts.md`, steps 1 to 3. The project then has one owner.
6. Go to the app folder and start its Python environment:

   ```bash
   cd src/FinHive
   source .venv/bin/activate
   ```

7. Point the command to the demo ledger and to the CA certificate:

   ```bash
   export FINHIVE_DB_PATH="$HOME/finhive-demo/demo.db"
   export FINHIVE_DATABASE_CA_FILE=/absolute/path/to/the-ca-certificate.pem
   ```

8. Make a key for the rehearsal. It stays in this window only:

   ```bash
   export FINHIVE_KEY_VERSION=1
   export FINHIVE_MASTER_KEY_V1="$(python -c 'import base64,secrets;print(base64.b64encode(secrets.token_bytes(32)).decode())')"
   ```

9. Do the dry run. Type the address of the rehearsal database when it asks:

   ```bash
   python -m finhive_app.tools.move_ledger
   ```

   It must say "This PC holds the demo ledger (made-up data)" and show one person as **NOT MAPPED**.

10. Do the dry run again with the map. It must end with "Dry run: nothing was written".

    ```bash
    python -m finhive_app.tools.move_ledger --map-user <PC user id>=<server user id>
    ```

11. Do the move:

    ```bash
    python -m finhive_app.tools.move_ledger --write --map-user <PC user id>=<server user id>
    ```

    Each table must show "the same". The last line must start with "Moved and compared".

12. Run step 11 again. The command must refuse, because the server is not empty.
13. Close the terminal window. The key and the settings go with it.

For a full rehearsal, deploy the service on this project with the same key, and sign in. A demo ledger starts online without the go-live setting.

## The real move

Do this when nobody works. Do not do it before the go-live list below is done.

### 1. Prepare, on an earlier day

1. Put the same release on the PC and on the server.
2. Add each person online, with the correct role.
3. Do the dry run on the PC (part 3 below). Write down the map of people.
4. Tell the office when to stop.

### 2. Make the backups and stop FinHive

1. Finish or decline the reports that wait, if you can.
2. In **Account settings**, select **Download key backup**. Write down the 6 words.
3. Close FinHive on the PC.
4. Copy the full data folder (`src/FinHive/data`) to a drive. Do not keep this copy and the key backup in one place.
5. Stop the online service, or make sure that nobody can use it yet.

FinHive cannot start on the PC while the command runs. The command also refuses to run while FinHive is open.

### 3. Give the settings

On Windows, open PowerShell in `src\FinHive`. Check each name against your own project first:

```powershell
$env:FINHIVE_DATABASE_CA_FILE = "C:\path\to\the-ca-certificate.pem"
$env:FINHIVE_KEY_VERSION = "1"
$env:FINHIVE_MASTER_KEY_V1 = gcloud secrets versions access latest --secret=FINHIVE_MASTER_KEY_V1
```

On a Mac:

```bash
export FINHIVE_DATABASE_CA_FILE=/absolute/path/to/the-ca-certificate.pem
export FINHIVE_KEY_VERSION=1
export FINHIVE_MASTER_KEY_V1="$(gcloud secrets versions access latest --secret=FINHIVE_MASTER_KEY_V1)"
```

These names always mean the **server's** key here. The version must be the one that the service uses. If you leave the two key settings out, the command asks for them.

The command finds the PC's key by itself, in the data folder or at its saved place. If your PC key is in `.env`, give it with these names: `FINHIVE_PC_KEY_VERSION` and `FINHIVE_PC_MASTER_KEY_V1`.

If your ledger is not in the data folder, set `FINHIVE_DB_PATH` too.

### 4. Dry run

```powershell
.venv\Scripts\python.exe -m finhive_app.tools.move_ledger --map-user <PC user id>=<server user id>
```

Type the address of the server database when it asks. Give one `--map-user` for each person. Then check three things:

- The first line says "This PC holds a real ledger".
- The numbers of rows are what you expect.
- Nobody is **NOT MAPPED**, and each person points to the correct UID.

### 5. Write

Run the same command with `--write`. Wait for the line "Moved and compared". Do not close the window before it.

### 6. Check online

1. Close the PowerShell or terminal window.
2. Run the backup job of the server, and check that it is green.
3. Start the online service. A real ledger needs the go-live setting and Supabase sign-in.
4. Sign in as the owner.
5. Compare Securities, Deposits and Reports with the PC. Compare the totals, and open five records of each list.
6. Search for one name. This proves that the search works with the new key.
7. Open a decided report. It must show the correct role for the person who approved it.
8. Open People and look at the PAN history.
9. Switch off the accounts of people who left.

To compare with the PC, you must open FinHive there again. Look only. What you change there now does not go online.

A report that passed its end date goes away at the first start online, as it does on the PC.

## If it fails

**Direct answer:** the PC ledger is always as it was. The server is empty, or it has the complete ledger. There is no half move.

| What it says | What to do |
|---|---|
| FinHive is open on this PC | Close FinHive. Close a second window too |
| The PC ledger, or the server database, is not up to date | PC: start this release once, then close it. Server: run `upgrade_ledger` |
| A key rotation of the PC ledger is not finished | Start FinHive once on the PC, then close it |
| The key of the PC ledger is not usable | Plug in the key drive. For a key in `.env`, use the `FINHIVE_PC_` names |
| The server's key is also a key of this PC | The environment holds the PC's key. Give the server's key |
| Must carry `sslmode=verify-full` | Correct the end of the address and set the CA file |
| Another process is using the server database | Stop the online service, then try again |
| The server database is not empty | The move is already done, or the project has data. See below |
| A server user id is not a member | Add the person with `add_member` |
| The server does not hold what was sent | Nothing was saved. Do not try again. Send Claude the table name |
| It is not known if the move was saved | Do the dry run again. "Not empty" means that the full move is there |
| The move stopped, or the command stopped | Do the dry run again, and correct what it says |

The office can continue on the PC after a failed move. Nothing is lost.

### To start again from an empty server

Do this only before the office works online.

**Caution:** This deletes all FinHive data in the server database, with the members and their roles. Make sure that you are in the correct project and that the PC ledger is good.

1. In the SQL editor of Supabase, run `DROP SCHEMA finhive CASCADE;`
2. Run `upgrade_ledger --backup-confirmed` and `add_member` again (`docs/security/supabase-accounts.md`, step 3).
3. Start again at part 4, the dry run.

## When to retire the PC ledger

From the first change online, the server has the only correct ledger. **Never work in both.** The command cannot bring a later change across, because it writes only to an empty server.

*Proposed*, for you to decide with the office:

1. **On the day of the move:** close FinHive on the PC, and remove its shortcut. Keep the data.
2. **For one month and one month-end:** keep the PC ledger as a reference that nobody changes.
3. **Before you delete it:** restore one server backup into a test project and open it. A backup that nobody restored is a hope, not a backup.
4. **Then:** keep one ledger backup and its key backup, in two places, for as long as the accountant asks. Delete the data folder on the PC.

If the server fails in the first days and no work was done online, the office can go back to the PC. After the first change online, go back only with a backup of the server.

## Open go-live list

No record in this repository shows that any of these is done. Do not move real client data before they are.

- [ ] The client's written OK for data online.
- [ ] The data-protection check.
- [ ] The rehearsal above on a real Supabase project, with TLS and the Session pooler.
- [ ] The dry run on the real Windows PC.
- [ ] The Supabase checks S1 to S7 in `docs/testing/E2E_PLAYBOOK.md`.
- [ ] A backup of the real server database, and a restore of it into a test project.
- [ ] The server's key in Secret Manager, and a second copy in a safe place away from the backups.
- [ ] `python -m finhive_app.tools.check_rls` passes on the real database.
- [ ] A test on the real servers: Google Cloud, Cloudflare and Supabase together.
- [ ] A security test of the real servers by a separate person. Claude reviewed the code and did not attack a running copy.

## The takeaway

Do the rehearsal on a throwaway Supabase project this week, with the demo ledger. It is the first run on a real server, and it costs you nothing if it fails.
