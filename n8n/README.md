# n8n workflow — template only

`workflows/alarm_notification.json` is an **importable template**, not a plug-and-play production workflow.

Before it can run you must:

1. Import the JSON into your n8n instance.
2. Create and attach **PostgreSQL credentials** pointing at the project database
   (`notification_outbox` table).
3. Create and attach **SMTP credentials** (e.g. Mailpit on localhost:1025).
4. Confirm the claim → send → mark-sent / retry path against your n8n version.
5. Optionally add an Error Workflow so failed sends always hit the retry update.

Until those steps are done, treat outbox rows as durable intent only; the Python
side writes them, but email delivery is not automatically verified.
