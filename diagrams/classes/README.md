# Class diagrams

One class diagram per service, in PlantUML, standard UML notation: `+` public, `-` private,
filled diamond = composition, empty diamond = aggregation, dashed arrow with a hollow triangle =
implements an interface, dashed arrow = uses. Our services are mostly functions, so each Python file
is drawn as a `<<module>>` class with its functions. What the services read and write (Kafka topics,
tables) is in the sequence diagrams.

| Service | Diagram | Owner |
|---|---|---|
| apnea-detector (with `services/common/features.py`) | [B_class-apnea-detector.puml](B_class-apnea-detector.puml) · [png](B_class-apnea-detector.png) | Barbara |
| ahi-triage | [B_class-ahi-triage.puml](B_class-ahi-triage.puml) · [png](B_class-ahi-triage.png) | Barbara |
| model-trainer (`train.py`, `gate.py`) | [B_class-model-trainer.puml](B_class-model-trainer.puml) · [png](B_class-model-trainer.png) | Barbara |
| doctor-dashboard (`dashboard.py`, UC4) | [B_class-doctor-dashboard.puml](B_class-doctor-dashboard.puml) · [png](B_class-doctor-dashboard.png) | Barbara |
| services/common (`features.py`, `fast_model.py`), shared by apnea-detector and model-trainer | [B_class-common.puml](B_class-common.puml) · [png](B_class-common.png) | Barbara |
| device-simulator (`main.py`) | [A_class-device-simulator.puml](A_class-device-simulator.puml) · [png](A_class-device-simulator.png) | Aliénor |
| alert-check + alert-service (the alert path, UC3) | [A_class-alert-path.puml](A_class-alert-path.puml) · [png](A_class-alert-path.png) | Aliénor |
| carbon-scheduler | [A_class-carbon-scheduler.puml](A_class-carbon-scheduler.puml) · [png](A_class-carbon-scheduler.png) | Aliénor |

![apnea-detector](B_class-apnea-detector.png)

![ahi-triage](B_class-ahi-triage.png)

![model-trainer](B_class-model-trainer.png)

![services/common](B_class-common.png)

![device-simulator](A_class-device-simulator.png)

![alert path](A_class-alert-path.png)

![carbon-scheduler](A_class-carbon-scheduler.png)

![doctor-dashboard](B_class-doctor-dashboard.png)
