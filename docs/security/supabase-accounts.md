# Passwords and the team with Supabase sign-in

For the owner of the online service. Supabase facts and dashboard names were read on 24 December 2026. Spec: Q230. The code is in `src/FinHive/finhive_app/infrastructure/auth/` and `src/FinHive/finhive_app/api/routers/account.py`.

**Not tried on a real project.** Nobody ran these steps on a real Supabase or Google Cloud project. The automatic test uses a stand-in for Supabase on one computer. Check each command against your own project before you run it.

## What it is

The online FinHive can use Supabase to sign people in. Supabase keeps the email addresses and the passwords. FinHive keeps the roles, in its `memberships` table.

In **Account settings** you can:

- change your own password
- add a bookkeeper or a viewer
- reset the password of a bookkeeper or a viewer
- switch a bookkeeper or a viewer off and on

## In everyday words

Supabase is the doorman of the building. He knows each face and each password. FinHive is the office inside, with a list of who can do what.

To change your own password, you ask the doorman yourself. To make or change a key for another person, FinHive needs the doorman's master key. That master key opens every door. So you give it to FinHive only if you want those two buttons.

## A real example

A new bookkeeper starts on Monday. You click **Add a member** and type their email. FinHive shows a temporary password one time. They sign in, and FinHive immediately asks for a new password. Nothing else opens before they choose it.

## The direct answer: what works with and without the secret key

The secret key is the setting `SUPABASE_SECRET_KEY`. It is optional. Without it, **Add a member** is greyed out and **Reset password** is not there.

| Action | Without the secret key | With the secret key |
|---|---|---|
| Change your own password | Works | Works |
| Add a member | 409 `team_key_missing` | Works |
| Reset a password | 409 `team_key_missing` | Works |
| Switch a member off or on | Works | Works |
| See the email addresses in **My team** | Only your own | All |

## Set-up, from an empty Supabase project to a first member

Before you start, the server and its database must be in place. The server deployment guide, `deployment_setup_guide.md`, is not in this repository. Ask the person who keeps it.

### 1. Prepare the Supabase project

1. Open the Auth settings of your project.
2. Turn **Allow new users to sign up** off.
3. Open the settings of the Email provider: https://supabase.com/dashboard/project/_/auth/providers?provider=Email
4. Turn **Require current password when changing password** on.
5. Set the minimum password length to a value from 8 to 16.
6. Do not require digits, capital letters or symbols.

**Caution:** Do not require character types. FinHive makes passwords from words and full stops. Supabase can then refuse each one with `password_refused`.

7. Open **JWT signing keys**: https://supabase.com/dashboard/project/_/settings/jwt
8. Make sure that the key in use is asymmetric. If the project uses the old JWT secret, click **Migrate JWT secret**, then **Rotate keys**. Read the Supabase guide before you do this on a project that other apps use.

FinHive accepts only tokens signed with `RS256` or `ES256`.

### 2. Make the first owner in Supabase

1. Open **Authentication**, then **Users**.
2. Click **Add user**, then **Create new user**.
3. Type your email address in **Email address**.
4. Type a long password in **User Password**.
5. Select **Auto confirm user?**.
6. Click **Create user**.
7. Copy the value in the `UID` column for that user.

### 3. Give the owner the role

Run this on your own computer, in `src/FinHive`, with the Python environment of the app. It writes to the database of the server. Do not run it as a Cloud Run job.

1. Set the database address without a trace in the shell history. Use the address of the Supabase **Session pooler** (port 5432) or the direct connection, and end it with `?sslmode=verify-full`. FinHive refuses the Transaction pooler (port 6543). The CA certificate is a file that you download from the database settings of the project.

   ```bash
   read -rs FINHIVE_DATABASE_URL && export FINHIVE_DATABASE_URL
   export FINHIVE_DATABASE_CA_FILE=/absolute/path/to/the-ca-certificate.pem
   ```

2. Upgrade the database. A new database needs this, and so does a database from before this release (migration `0022`). Take a backup of a database that has data, and check that the backup is good. Then run:

   ```bash
   python -m finhive_app.tools.upgrade_ledger --backup-confirmed
   ```
3. Add yourself:

   ```bash
   python -m finhive_app.tools.add_member --user-id <UID> --role owner --org-name "<name of your firm>"
   ```

4. Check the list:

   ```bash
   python -m finhive_app.tools.add_member --list
   ```

5. Remove the settings: `unset FINHIVE_DATABASE_URL FINHIVE_DATABASE_CA_FILE`

Set the two database settings again (step 1) before each later `add_member` command. Without them, the command works on a local file and not on the server.

The command has these options: `--user-id`, `--role` (`owner`, `bookkeeper` or `viewer`), `--email` (a label that is printed and not stored), `--org-name` (used only for the first member), `--list` and `--remove`. It never reads the secret key.

### 4. Get the keys

1. Open **Settings**, then **API Keys**.
2. Copy the publishable key (`sb_publishable_...`) or the legacy `anon` key. This is the value of `SUPABASE_ANON_KEY`.
3. If you want add and reset, make a new secret key (`sb_secret_...`) that only FinHive uses. The legacy `service_role` key also works.

**Warning:** The secret key gives full access to the project, and access to each account. Never put it in a file, an email, a chat, a web page or the source code. A person who gets it can take over each account and read the data.

### 5. Give the settings to Cloud Run

| Setting | Value | Where |
|---|---|---|
| `FINHIVE_AUTH_PROVIDER` | `supabase` | Environment variable |
| `SUPABASE_URL` | `https://<project>.supabase.co` | Environment variable |
| `SUPABASE_ANON_KEY` | The publishable or `anon` key | Secret Manager |
| `SUPABASE_SECRET_KEY` | The secret key (optional) | Secret Manager |

Do steps 1 and 2 for `SUPABASE_ANON_KEY`. If you want add and reset, do them again for `SUPABASE_SECRET_KEY`.

1. Put the key into Secret Manager. Change the name in the command for the anon key:

   ```bash
   read -rs K
   printf '%s' "$K" | gcloud secrets create SUPABASE_SECRET_KEY --data-file=- \
     --replication-policy=user-managed --locations=<region>
   unset K
   ```

2. Let the service account of FinHive read it:

   ```bash
   gcloud secrets add-iam-policy-binding SUPABASE_SECRET_KEY \
     --member="serviceAccount:<service account>" \
     --role="roles/secretmanager.secretAccessor"
   ```

3. Deploy the settings. Keep all other settings as they are. Without a secret key, leave `SUPABASE_SECRET_KEY` out of `--update-secrets`:

   ```bash
   gcloud run services update <service> --region=<region> \
     --update-env-vars=FINHIVE_AUTH_PROVIDER=supabase,SUPABASE_URL=https://<project>.supabase.co \
     --update-secrets=SUPABASE_ANON_KEY=SUPABASE_ANON_KEY:1,SUPABASE_SECRET_KEY=SUPABASE_SECRET_KEY:1
   ```

If `SUPABASE_ANON_KEY` is a plain environment variable on the service today, add `--remove-env-vars=SUPABASE_ANON_KEY` to the same command.

The commands give a version number (`:1`), not `latest`. Cloud Run reads a secret in an environment variable when an instance starts, and Google recommends a fixed version.

### 6. Review the rate limits of Supabase

All sign-ins reach Supabase from the one address of your server. So all your people share the limits for one address:

| What | Default limit |
|---|---|
| Sign-in and session refresh together | 150 in 5 minutes, in bursts of up to 30 |
| User updates (your own password change) | 30 in 5 minutes |

Failed tries count at Supabase. Above a limit, Supabase answers 429 and FinHive answers 503 `signin_unavailable`. For a small office the defaults are enough. To change them, see https://supabase.com/docs/guides/auth/rate-limits/change

FinHive also protects these shared limits. For one internet address, in 5 minutes:

- After 20 refused session refreshes, FinHive answers 429 and does not call Supabase.
- After 20 sign-outs, FinHive does not call Supabase. The browser signs out, and the session at Supabase ends when it expires.

## How to check that it worked

1. Open the web app and sign in as the owner.
2. Open **Account settings**. Change your own password, and sign in with the new one.
3. Click **Add a member** and add a test address as a viewer.
4. In a private window, sign in as that viewer. FinHive must ask for a new password.
5. Switch the viewer off. Their next click must be refused.
6. Delete the test account: run `add_member --remove --user-id <UID>`, then click **Delete user** in Supabase.
7. Read the log of the service. It must show no email address, password or key.

## What each person sees

| Event | What the person sees |
|---|---|
| First sign-in of a new member | "Choose a new password". Nothing else opens before they do it |
| Own password change | FinHive makes a new password. Nothing changes until they click that they saved it. Then they sign in again |
| Own password change, dialog closed early | The old password continues to work |
| Reset by the owner | They are signed out at once. They sign in with the temporary password and choose a new one |
| Switched off | Their next action is refused. Their account in Supabase stays |
| Switched on again | They can work again |

The owner is never added, reset or switched off on these screens.

### Without the secret key, or when the owner forgets the password

The dashboard can send a password recovery email, but FinHive has no page that receives its link. So make a new account for the person:

1. In Supabase, click **Delete user** for the old account.
2. Create the user again (set-up step 2), with a new password.
3. Give the new `UID` the same role with `add_member`.
4. Remove the old membership with `add_member --remove --user-id <old UID>`. For the owner, do step 3 first, because the last owner cannot be removed.

To add a new member without the secret key, do steps 2 and 3 only. The password that you type is then not temporary, so tell the member to change it.

## Change or remove the secret key

**To change it** (for example after a leak):

1. Make a new secret key in **Settings**, then **API Keys**.
2. Add it as a new version:

   ```bash
   read -rs K
   printf '%s' "$K" | gcloud secrets versions add SUPABASE_SECRET_KEY --data-file=-
   unset K
   ```

3. Deploy the new version number:

   ```bash
   gcloud run services update <service> --region=<region> \
     --update-secrets=SUPABASE_SECRET_KEY=SUPABASE_SECRET_KEY:2
   ```

4. Do a test with **Add a member**.
5. Delete the old secret key in Supabase. You cannot undo this.

If the key leaked and somebody can be using it, delete the old key first.

If the leaked key is the legacy `service_role` key, first deploy the publishable key as `SUPABASE_ANON_KEY` and a new `sb_secret_` key as `SUPABASE_SECRET_KEY`. Do a test. Then deactivate the legacy keys and revoke the legacy JWT secret. If you deactivate them first, nobody can sign in. Guide: https://supabase.com/docs/guides/security/rotate-leaked-api-keys

**To remove it:**

```bash
gcloud run services update <service> --region=<region> --remove-secrets=SUPABASE_SECRET_KEY
```

Then delete the key in Supabase. Add and reset now answer `team_key_missing`. All other actions continue to work.

## What goes wrong and what to do

The screen can use different words. The code is the same.

| Code | Sentence from the server | What to do |
|---|---|---|
| 400 `wrong_password` | Your current password is not right | Type your own current password again |
| 400 `invalid_address` | That is not a valid email address | Correct the email address of the new member. Nothing was made |
| 401 `invalid_credentials` | Email or password is wrong | Check both. Then ask the owner for a reset |
| 401 `token_expired` | Session expired | Sign in again. This is normal after a password change or a reset |
| 403 `password_change_required` | Choose a new password first | Choose a new password |
| 403 `no_membership` | No access to this organisation | The owner switches the person on, or gives a role with `add_member` |
| 404 `not_found` | No such member | Reload the page |
| 404 `account_missing` | Their sign-in account no longer exists | Somebody deleted the account in Supabase. Run `add_member --remove --user-id <UID>`, then click **Add a member** |
| 409 `email_exists` | That email already has an account | See "An account without a member" below |
| 409 `password_refused` | The sign-in service refused that password | Check the password rules (set-up step 1). Then see "A second factor" below |
| 409 `team_key_missing` | The server has no key to manage accounts | Set `SUPABASE_SECRET_KEY`, or use the dashboard and `add_member` |
| 429 `rate_limited` | Too many sign-in attempts. Try again later | Wait. FinHive locks an address after 5 wrong tries in 15 minutes |
| 429 `password_change_busy` | Another change of this password is under way | Wait a minute. Then try the new password first. The other change can succeed |
| 500 `password_changed_unfinished` | Your new password is set, but FinHive could not finish. Sign in again with it | Sign in with the new password. Then check the database, because FinHive could not write to it |
| 503 `signin_unavailable` | The sign-in service did not answer | Wait and try again. Check the status of Supabase, the rate limits and the keys. A proxy or a firewall that answers instead of Supabase shows as this code too |

### An account without a member

It is possible that Supabase made an account and the answer got lost. Each new try then says `email_exists`.

1. Open **Authentication**, then **Users**, in Supabase.
2. Make sure that the address is not a member on **My team**.
3. Click **Delete user** for that account.
4. Add the member again in FinHive.

### A second factor

Supabase does not let an account with a second factor (MFA) change its password with one factor. FinHive shows this as `password_refused`. FinHive does not ask for a second factor.

1. Open **Authentication**, then **Users**, in Supabase.
2. Open the user.
3. Click **Remove MFA factors**.
4. Change the password again.

## Security notes

- **What the secret key can do:** it gives full access to the project. It skips all row-level security. It can make, change and delete each account.
- **Why it is optional:** without it, FinHive cannot make or change the account of another person. A leak from the server then cannot do that either.
- **Where it can be:** in Secret Manager and in the environment of the server. Never in a file, a log, an answer, an error message or the web app.
- **Step-up:** add, reset and switch ask for the current password of the owner.
- **Signed out at once:** Supabase tokens can live for an hour. FinHive records the time of a change, by the clock of Supabase, and refuses each older token.
- **An outage is not a wrong password:** FinHive answers 503 and does not count a wrong try.
- **What the logs show:** `user u-` and 8 characters, for example `user u-1a2b3c4d` (made-up). Never an email address, a user id, a password or a key.

## The takeaway

Start without the secret key if you add people rarely. You then do those two actions with the Supabase dashboard and `add_member`. Add the key when you want the buttons, and use a key that only FinHive has.

## Sources (read 2026-12-24)

- API keys: https://supabase.com/docs/guides/getting-started/api-keys
- Rotate a leaked key: https://supabase.com/docs/guides/security/rotate-leaked-api-keys
- General Auth settings: https://supabase.com/docs/guides/auth/general-configuration
- Password security: https://supabase.com/docs/guides/auth/password-security
- Rate limits: https://supabase.com/docs/guides/auth/rate-limits
- JWT signing keys: https://supabase.com/docs/guides/auth/signing-keys
- Labels of the user screens, from the dashboard source code (master branch): https://github.com/supabase/supabase/tree/master/apps/studio/components/interfaces/Auth/Users
- Secrets in Cloud Run: https://docs.cloud.google.com/run/docs/configuring/services/secrets
- `gcloud run services update`: https://docs.cloud.google.com/sdk/gcloud/reference/run/services/update
- Create a secret: https://docs.cloud.google.com/secret-manager/docs/creating-and-accessing-secrets
