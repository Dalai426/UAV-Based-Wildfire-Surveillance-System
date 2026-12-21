# UAV-Based Wildfire Surveillance System

A distributed UAV-based wildfire surveillance prototype developed by **Group 1 CE** at Aalborg University (Fall Semester 2026). A simulated drone streams encrypted video and signed telemetry to an edge ground station running CPU-based MobileNetV2 wildfire detection with local buffering, which forwards confirmed events and evidence clips to an AWS cloud backend for email alerting and review in a web dashboard.

Detailed setup and usage instructions are available in the `README.md` files inside each component folder.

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