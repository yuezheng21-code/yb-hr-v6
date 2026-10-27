# HR account email password recovery

The password reset flow only sends a link to an email already associated with a user. It does not reveal whether an email exists in the system. Links expire after 30 minutes and are invalidated after the account email or password changes. Reset tokens are placed in the URL fragment so they are not sent in HTTP requests.

## Railway variables

Set these on the HR service (`yb`) in the production environment:

- `ADMIN_RECOVERY_EMAIL`: the recovery mailbox to associate with the `admin` account. The startup seed process sets the admin account email to this address. Change this variable to change the admin recovery mailbox.
- `SMTP_HOST`: SMTP server hostname.
- `SMTP_PORT`: usually `587` for STARTTLS or `465` for SSL.
- `SMTP_USER` and `SMTP_PASSWORD`: SMTP authentication credentials.
- `SMTP_FROM`: sender address; may be omitted when it matches `SMTP_USER`.
- `SMTP_STARTTLS`: defaults to `true`; use `false` for SSL mode.
- `SMTP_USE_SSL`: set to `true` for port 465.
- `PASSWORD_RESET_URL`: optional public reset page URL. If omitted, the app uses its own origin and `/reset-password`.
- `PASSWORD_RESET_TTL_SECONDS`: optional token lifetime; defaults to `1800`.

Keep SMTP credentials in Railway variables. The application code does not contain mailbox passwords.
