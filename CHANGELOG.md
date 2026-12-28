# Changelog

## 0.3.10

* Require TLS 1.2 or newer for broker connections while preserving stricter system defaults.

## 0.3.8

* Publish validated configuration snapshots and state updates over MQTT.
* Restore subscriptions after reconnecting and skip one-shot events during replay.
* Keep account names, topics and callback exception text out of session diagnostics.
