# Key management (ADR-2.3, KCH-97)

How `key_data` and `key_index` are derived, how rotation works, and how to
back up and restore a master key. See `output/Loan Manager/mvp2/mvp2_ard_v2.2.0.md`
§"Key management" for the design rationale; this document is the operational
procedure. Code: `finhive/db/keys.py`, `finhive/db/encryption.py`,
`finhive/db/blind_index.py`.

## Derivation

One 32-byte master key per `key_version`. Everything else is derived, never
stored, and `key_data` and `key_index` are derived **independently** from
the master -- never one from the other:

```
master --HKDF(info="finhive-aes-gcm-key-v1")-->          key_data  (AES-256-GCM)
master --HKDF(info="finhive-blind-index-hmac-key-v1")--> key_index (HMAC-SHA256)
```

Distinct info strings give domain separation -- the two derived keys are
computationally independent, and callers must pass each to the correct
function. Deriving both directly from the master rather than chaining
one through the other means exposure of `key_data` -- which happens on
every encrypt/decrypt call, far more often than the master itself is
touched -- never also reveals `key_index` (ADR-2.3: "Never the same key for
both -- reusing it lets a blind index leak information about the
encryption key's use").

## Where the master lives

| Phase | Where |
|---|---|
| M1a (local, single user) | Base64 in `ops/.env.local` (`FINHIVE_MASTER_KEY_V<n>`), gitignored, never committed; OS keychain if available |
| M3+ (hosted) | Supabase Vault or a KMS, fetched at boot and held in memory only |

`finhive/db/keys.load_key_ring` takes an `env` mapping so swapping the M1a
source for a KMS-backed one at M3 changes only what gets passed in, not any
caller.

## FinHive: where the key file is kept

This section applies to FinHive Web on a PC (lane KEY, decisions Q212 to Q214). A hosted
FinHive and a key set in `.env` are not changed: they have no set-up step and no locked screen.

### What it is

The master key file and the ledger it opens are kept apart. At the first start FinHive makes the
key in `data/encryption/master_key.key`, as before. After the owner signs in, FinHive asks for a
new place, and it cannot be used until the key is there. A client who upgrades sees the same step.

`data/key_location.json` holds the kind of store, the folder path and a check value of the key.
The check value works one way only: it tells a key apart from another key, and nobody can turn it
back into the key. The file never holds the key.

### In plain words

A key taped to the lid of a cash box protects nothing: whoever takes the box has both. So the
key goes on your own key ring, a pendrive, and the box stays on the desk.

### A real case

Someone copies the whole FinHive folder to a USB stick while the owner is at lunch. Before this
change the copy held the ledger and its key. Now it holds a locked ledger and no key.

### Give the key a place (owner)

1. Sign in as the owner.
2. Choose a drive, or select **Another folder** and type the path.
3. Type your password, then select **Save the backup file**.
4. Write down the 6 words. Keep them and the file apart from the drive.
5. Type word 2 and word 5, then select **Save the key here and check it**.
6. FinHive offers a new key once, because the old key was in its own folder. Select **Make a new
   key** or **Not now**.
7. After a new key, sign in again. Before the app opens, FinHive shows **Save a backup of the new
   key**. Type your password, save the file, write down the 6 words and confirm. The backup from
   step 3 does not open the new key. If you close the browser tab first, a banner asks for the
   backup instead.

FinHive writes the new copy, reads it back and proves that it opens the ledger. It then saves
the location, and only after that it deletes the old copy. It reads the new place once more
after that. One folder can have two names, and then the "old copy" was the new one: FinHive
writes the key again. If a step fails, the old key stays in use and nothing changes. To move the
key later: **Account settings**, **Change location**.

FinHive refuses a folder inside the FinHive folder, the data folder or the ledger's folder. This
includes links, junctions, `..` and another letter case. A network or mapped-drive name is
refused when Windows reports it as the same folder. It also refuses a folder that holds another
key.

**CAUTION:** Do not choose a folder that has the FinHive folder inside it. A copy of that folder
holds the key and the data together. The screen warns about this. FinHive does not refuse it.

**Note:** most pendrives use exFAT, which cannot limit who reads a file. FinHive allows them and
says so on the screen. Whoever holds such a drive holds the key.

**Note:** on an NTFS drive FinHive limits the key file to your Windows account. A new PC or a new
account may not be able to read it. Restore from the backup file there.

### Start, and the locked screen

FinHive reads the key at start and when it is unlocked. After that you can remove the drive.

If the key is not at its saved place, FinHive is **locked**. It opens no ledger, runs no job and
answers every data request with 423. It **never makes a new key**, because a new key cannot read
old data.

- Drive not plugged in: plug it in, then select **Look again**.
- Drive back under another letter or name: FinHive looks in the same folder on the other drives.
  It takes a key only if the check value matches, and saves the new path.
- Drive lost or broken: select **The drive is lost or broken**. Give the backup file, the 6 words
  and a new place. After 5 wrong tries, wait 15 minutes. A restart also ends the wait.

The restore takes only a backup of your own key. It refuses a backup of another key, and one
from before your last rotation. It checks the backup and the words before it looks at the folder,
and it does not accept a network (`\\server\share`) or device path.

The locked screen needs no sign-in. Anyone who can use this PC can read the saved folder and the
drive names there.

If `key_location.json` is gone but the record of moves is there, FinHive is locked and offers the
restore. A run on another ledger, such as the demo, never makes a key while your ledger holds
encrypted rows.

Without the drive, the backup file and its 6 words, nobody can open the data.

A rotation and a key backup use the saved place, so the drive must be plugged in for both. A key
must hold every key version your ledger names, so an old drive or an old backup is refused while
some rows are under a newer key.

The command-line restore (`python -m finhive_app.infrastructure.security.key_backup restore
<backup file>`) still works while FinHive is closed. It refuses when the saved place holds its
key, and it refuses a backup of another key. Else it puts the key in the data folder, and FinHive
asks for a new place again. A backup file that asks for more than 128 MiB of memory to open is
not a FinHive backup, and is refused.

### Lock, idle lock and Lock down

A lock ends the running service inside FinHive, closes the ledger and drops the key from memory.
Python cannot promise that no copy of the bytes stays in memory until it is used again.

- **Lock** (everybody signed in) and 15 minutes with no use lock FinHive. The key drive, taken out
  and put back, opens it with no password. A drive that stayed in needs a sign-in.
- The third idle lock in a row, and **Lock down** (owner), always need a sign-in. A sign-in sets the
  count back to zero.
- "Needs a sign-in" means that FinHive makes a new sign-in key before it answers anybody, so every
  earlier session is over.
- `data/encryption/lock.json` holds the reason and the count, so a restart does not go round it. A
  damaged file asks for a sign-in.
- A key from the environment or a hosted service has no lock.

### The sign-in key

`data/auth/signing.key` holds a salt, not a key. The key that signs sessions comes from the master
key and that salt, so a copy of the data folder cannot make a valid session.

### Who moved the key

`data/encryption/key_moves.json` holds the last 50 entries: the time, the user number and one of
`set`, `moved` or `restored`. It holds no path and no key. **Account settings** shows them.

### What a deleted old copy leaves behind

FinHive deletes the old file. It does not wipe the disk, and a wipe is not reliable on an SSD.
The bytes can stay until the disk uses that space again. Copies that other programs made also
stay: Windows File History and restore points, OneDrive, Time Machine, disk images and
antivirus quarantine.

**CAUTION:** If another person could have had the old copy, select **Make a new key** after the
move (later: **Rotate now** in Account settings), then save a new key backup. If you do not, the old copy still opens the ledger. A rotation does
not protect older ledger backups: the old key still opens them. Delete the old ones you do not
need.

## Rotation

Rotation is incremental -- never a big-bang re-encrypt of every row:

1. Generate a new master and set it alongside the old one:
   ```bash
   export FINHIVE_MASTER_KEY_V2="<new base64 master>"
   export FINHIVE_KEY_VERSION=2   # new writes now use version 2
   ```
   Version 1's master (`FINHIVE_MASTER_KEY_V1`) stays set -- rows still at
   `key_version = 1` need it to keep reading.
2. New writes are encrypted under version 2 immediately (`FINHIVE_KEY_VERSION`
   controls that).
3. Migrate existing rows in the background, a batch at a time, with
   `finhive.db.keys.rotate_field` (amount columns) or
   `rotate_identity_field` (identity columns -- also recomputes the paired
   `_bidx`, since `key_index` changes with the master too):
   ```python
   ring = load_key_ring()
   new_blob, new_bidx = rotate_identity_field(
       row.borrower_name_ct, from_version=1, to_version=2, ring=ring, column="borrower_name",
   )
   # UPDATE securities SET borrower_name_ct = new_blob, borrower_name_bidx = new_bidx,
   #                  key_version = 2 WHERE id = row.id
   ```
   Reads are unaffected while this runs: a row's own `key_version` says which
   master decrypts it, and both masters are loaded throughout the migration.
4. Once no row references `key_version = 1` (`SELECT 1 FROM securities WHERE
   key_version = 1 LIMIT 1` returns nothing, checked across every table with a
   `key_version` column) **and** every cold archive, audit snapshot, or
   backup that could contain `key_version = 1` ciphertext has also been
   inventoried and migrated (a `pg_dump`, a report export, a disk snapshot --
   anything taken before step 3 completed is still on version 1 even after
   every live table is clean), retire it: remove `FINHIVE_MASTER_KEY_V1` and
   destroy the backed-up copy of that master (see below).

   Do not destroy the old master until this full inventory is done -- a live
   table scan alone does not prove version 1 is unused, and a lost master
   makes any ciphertext still on that version permanently unrecoverable.
   Test a restore from each archive/snapshot and verify row-level equality
   against a known-good sample before considering it migrated.

## Backup and restore

A lost master key means every row still on that `key_version` is
unrecoverable -- there is no other copy of the plaintext anywhere. Back a
master up **before** it encrypts any real data, not after:

1. Generate and store the master's base64 value in a secrets manager or
   offline vault separate from `ops/.env.local` (e.g. a password manager
   entry, a hardware-backed secret store, or printed and stored physically)
   before running the app against real security data with it.
2. Label the backup with its `FINHIVE_KEY_VERSION` number -- restoring the
   wrong version's master silently fails every `DecryptionError` check
   instead of restoring anything.
3. To restore: set `FINHIVE_MASTER_KEY_V<n>` in `ops/.env.local` (or the
   keychain/KMS equivalent) to the backed-up value and confirm it works
   before relying on it:
   ```python
   from finhive.db.keys import load_key_ring
   from finhive.db.encryption import decrypt_field

   ring = load_key_ring()
   decrypt_field(some_known_row.borrower_name_ct, ring.key_data(some_known_row.key_version))
   ```
   A successful decrypt of a known row is the restore verification -- an
   `ImportError`-free load or a well-formed base64 string is not enough proof
   the bytes are the *right* master.
4. Rotate away from any master that had its backup exposed (treat exposure
   like a compromise), following the rotation procedure above.
