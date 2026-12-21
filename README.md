# UAV-Based Wildfire Surveillance System

A distributed UAV-based wildfire surveillance prototype developed by **Group 1 CE** at Aalborg University (Fall Semester 2026). A simulated drone streams encrypted video and signed telemetry to an edge ground station running CPU-based MobileNetV2 wildfire detection with local buffering, which forwards confirmed events and evidence clips to an AWS cloud backend for email alerting and review in a web dashboard.

Detailed setup and usage instructions are available in the `README.md` files inside each component folder.

[End-to-End Prototype Demo Video](https://aaudk-my.sharepoint.com/:v:/g/personal/dc62ij_student_aau_dk/IQAFHw7TyH9aR6u-oPFtcEViAb30iK8e7f1NmiHqlotGVYA?nav=eyJyZWZlcnJhbEluZm8iOnsicmVmZXJyYWxBcHAiOiJTdHJlYW1XZWJBcHAiLCJyZWZlcnJhbFZpZXciOiJTaGFyZURpYWxvZy1MaW5rIiwicmVmZXJyYWxBcHBQbGF0Zm9ybSI6IldlYiIsInJlZmVycmFsTW9kZSI6InZpZXcifX0%3D&e=sa0yB6)

## Repository Structure

```text
.
├── cloud/                  # Serverless AWS backends (SAM) & cloud load tests
├── edge/                   # Simulated drone, ground station stack, & AI training
├── frontend/               # Next.js / React web dashboard
├── infrastructure/         # Terraform modules provisioning AWS resources
├── tests/                  # Cross-component integration, security & recovery tests
├── validation/             # End-to-end validation scenario runner
└── pytest.ini              # Shared pytest configuration
```

## System Overview

### End-to-End Workflow
This activity diagram illustrates the complete surveillance flow from video and telemetry capture on the drone to event storage, email alerting, and operator review in the dashboard.

![End-to-end wildfire detection workflow](diagrams/activity_diagram_full.drawio.png)

<details>
<summary><strong>Detailed Architecture Diagrams (Ground Station &amp; AWS Cloud)</strong></summary>

### Ground Station Architecture
This container diagram shows the Docker services running on the edge ground station—video ingest and recording (MediaMTX), MobileNetV2 inference, telemetry and event management (`ground-station-core`), the authentication gateway (Nginx), local SQLite/file storage, and cloud synchronization—along with the protocols linking the drone to the cloud backend.

![Ground station C4 container diagram](diagrams/c4_container_diagram_http.drawio.png)

### Cloud Architecture
This diagram outlines the AWS cloud deployment, including mutual-TLS authentication for ground stations (IoT Core and STS), API Gateways and Lambda functions in private VPC subnets, Amazon RDS (PostgreSQL), encrypted S3 evidence storage, SNS email notifications, Cognito user authentication, and CloudWatch logging.

![AWS cloud architecture diagram](diagrams/cloud.drawio.png)

</details>

## Getting Started

Set up and start the components in this order (see each folder's `README.md` for required `.env` files, certificates, and prerequisites):

1. **AWS infrastructure:** `cd infrastructure && terraform init && terraform apply`
2. **Cloud backends:** deploy `cloud/gs_backend/` and `cloud/dashboard_backend/` with AWS SAM (`sam build && sam deploy`)
3. **Web dashboard:** `cd frontend && npm install && npm run dev` (or deploy via AWS Amplify)
4. **Ground station:** `cd edge/ground-station && docker compose up -d`
5. **Simulated drone:** `cd edge/drone && docker compose up -d`

## Testing & Validation

```bash
# Unit tests
pytest edge/ground-station/ground-station-core/tests
pytest edge/ground-station/inference-service/tests

# Cross-component tests (integration, security, failure/recovery, system)
# Requires the relevant services/configuration to be running (see READMEs)
pytest tests/

# End-to-end validation scenario runner (replays manifest clips through SITL + GS, requires clips)
python3 validation/main.py

```

---

## Summary of Results

All system benchmarks were executed on a laptop with an **Intel Core i7-13620H**, **16 GB RAM**, and **integrated graphics** (Docker 29.10.2 with 16 CPUs and ~3.9 GB RAM allocated; `1280×720` validation clips).

| Area | Result |
| :--- | :--- |
| **Classifier (frame-level, 390 images)** | **95.6%** accuracy · **99.6%** recall (262/263) · **12.6%** false-positive rate (16/127) |
| **Validation scenarios (4 clips)** | **4 / 4** matched expected outcome (0 alerts without fire; 1 alert + email per fire/smoke clip) |
| **End-to-end alert latency (9 runs)** | **1–3 s** from detection confirmation to email receipt (**median 2 s**, stable connectivity) |
| **Frame processing time (in Docker, 5 FPS)** | **30.8 ms** avg (`30.0 ms` predict, `0.78 ms` decode) vs. `200 ms` budget |
| **Standalone inference benchmark** | **37.00 FPS** avg (`27.03 ms`/frame) |
| **Event creation delay** | **0.44 s** avg (`0.43–0.47 s`, Scenarios 2–3) · **0.87 s** avg (`0.87–0.88 s`, Scenario 4) |
| **Peak ground-station resources** | `inference-service`: **112.7%** CPU, **359.4 MiB** RAM · all other services: **≤ 14.0%** CPU, **≤ 53.7 MiB** RAM |
| **Cloud outage buffering & sync** | **100 / 100** events and clips delivered (60 created offline) · **0** lost · **0** duplicated |
| **Cloud concurrency (`db.t3.micro`)** | **0%** failures at 40 clients · **39–53%** failures at 80–160 clients (DB connection limit) |
| **Requirements & security tests** | **19 / 25** Must/Should passed · **5** partial · **1** unverified (Req. 1) · **28 / 28** security tests passed |

## Folder Overview

### `edge/`
Contains all edge-side components and model training scripts.

* **`drone/`** — Docker Compose setup simulating a UAV in two containers:
  * **`sitl/`** — ArduPilot Copter SITL flight controller, MAVProxy router, flight plan (`flight.plan`), battery/telemetry config (`mavic-battery.json`, `telemetry.parm`), SENTINEL handshake client (`sentinel_client.py`), and autonomous mission script (`fly_mission.py`).
  * **`camera/`** — Streams prerecorded footage over RTSPS via FFmpeg while the drone is armed (`camera_control.py`, `stream_video.sh`).
  * **`certs/`** — Runtime TLS and SENTINEL certificates (not committed).
* **`ground-station/`** — Docker Compose stack for local processing and buffering (`compose.yml`, `compose.test.yml`):
  * **`gateway/`** — Nginx reverse proxy exposing only SENTINEL handshake and revocation endpoints (`default.conf`).
  * **`ground-station-core/`** — FastAPI service (`app/`) handling flight sessions, signed MAVLink telemetry, event grouping, evidence clip extraction, and local SQLite state, plus unit tests (`tests/`).
  * **`inference-service/`** — CPU-based MobileNetV2 classifier reading the live RTSP stream at 5 FPS with a 3-of-5 confirmation window (`main.py`, `inference.py`, `debug.py`), plus unit tests (`tests/`).
  * **`mediamtx/`** — MediaMTX configuration (`mediamtx.yml`) and TLS certificates for RTSPS ingest, rolling recording, and clip playback.
  * **`cloud-sync/`** — Background uploader synchronizing buffered events and evidence clips to AWS with retry tracking.
  * **`cwAgent/`** — CloudWatch agent and temporary AWS credentials refresher for forwarding edge logs.
  * **`models/`** — Trained MobileNetV2 model weights (`mobilenet_v2_flame3.pth`).
  * **`shared_logger/`** — Common structured JSON logger (`logger.py`).
  * **`data/`** — Local runtime storage for SQLite database, recordings, evidence clips, and logs (not committed).
* **`fineTuning/`** — Training, utility, and evaluation scripts for the MobileNetV2 wildfire classifier (`fineTuning.py`, `modelUtils.py`, `modelTesting.py`).

### `cloud/`
Contains the serverless AWS backend applications.

* **`gs_backend/`** — Alert-ingestion Lambda API (`POST /ground-station/alert`) that validates incoming alerts, stores them in PostgreSQL, and publishes SNS email notifications; also includes Cognito pre-authentication handlers (`pre_auth_handlers/`), queries (`db_queries/`), shared utilities (`shared/`), and `template.yaml`.
* **`dashboard_backend/`** — Operator-facing Lambda API (`GET /incidents`, `GET /incidents/{id}`, verify, close) that reads PostgreSQL and generates temporary S3 pre-signed URLs for private evidence clips (`db_queries/`, `src/`, `template.yaml`).
* **`evaluation_tests/`** — Cloud evaluation utilities, including Locust concurrency load tests (`concurrency/`) and backend tests (`tests/`).

### `frontend/`
Next.js and React web dashboard (`app/`, `components/`, `lib/`, `public/`). Allows authenticated Cognito users to view active/closed incidents, watch evidence clips, inspect detection coordinates on a map, and close incidents.

### `infrastructure/`
Modular Terraform configuration (`main.tf`, `variables.tf`, `output.tf`, `provider.tf`, `terraform.tf`) provisioning the AWS environment:

* **`network/`** — VPC, public/private subnets across two Availability Zones, security groups, and VPC endpoints.
* **`database/`** — Amazon RDS for PostgreSQL (with PostGIS).
* **`s3/`** — Private, encrypted S3 bucket for wildfire evidence clips.
* **`sns/`** — SNS topic for email alert notifications.
* **`permissions/`** — Centralized IAM roles and policies.
* **`monitoring/`** — CloudWatch log groups and monitoring resources.
* **`bastion_ec2/`** — EC2 bastion host for administrative access.

### `tests/`
Automated cross-component test suite (`conftest.py`, `shared.py`, `test_assets/`) covering:

* **`test_integration.py`** — Multi-service integration tests.
* **`test_system.py`** — End-to-end system tests.
* **`test_security.py`** & **`test_gs_cloud_auth*`** — Authentication, authorization, and mTLS/IAM access tests.
* **`test_failure_recover*`** — Outage, buffering, and recovery tests.

### `validation/`
Semi-automated validation runner (`main.py`) and scenario configuration (`validation_manifest.json`) that replay test clips through the simulated drone and ground station to record generated events, frame processing times, event creation delays, and container resource usage.