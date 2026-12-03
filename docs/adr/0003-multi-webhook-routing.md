# Prefix-routed multi-Webhook delivery

OpenSMS 1.2.0 delivered every Inbound SMS to one `webhook` object: one target, one secret, one retry policy. Operators with several receivers (a CRM, a spreadsheet, an alerting service) had to run their own fan-out proxy. 1.3.0 replaces the single object with a `webhooks` array whose entries can be selected by a prefix keyword in the SMS, can strip that keyword, and can restrict delivery to a Sender allowlist.

**Status**: accepted

## Decisions

- **Storage.** `settings.webhook` becomes `settings.webhooks`, an array of entries with `id`, optional `name`, `enabled`, `url`, `secret`, `keyword`, `strip_prefix`, and `allowed_senders`. The retry policy moves to top-level `webhook_delivery` (`timeout`, `max_attempts`, `backoff`, `capacity`). A legacy `config.json` single-`webhook` object is migrated on load to a one-element array with id `wh_legacy`; the next write persists the new shape and migration never bumps the Revision.
- **API.** `GET /api/settings` returns the array shape. `PUT /api/settings` is a full replacement: entries with an `id` update, entries without one are created, omitted entries are deleted. Server ids are opaque and immutable (`wh_` + 8 lowercase hex); unknown or duplicate ids are `422`. Secrets use per-entry sentinel semantics: omitted keeps by id, `""` clears, a non-empty string replaces. A legacy single-`webhook` PUT body is accepted for one release as a one-entry shim and cannot be combined with the new shape; it is deprecated with removal targeted at 1.4.0.
- **Routing.** Exactly one enabled Webhook receives each Inbound SMS. With one enabled Webhook, keyword matching and stripping are ignored, preserving 1.2.0 behaviour. With two or more, the unique case-insensitive Route keyword wins, then the single catch-all (empty keyword); otherwise the SMS is dropped and logged. A keyword matches only at the start after optional whitespace and must be followed by `:`, whitespace, or end-of-message, so `#sales` does not match `#salesforce`. Keywords are unique across all entries, including disabled ones, and at most one entry may be a catch-all.
- **Prefix stripping.** Per Webhook: `none`, `keyword` (keep the separator), or `keyword_and_separator` (remove both, then trim one following space). Stripping changes only the payload `text`; matching always uses the original message.
- **Sender allowlist.** Empty means every sender. Numeric senders compare by digits after removing formatting and a leading `+`; alphanumeric sender IDs compare case-insensitively. A blocked sender is dropped, never rerouted to the catch-all.
- **Delivery.** One persisted Outbox, partitioned into per-Webhook FIFO lanes processed by one round-robin worker, so a target in backoff does not block the others. Capacity remains a global drop-oldest limit. Each `(Inbound SMS, Webhook)` delivery gets its own `delivery_id`; the text may differ after stripping. Status is stored per Webhook id, and `GET /api/status` returns a `webhooks` array.
- **Payload.** The JSON keys are unchanged. Delivery adds `X-OpenSMS-Webhook-Id` so a receiver can identify the route without depending on stripped text.
- **Limits.** 20 Webhooks, 32-character keyword, 64-character name, 100 allowlist entries per Webhook, 256-character secret.
- **UI.** The Settings screen shows a dynamic list of collapsible Webhook cards with add, delete, per-card test, and last-delivery status. Keyword and strip fields appear when two or more Webhooks are configured. All edits stay local until Save; enabling a card no longer auto-saves. Delete warns that pending deliveries for that Webhook will be dropped.

## Consequences

- One enabled Webhook keeps the 1.2.0 contract and does not require a keyword.
- Multiple enabled Webhooks without a catch-all silently discard unmatched SMS; `/api/status` exposes `webhook_unrouted` to make that visible.
- The legacy PUT shim is destructive on a multi-Webhook install: a single `webhook` body replaces the whole array. It is documented and deprecated.
- Deleting a Webhook drops its pending deliveries; disabling one fails them with `webhook disabled`. Editing a URL or secret leaves already-enqueued records on their captured URL and payload, reading the secret live by id.
- The Outbox still has a single worker. A slow HTTP call occupies it up to the configured timeout, though a target in backoff no longer blocks other lanes.
- Per-entry unknown disk fields are preserved by id. Deleting and recreating the same semantic target produces a new id and loses them, as expected from full-replacement semantics.
- At-least-once delivery is unchanged: a crash after persisting a delivery can duplicate it, but never loses it silently.
