# Rotating the encryption key

Lane W-ACCT, wave 4 release (decisions Q139 to Q149). The code is in
`src/Loan Manager/loan_manager/infrastructure/security/key_rotation.py` and `key_backup.py`.

## What it is

FinHive encrypts every name, group, amount and agent note in the ledger with AES-256-GCM
(ARB D-15). The master key lives in `data/encryption/master_key.key`. A rotation:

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
- It does not rotate a key from the environment.

## Takeaway

Download a key backup today, and again after each rotation. Keep the 6 words somewhere other
than this computer.
