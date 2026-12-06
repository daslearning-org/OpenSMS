# OpenSMS

OpenSMS turns a phone or a USB modem into a local SMS gateway: it sends SMS on request and notifies one or more configured endpoints when SMS arrives.

## Language

**Inbound SMS**:
An SMS received by the device's SIM, as opposed to one sent through the OpenSMS API.
_Avoid_: incoming message, received text, downlink

**Webhook**:
A configured destination and its routing rule. A Webhook has an id, a Webhook target, an optional signing secret, a Route keyword, a prefix stripping mode, and a Sender allowlist.
_Avoid_: callback, endpoint, route

**Webhook delivery**:
One HTTP notification that OpenSMS attempts for a Webhook, with its own delivery id and status.
_Avoid_: callback, post, push, send

**Webhook target**:
The URL that Webhooks are delivered to.
_Avoid_: endpoint, destination, webhook URL

**Delivery attempt**:
One HTTP request made while trying to deliver a Webhook.
_Avoid_: retry, send, try

**Route keyword**:
The case-insensitive prefix that selects a Webhook when two or more are enabled, such as `#sales`. It must be followed by `:` or whitespace.
_Avoid_: tag, prefix, filter

**Catch-all Webhook**:
The single Webhook with an empty Route keyword. It receives Inbound SMS that match no other Route keyword when two or more Webhooks are enabled.
_Avoid_: default webhook, fallback

**Sender allowlist**:
The per-Webhook list of phone numbers or alphanumeric sender IDs whose SMS may be forwarded. An empty list allows every sender.
_Avoid_: whitelist, filter, allowed numbers

**Delivery policy**:
The shared `timeout`, `max_attempts`, `backoff`, and Outbox `capacity` that apply to every Webhook.
_Avoid_: retry settings, webhook config

**Outbox lane**:
The per-Webhook FIFO of pending Webhook deliveries. One lane in backoff does not block another lane.
_Avoid_: queue, partition

**Outbox**:
The persisted queue of Webhook deliveries that are waiting to be delivered.
_Avoid_: queue, buffer, backlog

**Settings**:
The operator-chosen configuration that OpenSMS keeps across restarts: the API port, whether the server starts at launch, the Webhooks, and the Delivery policy.
_Avoid_: config, preferences, options

**Revision**:
The identifier of one persisted version of Settings. A write that expects an older Revision than the stored one is refused.
_Avoid_: version, generation, counter

**Scope**:
A permission attached to an API key that allows a class of operations, such as sending SMS or changing Settings.
_Avoid_: role, permission level, grant

**API key**:
The secret credential an external client presents to call the OpenSMS API.
_Avoid_: token, password, secret

**Restart**:
Replacing the running API server with a new one that uses the current Settings, notably the port.
_Avoid_: reload, reboot, bounce
