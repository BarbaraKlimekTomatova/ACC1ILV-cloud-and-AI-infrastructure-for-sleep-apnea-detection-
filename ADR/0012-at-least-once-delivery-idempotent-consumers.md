# ADR 0012: At-least-once delivery and idempotent consumers

- **Status:** Accepted
- **Date:** 28.11.2026
- **Use cases:** UC1, UC2, UC3 (NFR: no data loss)

## Context
A night must not be lost when a service or a Kafka broker stops, and an alert must never be lost.
Pods are also restarted on purpose: the HPA scales the detector, and the carbon-scheduler moves it to
another region (ADR 0004). After a restart a consumer continues from the last committed offset.

## Options
1. **At most once** (commit the offset before the work): never a duplicate, but a crash between commit
   and work loses the message. Not acceptable for alerts.
2. **Exactly once** (Kafka transactions + transactional writes to PostgreSQL): no duplicates, no loss,
   but complex, slower and not possible across Kafka and PostgreSQL without an outbox.
3. **At least once + idempotent consumers:** store the offset only **after** the work is done; every
   consumer can handle the same message twice without a wrong result.

## Decision
We use option 3.

- Producers: `enable.idempotence = true` (no duplicates from retries inside Kafka).
- Consumers: `enable.auto.offset.store = false`, `store_offsets()` only after the database row is written
  or the next message is delivered.
- Every consumer is idempotent:

| Consumer | A message comes twice → |
|---|---|
| apnea-detector | `raw_nights` row with `ON CONFLICT DO NOTHING`, a minute below the next expected minute is skipped |
| alert-check | sends the alert again; the alert-service skips it |
| alert-service | `WHERE NOT EXISTS` on night + minute (and 1 alert per night in 10 min, grouped alerts) |
| ahi-triage | a finished night is remembered, late duplicates are ignored; the safe offset is the oldest open night |
| doctor-dashboard | reads only; a decision is a new row by design (audit log) |

## Consequences
- No message is lost when a pod stops between "work done" and "offset stored"; it is just done again.
- Duplicates are cheap: one SQL check or one comparison, no extra technology.
- With one Kafka broker (kind, docker compose) a broker failure still stops the flow. For "one broker down
  without data loss" the topics need 3 brokers, replication factor 3 and `min.insync.replicas = 2` (GKE, doc/gcp-architecture.md).
- Every new consumer must follow these rules; the tests check the duplicate cases.
