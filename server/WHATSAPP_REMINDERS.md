# Daily WhatsApp reminder

Each business owner can turn on one WhatsApp message a day from SoloBiz. It asks them to record
that day's sales and expenses, and it has a button that opens the app. It is sent at the time the
owner picks (6 PM, 7 PM, 8 PM or 9 PM, Lagos time). It is **not sent** if the owner has already
recorded a sale, expense or money in dated today.

If WhatsApp is not set up, or a message fails, the same reminder goes out as a phone notification
(web push), but only to owners who have turned on notifications on a device. A day never gets both.

The feature is hidden on any server where it is not configured. The card appears on the owner's
Profile page only when all three of `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID` and
`WHATSAPP_TEMPLATE_NAME` are set. Staff never see it.

## What it costs

Meta charges per message. The price depends on the country and the message category, and it changes.
Check Meta's current WhatsApp rate card before you launch: <https://developers.facebook.com/docs/whatsapp/pricing>.
Each reminder is a **utility** template, one per owner per day at most, and only on days when nothing
has been recorded. Test messages are also charged, so the owner gets at most three a day.

## Setup, step by step

### 1. Create the Meta app and WhatsApp Business account

1. Go to <https://developers.facebook.com/apps> and click **Create app**. Choose **Business**.
2. Add the **WhatsApp** product to the app.
3. In **WhatsApp > API Setup**, create or select a **WhatsApp Business Account**. Meta will ask you to
   verify the business. Have your business registration documents ready.

### 2. Get a phone number

1. In **WhatsApp > API Setup**, click **Add phone number** and follow the steps. Use a number that is
   **not** already on the WhatsApp app. A number that is in use on WhatsApp must be removed from it first.
2. Note the **Phone number ID** shown under the number. This is `WHATSAPP_PHONE_NUMBER_ID`.

### 3. Submit the message template

Create a template in **WhatsApp Manager > Message templates > Create template**:

- **Category:** Utility
- **Name:** `solobiz_daily_reminder` (this is `WHATSAPP_TEMPLATE_NAME`; use exactly this, or change the env var to match)
- **Language:** English (US) (`en_US`, this is `WHATSAPP_TEMPLATE_LANG`)
- **Body:**

  ```
  Hi {{1}}, quick reminder from SoloBiz: have you recorded today's sales and expenses for {{2}}? It takes a minute and keeps your profit accurate.
  ```

- **Sample values** (Meta asks for these): `1` → `Ada`, `2` → `Ada Atelier`
- **Button:** type **URL**, button text `Open SoloBiz`, website URL `https://solobiz.dev/dashboard` (no variable in the URL)

Submit it. Meta reviews templates, usually within a day. Wait for the status to show **Approved**
before you turn the feature on. A rejected template is usually a category problem: a reminder is a
utility message, not marketing, so do not describe it as an offer.

### 3b. Submit the verification template

Before a number gets reminders, its owner enters a 6-digit code that SoloBiz sends by WhatsApp. That
message is an **authentication** template, separate from the reminder above:

1. In **WhatsApp Manager > Message templates > Create template**, choose:
   - **Category:** Authentication
   - **Name:** `solobiz_verify_code` (this is `WHATSAPP_OTP_TEMPLATE_NAME`; use exactly this, or change the env var to match)
   - **Language:** English (US) (`en_US`, the same as `WHATSAPP_TEMPLATE_LANG`)
2. Meta fills in the body for authentication templates, with one variable for the code. Keep the
   standard text: `{{1}} is your verification code.`
3. Add a **Copy code** button. SoloBiz sends the code in the body and on the button.
4. Set the expiry and the security recommendation as Meta offers them (the code is valid for 15 minutes).
5. Submit it, and wait for **Approved** before the feature is used.

Authentication messages have their own price on Meta's rate card. Each owner gets a code only when
they add or change their number, or turn the reminder on for a number that is not verified yet.

### 4. Create a permanent access token

A temporary token expires in a day. Use a system user:

1. Go to <https://business.facebook.com> > **Settings > Users > System users** and add a system user (role Admin).
2. Assign the WhatsApp app and the WhatsApp account to that system user, with full control.
3. Click **Generate new token**, choose the app, and tick the permission `whatsapp_business_messaging`
   (and `whatsapp_business_management`). Copy the token once. This is `WHATSAPP_TOKEN`.

Keep the token secret. It is never shown or logged by SoloBiz.

### 5. Set the webhook

The webhook tells SoloBiz when someone replies STOP and when a message is delivered or read.

1. Choose any long random text for the verify token, for example from a password manager. This is
   `WHATSAPP_VERIFY_TOKEN`.
2. In the app's **WhatsApp > Configuration > Webhook**, set:
   - **Callback URL:** `https://solobiz.dev/webhooks/whatsapp`
   - **Verify token:** the value from step 1
3. Click **Verify and save**. Meta calls the URL; SoloBiz must answer with the challenge.
4. Subscribe to the **messages** field.
5. Copy the app secret from **App settings > Basic**. This is `WHATSAPP_APP_SECRET`. SoloBiz uses it to
   check that each webhook really came from Meta.

### 6. Set the environment variables on Render

In Render, open the service, go to **Environment**, add these, and redeploy:

| Variable | Value |
| --- | --- |
| `WHATSAPP_TOKEN` | the permanent token from step 4 |
| `WHATSAPP_PHONE_NUMBER_ID` | the phone number ID from step 2 |
| `WHATSAPP_TEMPLATE_NAME` | `solobiz_daily_reminder` (or the name you used) |
| `WHATSAPP_TEMPLATE_LANG` | `en_US` (optional; this is the default) |
| `WHATSAPP_OTP_TEMPLATE_NAME` | `solobiz_verify_code` (optional; this is the default) |
| `WHATSAPP_VERIFY_TOKEN` | the verify token from step 5 |
| `WHATSAPP_APP_SECRET` | the app secret from step 5 |
| `REMINDER_CRON_SECRET` | a long random text you create, for example 40 characters. The scheduled job sends it. |

Generate the secret in a password manager or with `python -c "import secrets; print(secrets.token_urlsafe(40))"`.
Never paste these values into chat or commit them to the repository.

Until `REMINDER_CRON_SECRET` is set, the scheduled job's URL answers 404. Until the first three are set,
the card does not appear.

### 7. Create the scheduled job on cron-job.org

Render's free plan has no background workers, so an outside scheduler calls SoloBiz every 15 minutes.
The call also keeps the service awake.

1. Sign up at <https://cron-job.org> and click **Create cronjob**.
2. **URL:** `https://solobiz.dev/internal/reminders/run`
3. **Schedule:** every 15 minutes (`*/15 * * * *`), time zone Africa/Lagos.
4. **Request method:** `POST`
5. **Headers** (under Advanced): add the header `X-Cron-Secret` with the same value as `REMINDER_CRON_SECRET`.
6. Save and enable the job. Run it once with **Execute now**. You should see a 200 response with counts
   such as `{"status": "success", "due": 0, ...}`.

Runs are safe to repeat and to overlap: each owner's reminder is claimed in the database before anything
is sent, so a second run cannot send it twice. Each run sends at most 200 messages.

## Opt-out and privacy

- An owner turns the reminder off on the Profile page, or replies **STOP** to any message. Either way
  the reminder stops at once, and SoloBiz records when it was turned off.
- The message names the owner's first name and business name only. It never contains money amounts or
  balances, because they show on lock screens.
- SoloBiz logs only the last four digits of a number and never logs tokens or message text.

## Checking it works

1. Sign in as an owner, go to **Profile**, and enter your WhatsApp number. Turn the reminder on.
2. A 6-digit code arrives on WhatsApp within a minute. Enter it in the code box and tap **Verify number**.
   The reminder is on once the code is accepted. Reminders are sent only to verified numbers.
3. Tap **Send me a test message**. It should arrive within a minute.
4. Wait for the chosen time with no sales or expenses recorded that day. The reminder arrives once.

Changing the number sends a new code and turns the reminder off until the new number is verified. A
number that was on before this step was added is unverified: enter the code once to turn it back on.
A code allows five wrong guesses. A number allows ten wrong guesses a day, and then it waits until tomorrow.
   Reminders are sent only between the chosen time and 10 PM Lagos time. A reminder that is due after
   10 PM is not sent that day.

## Environment reference

| Variable | Required | Purpose |
| --- | --- | --- |
| `WHATSAPP_TOKEN` | yes | Sends messages through Meta |
| `WHATSAPP_PHONE_NUMBER_ID` | yes | The sending number |
| `WHATSAPP_TEMPLATE_NAME` | yes | The approved template |
| `WHATSAPP_TEMPLATE_LANG` | no (default `en_US`) | The template's language, for both templates |
| `WHATSAPP_OTP_TEMPLATE_NAME` | no (default `solobiz_verify_code`) | The authentication template that sends the verification code |
| `WHATSAPP_VERIFY_TOKEN` | for the webhook | Meta's webhook check |
| `WHATSAPP_APP_SECRET` | for the webhook | Checks each webhook signature |
| `REMINDER_CRON_SECRET` | for the scheduled job | Protects `/internal/reminders/run` |

## Troubleshooting

- **The card does not appear:** one of the first three variables is missing, or the service has not been redeployed.
- **"Could not reach WhatsApp" or a 401 from Meta:** the token has expired or lacks permission. Generate a new system-user token.
- **Meta says the template is not approved:** the name in `WHATSAPP_TEMPLATE_NAME` does not match the approved template, or it is still pending.
- **Reminders arrive but STOP does nothing:** check that the webhook is verified and subscribed to **messages**, and that `WHATSAPP_APP_SECRET` is the app secret.
- **The scheduled job returns 403:** the `X-Cron-Secret` header does not match `REMINDER_CRON_SECRET`.
- **"We could not send the code to WhatsApp":** the authentication template is not approved yet, or its name in
  `WHATSAPP_OTP_TEMPLATE_NAME` does not match it. The message shows Meta's reason.
