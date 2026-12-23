# Rotating the encryption key

Lane W-ACCT, wave 4 release (decisions Q139 to Q149). The code is in
`src/Loan Manager/loan_manager/infrastructure/security/key_rotation.py` and `key_backup.py`.

## What it is

FinHive encrypts every name, group, amount and agent note in the ledger with AES-256-GCM
(ARB D-15). The master key lives in `data/encryption/master_key.key` until the owner gives it a
place outside FinHive (see `docs/KEY_MANAGEMENT.md`, "where the key file is kept"). After that,
read "the key file" below as the file at the saved place, and plug that drive in first. The
rotation record stays in `data/encryption/`. A rotation:

1. Makes a backup of the ledger. If the backup fails, nothing changes.
2. Adds a new master key to the key file and makes it the current version. The old master keys
   stay in the file, because every older backup was encrypted with them.
3. Re-encrypts every encrypted value and recalculates every blind index, in one transaction
   that holds the ledger's write lock. Either every row moves, or none does.
4. Writes `data/encryption/rotation.json` (dates and version numbers only).
5. Rotates the web sign-in key. Every web session ends, so each person signs in again.

The rotation runs under the ledger upgrade lock (#111), in the only FinHive process (Q160). It
refuses when another FinHive process is open.

## In plain words

Think of a safe-deposit box with a key. Rotating the key means: you photocopy what is in the
box, you get a new lock and key, you move everything into the new lock, and you keep the old
key in an envelope because your photocopies still open with it. A thief who stole a copy of
the old key last year can't open the box as it is today.

## A real case

Your old laptop went to a repair shop with a copy of the key file on it. You aren't sure who
saw it. You open Account settings and press **Rotate now**. A minute later, every row in the
ledger uses the new key, and you sign in to FinHive Web again.

The rotation does not make your backups safe. The leaked old key still opens every ledger
backup made before the rotation. That includes the backup that the rotation itself made,
`data/backups/before-key-rotation-<date>.db`, next to the ledger. Treat all of those backups
as exposed. Keep them where the person with the old key cannot get them, or delete the ones
that you do not need. Until SQLite reuses them, the ledger file's free pages and its `-wal`
file can also hold values under the old key (see "What it does not do").

## When it runs

- **Automatically**, at start-up, when 90 days have passed since the last rotation. Before the
  first rotation, the 90 days count from the first start of this version. The desktop does
  this too, with no new screen (Q147).
- **On demand**: Account settings, Encryption key, **Rotate now** (owner only).
- **Never** for a key set in the environment (`.env`, `setx`). The page shows "Your key is set
  in .env". See "A key set in .env" below.
- **Never** on the hosted service. **Rotate now** answers "this ledger is hosted" and changes
  nothing. You rotate it with the job in "A hosted ledger" below, once a year and after an
  incident.

The owner sees these banners at the top of FinHive Web and on the Account page. Each one links
to this page.

- From 14 days before the due date: the rotation is due soon.
- On and after the due date: the rotation is overdue (in red). For example, the automatic
  rotation could not make its backup.
- After each rotation, until you download a new key backup and select **I wrote down the 6
  words**, then **Done**: download a new key backup. Your old key backup does not hold the new
  key. A download alone does not remove this banner, because a file without its 6 words does
  not open.

## A key set in .env

FinHive does not rotate a key that it did not make. To let FinHive rotate it, move the key into
the key file:

1. Close FinHive and FinHive Web.
2. Open `.env` (or `ops/.env.local`).
3. Copy each line that starts with `FINHIVE_MASTER_KEY_V` or `FINHIVE_KEY_VERSION`.
4. Paste the lines into `data/encryption/master_key.key`. Make the file if it is not there.
5. Remove the same lines from `.env`. On Windows, also remove any `setx` values with the same names.
6. Start FinHive. FinHive limits the key file to your user account.
7. Open Account settings, Encryption key, and make sure that it shows "the key file FinHive made".
8. Select **Rotate now**, then **Download key backup**.

**Note:** these steps are for an install with no saved place. If `data/key_location.json` exists,
FinHive reads the key from that place and does not read `data/encryption/master_key.key`. Put
the lines in the key file at the saved place instead.

If `master_key.key` is there already at step 4, stop and keep both. Find out which key your
ledger uses before you change either. FinHive does not start with a key that cannot read the
ledger, so a wrong choice stops the start but loses no data.

A key that stays in `.env` is never rotated: FinHive does not re-encrypt rows for it.

## If a rotation stops half way

The key file is written before the rows move. The new key file holds both keys, so FinHive
still reads every row. At the next start, FinHive finishes the rotation. It re-encrypts only
the rows that still use the old key, then rotates the sign-in key.

If the rows fail to move after **Rotate now** wrote the new key, the page says "The new key is
in place; restart FinHive to finish moving the ledger to it." Restart FinHive. Do not select
**Rotate now** again: that adds one more key and does not finish the move.

## A hosted ledger (Cloud Run and Postgres)

Lane KEYROT (H-Q31, decision Q192). The code is in
`src/Loan Manager/loan_manager/tools/rotate_server_key.py`.

**Direct answer:** on the hosted service, you do not press **Rotate now**. You add a new key to
Secret Manager, run one Cloud Run job that moves every row to it, and then remove the old key.
**Rotate now** answers "no" on a hosted ledger, and it changes nothing.

### Why it is different

The hosted service has no key file. It reads its keys from environment variables that Cloud Run
takes from Secret Manager, and it never makes a key (a key made on the container's disk is gone at
the next start). The ledger is a Postgres database, so there is no ledger file to back up and no
second FinHive to close. The rotation is a job that you start, once, on purpose.

### In plain words

Think of a shop that changes the lock on its stockroom. First you cut the new key and give it to
the staff, so that both keys open the door for a day. Then one person goes through the room and
moves every box into the new lock's cabinet. Only when the last box has moved do you throw away
the old key. If the person stops half way, the boxes in the middle go back to where they were.

### A real case

Your cloud account was open to a contractor for a day, and you cannot be sure that nobody read
the key in Secret Manager. Or the year is over, and the rotation is due. You add
`FINHIVE_MASTER_KEY_V2`, deploy, run the job, and look at its count. From then on, a person who
has only the old key can open no row of the live ledger. The backups from before are a different
matter: see "What it does not do" below.

### When to do it

- **Yearly**, on the date you keep in your calendar.
- **After an incident** that may have shown the key to someone.

### The steps

Every command below is marked **check before running**: read each one against your own project,
region, service and secret names. FinHive does not run `gcloud` for you. The names here are the
ones in `deployment_setup_guide.md` Part A: project `finhive-staging`, region `asia-south1`,
service account `finhive-api@finhive-staging.iam.gserviceaccount.com`. Change `<service>` and
`<image>` to the names that your service uses. Use `2` for the new version if the old one is `1`.

1. **Make the new key.** It is a new secret, `FINHIVE_MASTER_KEY_V2`. The key goes into Secret
   Manager and nowhere else: do not print it, and do not save it in a file. Check before running:

   ```bash
   python3 -c "import base64,secrets;print(base64.b64encode(secrets.token_bytes(32)).decode(),end='')" \
     | gcloud secrets create FINHIVE_MASTER_KEY_V2 --data-file=- \
         --replication-policy=user-managed --locations=asia-south1
   gcloud secrets add-iam-policy-binding FINHIVE_MASTER_KEY_V2 \
     --member="serviceAccount:finhive-api@finhive-staging.iam.gserviceaccount.com" \
     --role="roles/secretmanager.secretAccessor"
   ```

2. **Deploy the service with both keys.** Keep `FINHIVE_MASTER_KEY_V1`, add
   `FINHIVE_MASTER_KEY_V2`, and set `FINHIVE_KEY_VERSION=2`. Keep every other setting as it is.
   From now on, the service writes under key 2 and reads rows under key 1 or key 2. Check before
   running:

   ```bash
   gcloud run services update <service> --region=asia-south1 \
     --update-secrets=FINHIVE_MASTER_KEY_V2=FINHIVE_MASTER_KEY_V2:latest \
     --update-env-vars=FINHIVE_KEY_VERSION=2
   ```

   Wait until the new revision serves all traffic (`gcloud run services describe <service>
   --region=asia-south1`). The job must not start while an old revision still writes under key 1.

3. **Run the backup (A6).** Run the backup job by hand in the private `finhive-ops` repository,
   and check that it is green. The job below refuses to start until you say that you did this.
   This backup is the only way back: a Postgres ledger has no `before-key-rotation` file copy.

4. **Make and run the job.** It uses the same image, the same service account, and the same
   environment and secrets as the service, with the command from this repository. Copy the
   database and key settings from the service: the lines marked `...` stand for them. It tries
   once (`--max-retries=0`), so a failure never repeats on its own. Check before running:

   ```bash
   gcloud run jobs create finhive-rotate-key --region=asia-south1 \
     --image=<image> \
     --service-account=finhive-api@finhive-staging.iam.gserviceaccount.com \
     --set-secrets=FINHIVE_MASTER_KEY_V1=FINHIVE_MASTER_KEY_V1:latest,FINHIVE_MASTER_KEY_V2=FINHIVE_MASTER_KEY_V2:latest,... \
     --set-env-vars=FINHIVE_KEY_VERSION=2,... \
     --command=python \
     --args=-m,loan_manager.tools.rotate_server_key,--backup-confirmed \
     --max-retries=0 --task-timeout=600
   gcloud run jobs execute finhive-rotate-key --region=asia-south1 --wait
   ```

   Copy every other `--set-env-vars` and `--set-secrets` entry that the service has, the
   database URL and the database password secret included. The job must connect as the same
   database role as the service: that role can read every row, and another role may see none.

5. **Check.** Read the job's log. Check before running:

   ```bash
   gcloud run jobs executions list --job=finhive-rotate-key --region=asia-south1
   gcloud logging read 'resource.type="cloud_run_job" AND resource.labels.job_name="finhive-rotate-key"' \
     --limit=20 --format='value(textPayload)'
   ```

   Look for one line: `<n> rows re-encrypted under key version 2`. The job prints counts and a
   version number only. If it says that nothing was changed, no row moved: read the sentence, fix
   the cause, and run it again. A second run is safe, and it prints `0 rows` when the work is
   done. Then open the app, sign in, and open a security list.

6. **Deploy again with the old key unmapped.** Remove `FINHIVE_MASTER_KEY_V1` from the service
   (and from the job), and leave `FINHIVE_KEY_VERSION=2`. The service now refuses to start if
   any row still names key 1, so a missed row stops the deploy and not a customer. Check before
   running:

   ```bash
   gcloud run services update <service> --region=asia-south1 \
     --remove-secrets=FINHIVE_MASTER_KEY_V1
   gcloud run jobs delete finhive-rotate-key --region=asia-south1
   ```

7. **Disable the old secret version.** Disable it. Do not destroy it: you need it to read a backup
   made before the rotation. Check before running:

   ```bash
   gcloud secrets versions disable 1 --secret=FINHIVE_MASTER_KEY_V1
   ```

   The free Secret Manager amount is 6 active versions a month, so a disabled version also keeps
   you under it.

### If something goes wrong

- **The job fails or stops half way.** Every row moves in one transaction, so a failure leaves
  every row on key 1, and the service (which holds both keys) still works. Read the sentence it
  printed. Fix the cause. Run the job again.
- **Another process holds the ledger's upgrade lock.** The job waits one minute, then stops and
  changes nothing. Wait for the other process to end, then run it again.
- **The job says that a value cannot be read.** The key that the ledger was last under is not
  mapped. Map the old key again (step 2), and run the job again.
- **You deployed step 6 too soon.** The service refuses to start and says that the encryption key
  is not usable. Map the old key again, deploy, and run the job again.

### What it does not do

- It does not make old backups safe. Every backup made before the rotation (the A6 backup of
  step 3 too) still opens with the old key. After an incident, treat them as exposed, and delete
  the ones you do not need.
- It does not erase old values from Postgres at once. The database's write-ahead log and any
  point-in-time copy hold the old ciphertext until the host removes them.
- It does not end any web session and does not change the sign-in key. The desktop rotation does both.
- It does not run by itself. Nothing rotates the hosted key on a timer: the date is yours.
- It does not move a value that no mapped key can read. It stops and changes nothing.

### Reminders before the date (lane KEYDUE, Q199)

**Direct answer:** the hosted ledger keeps the date the key is due (one year after the last
rotation). Account settings shows the days left, the owner sees a banner at 30, 7 and 2 days and
when it is overdue, and an email goes to up to 5 addresses at the same points. Each reminder
goes once per point per due date. The date is stored in the ledger table `hosted_key_state`; the
addresses are stored encrypted, so key rotation re-encrypts them with the rest.

Every command below is marked **check before running**: read each one against your own project,
region and secret names. FinHive does not run `gcloud` for you.

- **Before the first deploy with this version.** Migration 0015 adds the table. A hosted start
  refuses a pending migration, so run the upgrade first, after the A6 backup job is green:
  `python -m loan_manager.tools.upgrade_ledger --backup-confirmed`. The first start after that
  writes the date, counting from that day. Rotate once with the steps above to set a real date:
  the job prints `next rotation due YYYY-MM-DD`.
- **Make the Gmail app password.** Use a Google account that sends the mail (2-step verification
  must be on), open the account's security page, then "App passwords", and make one named
  "FinHive reminders". It shows 16 letters once. Put it in Secret Manager and nowhere else. Do
  not type it into the command: a command line is kept in the shell's history and shows in the
  process list. The `read` below takes it from the keyboard without showing it, and `unset`
  forgets it. Check before running:

  ```bash
  read -rs P    # type or paste the 16 letters, then Enter: nothing is shown
  printf '%s' "$P" | gcloud secrets create FINHIVE_SMTP_PASSWORD \
    --data-file=- --replication-policy=user-managed --locations=asia-south1
  unset P
  gcloud secrets add-iam-policy-binding FINHIVE_SMTP_PASSWORD \
    --member="serviceAccount:finhive-api@finhive-staging.iam.gserviceaccount.com" \
    --role="roles/secretmanager.secretAccessor"
  ```

- **Give the service the sender and the password.** `FINHIVE_SMTP_FROM` is the Gmail address; the
  password is a secret, not a plain setting. Check before running:

  ```bash
  gcloud run services update <service> --region=asia-south1 \
    --update-env-vars=FINHIVE_SMTP_FROM=<the gmail address> \
    --update-secrets=FINHIVE_SMTP_PASSWORD=FINHIVE_SMTP_PASSWORD:latest
  ```

  With no password the service sends nothing and takes no reminder; the banner still shows.
- **The daily call.** The reminder check runs inside the call the Cloud Scheduler job already
  makes to `POST /api/internal/purge` (same OIDC caller and audience). It must run every day, or
  every hour: a reminder is sent on the first call that sees the point, then never again.
- **Add the addresses.** The owner signs in, opens Account settings, then Encryption key, then
  "Reminder emails", and adds up to 5 addresses. Each new address is emailed one code and shows
  "waiting for confirmation" until the owner types that code in the same place; it gets no
  reminder before that. The code works once and for 24 hours. If it was lost or expired, "Send a
  new code" sends another (one a minute); "Remove" drops the address. Addresses saved before this
  step count as confirmed.
- **Send one test.** Run the test in the same environment as the service (a Cloud Run job with
  the service's env and secrets, command `python -m loan_manager.tools.send_key_reminder_test`).
  It sends one message marked TEST to every confirmed address, takes no reminder and changes
  nothing. If
  it prints a sentence, read it: the three it can say are "refused the login" (check the sender
  and the app password), "could not be reached" (smtp.gmail.com port 587) and "could not be
  delivered". Check before running:

  ```bash
  gcloud run jobs create finhive-reminder-test --region=asia-south1 \
    --image=<image> --command=python --args=-m,loan_manager.tools.send_key_reminder_test \
    --service-account=finhive-api@finhive-staging.iam.gserviceaccount.com \
    --set-secrets=FINHIVE_MASTER_KEY_V<n>=FINHIVE_MASTER_KEY_V<n>:latest,FINHIVE_SMTP_PASSWORD=FINHIVE_SMTP_PASSWORD:latest,...
  gcloud run jobs execute finhive-reminder-test --region=asia-south1 --wait
  gcloud run jobs delete finhive-reminder-test --region=asia-south1
  ```

  Copy the service's other `--set-env-vars` and `--set-secrets` entries (the database URL, the
  key version, `FINHIVE_HOSTED`, `FINHIVE_SMTP_FROM`) as in step 4 above.

## Back up the key

Account settings, Encryption key, **Download key backup**:

1. Type your own FinHive password, then select **Download**. The file and its 6 words together
   open your ledger, so FinHive asks who you are first (Q182). A wrong password counts as a
   failed sign-in.
2. FinHive makes a new 6-word passphrase and shows it once.
3. The browser saves `finhive-key-backup-<date>.json`.
4. Write the 6 words down. Keep them apart from the file.
5. Select **I wrote down the 6 words**, then **Done**. If you close the box another way,
   FinHive still asks for a new key backup.

The file holds the key file encrypted with AES-256-GCM. The key for that comes from argon2id
(64 MiB, 3 passes, 4 lanes) over the passphrase. The header is bound to the ciphertext, so a
changed file does not open. Make a new backup after each rotation, because the old backup does
not hold the new key.

## Restore the key on a new computer

1. Close FinHive and FinHive Web.
2. Open a terminal in `src/Loan Manager`.
3. Run `python -m loan_manager.infrastructure.security.key_backup restore <backup file>`.
4. Type the 6 words when it asks.
5. Start FinHive.

The command refuses while a FinHive is open. It refuses to replace a key file that is still
there. It writes the key only after it proves that the key reads the ledger.

A key backup made before a rotation holds only the old key, and the ledger now uses the new
one. Then the command says that the key does not read this ledger, and it names the newest
`before-key-rotation-<date>.db` ledger backup. That backup uses the old key. Restore it, then
run the key restore again. Rows written after that backup are not in it. This is why you
download a new key backup after each rotation.

## What it does not do

- It does not remove the old keys. A person who steals the key file today also gets the old
  keys. Rotation protects against a key that leaked in the past, not against theft of the
  key file now (ARB D-15 records that limit).
- It does not make older ledger backups safe. Every backup made before a rotation, the
  rotation's own `before-key-rotation-*` backup too, still opens with the old key. After a
  leak, treat them as exposed (see "A real case").
- It does not erase the old ciphertext from the ledger file's free pages or from the `-wal`
  file before SQLite checkpoints it. The old key still reads those pages. Close FinHive and run
  `VACUUM` by hand if that matters to you.
- It does not rotate a key from the environment. A hosted ledger has its own steps: see "A hosted ledger".

## Takeaway

Download a key backup today, and again after each rotation. Keep the 6 words somewhere other
than this computer.

On the hosted service, rotate once a year and after an incident: add the new key, run the job,
then unmap the old key and disable it (never destroy it).
