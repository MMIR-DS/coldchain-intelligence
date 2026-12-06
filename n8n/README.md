# n8n workflow — importable notification and escalation template

`workflows/alarm_notification.json` is an importable template, not a preconfigured or production-activated workflow.

## Setup

1. Import or update the workflow in n8n and keep it inactive.
2. Create and attach PostgreSQL credentials for the project database.
3. Create and attach SMTP credentials. Mailpit is the local demo SMTP service; replace the demo recipient with an operator-controlled escalation address.
4. Confirm the claim → send → mark-sent / retry path against the n8n version you run.
5. Confirm the `notification_escalations` table exists. PostgreSQL schema initialization creates it; SQLite migration `014_stage_3_notification_escalation` creates the local equivalent.
6. Reconcile existing `claimed` rows before activation. Do not reset them to `pending` until you have checked whether a message was already sent.
7. Test a non-empty notification outbox, an empty outbox, a transient SMTP failure, terminal notification failure, and escalation-email failure before activation.

## Delivery and retry semantics

- Notification delivery is **at-least-once**, not exactly-once. SMTP can accept a message while n8n loses the state update; a lease expiry can therefore cause a duplicate.
- Notification retries use exponential backoff with jitter, capped at one hour, and stop after the row's `max_retries` budget.
- Exhausting the notification retry budget changes the outbox row to `failed` and creates one durable `notification_escalations` record per `notification_id`.
- A separate scheduled branch claims escalation records with `FOR UPDATE SKIP LOCKED`, sends the supervisor alert, and marks it sent.
- Escalation email has its own bounded retry budget. If that budget is exhausted, the escalation row remains `failed` for manual intervention; it is not silently discarded.
- Claimed notification and escalation rows use a 15-minute lease. A later workflow poll can reclaim an expired claim.

## Operational checks

Monitor:

- `notification_outbox` rows with `status='failed'`
- `notification_escalations` rows with `status IN ('pending','claimed','failed')`
- aged `claimed` rows, SMTP connectivity, and n8n execution failures

The template uses demo sender/recipient values and Mailpit host/port. Configure actual addresses, credentials, SMTP TLS requirements, and n8n ownership/security settings before using it outside the local demo. CI checks the JSON structure and database schema but does **not** prove live n8n execution or real email delivery.

Do not describe notification delivery as exactly-once or the n8n workflow as production-validated.
