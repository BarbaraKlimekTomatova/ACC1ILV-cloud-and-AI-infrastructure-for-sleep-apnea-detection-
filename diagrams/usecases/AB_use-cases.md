# Use case diagram

All use cases of the system and their actors. Source (PlantUML): [AB_use-cases.puml](AB_use-cases.puml) · Image: [AB_use-cases.png](AB_use-cases.png)

The description and the sequence diagram of each use case are in [`../sequences/`](../sequences/). The short table is in the [README](../../README.md#use-cases).

| Actor | Use cases |
| --- | --- |
| Home device (simulated) | UC1 |
| Doctor | UC3, UC4 |
| Carbon intensity source | UC5 (primary), UC2, UC7 (secondary) |
| Operator / Team | UC6, UC7 |

- **UC3 `<<extend>>` UC2:** the urgent alert happens only when SpO₂ goes below 80 % during a night.
- People (Doctor, Operator / Team) are drawn as stick figures; external systems (Home device, Carbon intensity source) as boxes with `<<system>>`.
- The carbon-scheduler, Kafka and Kubernetes are not actors, they are part of the system.

![AB_use-cases](AB_use-cases.png)
