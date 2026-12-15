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
saw it. You open Account settings and press **Rotate now**. A minute later, the ledger on your
computer opens only with the new key. Your old backups still open, because the key file keeps
the old key too. You sign in to FinHive Web again.

## When it runs

- **Automatically**, at start-up, when 90 days have passed since the last rotation. Before the
  first rotation, the 90 days count from the first start of this version. The desktop does
  this too, with no new screen (Q147).
- **On demand**: Account settings, Encryption key, **Rotate now** (owner only).
- **Never** for a key set in the environment (`.env`, `setx`). The page shows "Your key is set
  in .env". Change that key yourself, by hand.

The Account page shows a banner from 14 days before the due date, and when the rotation is
overdue (for example, the automatic one could not make its backup).

## If a rotation stops half way

The key file is written before the rows move. The new key file holds both keys, so FinHive
still reads every row. At the next start, FinHive finishes the rotation. It re-encrypts only
the rows that still use the old key, then rotates the sign-in key.

## Back up the key

Account settings, Encryption key, **Download key backup**:

1. FinHive makes a new 6-word passphrase and shows it once.
2. The browser saves `finhive-key-backup-<date>.json`.
3. Write the 6 words down. Keep them apart from the file.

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

## What it does not do

- It does not remove the old keys. A person who steals the key file today also gets the old
  keys. Rotation protects against a key that leaked in the past, not against theft of the
  key file now (ARB D-15 records that limit).
- It does not erase the old ciphertext from the ledger file's free pages. The old key still
  reads those pages. Run `VACUUM` by hand if that matters to you.
- It does not rotate a key from the environment.

## Takeaway

Download a key backup today, and again after each rotation. Keep the 6 words somewhere other
than this computer.
