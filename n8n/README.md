# n8n workflow — template only

`workflows/alarm_notification.json` is an **importable template**, not a plug-and-play production workflow.

Before it can run you must:

1. Update the existing workflow with `workflows/alarm_notification.json` while
   keeping it inactive. This file is only a template; it does not change the
   workflow already saved in n8n.
2. Create and attach **PostgreSQL credentials** pointing at the project database
   (`notification_outbox` table).
3. Create and attach **SMTP credentials** (e.g. Mailpit on localhost:1025).
4. Confirm the claim → send → mark-sent / retry path against your n8n version.
5. Reconcile any existing `claimed` rows before activating the workflow. Do not
   reset them to `pending` until you have checked whether a message was already sent.
6. Activate the workflow only after testing both a non-empty claim and an empty
   outbox. The template does not activate itself or attach credentials.

The claim query claims `pending` rows and reclaims `claimed` rows after a 15-minute
lease expires. Reclaim creates at-least-once delivery: if SMTP accepted a message
but n8n lost its state before marking it sent, reconciliation or duplicate delivery
may occur. Monitor claims and sent rows; do not treat delivery as exactly once.

Until those steps are done, treat outbox rows as durable intent only; the Python
side writes them, but email delivery is not automatically verified.

Delivery is at-least-once: if SMTP accepts a message but n8n fails before updating
the row to `sent`, an expired claim can be retried and may send a duplicate.
