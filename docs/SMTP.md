# Turn on password reset emails (SMTP)

The dashboard **Forgot password?** link sends a one-time reset link by email.
The link works once and expires in 30 minutes. Email is optional. Without SMTP
settings the dashboard shows the safe fallback: sign in and change the password
in **Account**, or ask the admin to run `breezy set-password`.

## Steps with Gmail

1. Open your Google Account at `https://myaccount.google.com/security`.
2. Turn on **2-Step Verification** if it is off. Gmail app passwords need it.
3. Open `https://myaccount.google.com/apppasswords`.
4. Type a name such as `Breezy Trading Bot` and press **Create**.
5. Copy the 16-character app password. Do not use your normal Gmail password.
6. Add these lines to `.env.local` for a local run, or to the Vercel project
   environment variables for the hosted run:

```
BREEZY_SMTP_HOST=smtp.gmail.com
BREEZY_SMTP_PORT=587
BREEZY_SMTP_USER=you@example.com
BREEZY_SMTP_PASSWORD=your-16-character-app-password
BREEZY_SMTP_FROM=you@example.com
BREEZY_PUBLIC_URL=https://your-public-dashboard-url
```

7. Restart the local server, or press **Redeploy** in Vercel.
8. Open the dashboard, press **Forgot password?**, enter your account email and
   press **Send reset link**. Check your inbox for the link.
9. Open the link and set a new password.

## Settings

| Name | Meaning |
| --- | --- |
| `BREEZY_SMTP_HOST` | SMTP server name, for example `smtp.gmail.com` |
| `BREEZY_SMTP_PORT` | `587` for STARTTLS, `465` for SSL |
| `BREEZY_SMTP_USER` | SMTP account name, usually the full email address |
| `BREEZY_SMTP_PASSWORD` | SMTP password or app password |
| `BREEZY_SMTP_FROM` | Sender address. Defaults to `BREEZY_SMTP_USER` |
| `BREEZY_PUBLIC_URL` | Public address of the dashboard. The reset link is built from it |

## Notes

- `BREEZY_PUBLIC_URL` must be the public address, for example
  `https://trd-bot-alpha.vercel.app`.
- Never commit `.env.local`. Keep the app password out of git, chat and logs.
- If the email does not arrive, check the spam folder, check that
  `BREEZY_SMTP_USER` and `BREEZY_SMTP_FROM` use the same address, and check that
  the app password has 16 characters with no spaces.
- Other SMTP providers work too. Set `BREEZY_SMTP_HOST` and `BREEZY_SMTP_PORT`
  to your provider's values.
- To check the setting from the terminal, call `POST /api/v1/auth/forgot` with
  `{"identifier":"you@example.com"}`. `"delivery":"email"` means email is on.
  `"delivery":"not_configured"` means an SMTP value is missing.
