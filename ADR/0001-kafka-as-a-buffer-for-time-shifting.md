# ADR 0001: Kafka as a buffer for time-shifting

## Status

Accepted

## Context
The night analysis is not urgent. It only has to be ready by 08:00, so we want it to wait for electricity with low CO₂. Nights must not be lost while they wait, even if a service or the broker restarts. Nights also arrive in bursts (many patients send data in the morning).

## Options
1. **Direct calls between services:** simple, but nothing can wait. If the detector is paused or down, the data is lost or the sender is blocked.
2. **A "pending" table in PostgreSQL:** services poll the table. Works for waiting, but polling wastes energy, and many readers on one table are hard to scale.
3. **Kafka:** messages are stored for 7 days, consumers can pause and continue later from the same place, and several consumer groups can read the same data independently.

## Decision
We use Kafka for the data between the services (`raw-signals`, `apnea-events`; `alerts` and `carbon-signal` come from ADR 0002 and 0003). The result of a night is not sent as a message: ahi-triage saves it in the table `results` and the doctor-dashboard reads it there, so no topic runs without a reader. The detector pauses reading while the carbon intensity is high, and the nights wait in Kafka. Kafka keeps every topic for 7 days.

**Brokers:** locally (kind, docker compose) we run **1 broker** with a persistent volume (Strimzi `persistent-claim`,
`k8s/base/kafka.yaml`). The nights survive a **restart** of the broker or of a pod, because the messages and the
consumer offsets are on the volume. They do not survive the loss of that volume. On GKE we run **3 brokers with
replication factor 3 and `min.insync.replicas = 2`** ([doc/gcp-architecture.md](../doc/gcp-architecture.md)),
so one broker can fail without data loss. The current GCP demo deployment runs kind on one VM and therefore
also has **1 broker** (ADR 0015).

## Consequences
- Time-shifting is possible without extra code: pausing = not reading.
- The burst is buffered, and `raw-signals` has 3 partitions, so up to 3 detector pods can share the work.
- **Sustainability trade-off:** 3 brokers use about three times the memory and energy of one broker. On GKE we accept this, because losing a night means the patient has to repeat the measurement at home. For the local cluster and the demo (no real patients) we run 1 broker and save that memory and energy; the price is that a lost volume loses the waiting nights.
- We have to run and monitor Kafka ourselves (Strimzi on Kubernetes).
