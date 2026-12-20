PRISM — Adaptive Network Investigation

PRISM is an adaptive network and distributed-system investigation framework.

Instead of running a fixed sequence of diagnostic tests, PRISM maintains competing hypotheses about a failure and selects the next diagnostic based on the expected diagnostic value of the test.

The system is designed to answer:

What should we test next, and when do we have enough evidence to stop?

Core Idea

Traditional troubleshooting often follows a fixed sequence:

DNS
 ↓
Ping
 ↓
HTTP
 ↓
Diagnosis

PRISM treats troubleshooting as a sequential investigation:

Target
  ↓
Initial hypotheses
  ↓
Select most informative test
  ↓
Run diagnostic
  ↓
Collect evidence
  ↓
Update hypotheses
  ↓
Select next test
  ↓
Stop when sufficient evidence exists
  ↓
Diagnosis

This allows PRISM to avoid unnecessary diagnostic tests when earlier evidence already strongly supports a diagnosis.

Features

Adaptive diagnostic test selection

Competing failure hypotheses

Evidence-based hypothesis updates

DNS diagnostics

Network connectivity diagnostics

HTTP diagnostics

Database diagnostic simulation

Controlled failure scenarios

Failure replay

System-state timeline visualization

Investigation trace

Diagnostic cost tracking

FastAPI backend

React/Vite frontend

Deterministic evaluation benchmark

Architecture

                    ┌─────────────────────┐
                    │      React UI       │
                    │     Frontend        │
                    └──────────┬──────────┘
                               │
                               ▼
                    ┌─────────────────────┐
                    │      FastAPI        │
                    │      Backend        │
                    └──────────┬──────────┘
                               │
                               ▼
                    ┌─────────────────────┐
                    │   Investigation     │
                    │      Engine         │
                    └──────────┬──────────┘
                               │
                 ┌─────────────┼─────────────┐
                 ▼             ▼             ▼
              Hypotheses    Decision      Evidence
                             Engine
                 │             │             │
                 └─────────────┼─────────────┘
                               │
                               ▼
                    ┌─────────────────────┐
                    │     Diagnostics     │
                    ├─────────────────────┤
                    │ DNS                 │
                    │ Ping                │
                    │ HTTP                │
                    │ Database Simulator   │
                    └─────────────────────┘

Project Structure

C2C/
│
├── backend/
│   ├── diagnostics/
│   │   ├── dns.py
│   │   ├── http.py
│   │   └── ping.py
│   │
│   ├── engine/
│   │   ├── baseline.py
│   │   ├── costs.py
│   │   ├── decision.py
│   │   ├── hypotheses.py
│   │   └── investigator.py
│   │
│   ├── models/
│   │   └── schema.py
│   │
│   └── main.py
│
├── simulator/
│   ├── failures.py
│   ├── scenarios.py
│   ├── diagnostics.py
│   └── system.py
│
├── tests/
│   └── evaluate.py
│
├── frontend/
│   ├── src/
│   ├── package.json
│   └── ...
│
├── requirements.txt
├── README.md
└── .gitignore

Failure Scenarios

PRISM currently supports controlled scenarios including:

Healthy system

DNS failure

Network failure

HTTP failure

High latency

Database lock contention

The database lock-contention scenario currently uses a controlled simulator to generate database and application metrics.

Example simulated progression:

Healthy
  ↓
Lock contention begins
  ↓
Waiting transactions increase
  ↓
Connection pool pressure increases
  ↓
Application latency increases
  ↓
System becomes critical

Adaptive Investigation

PRISM assigns confidence values to competing hypotheses.

Example hypotheses include:

DNS failure
Network connectivity
Network latency
HTTP/service failure
Database connection exhaustion
Database lock contention
Healthy

After each diagnostic result, the investigator updates the hypothesis scores.

The decision engine then evaluates the available tests using a lightweight information-value heuristic and diagnostic cost.

The current implementation is intentionally lightweight and should be considered a heuristic rather than a mathematically rigorous expected-information-gain model.

Diagnostic Costs

The current relative diagnostic costs are:

Test

Cost

DNS

1

Ping

2

HTTP

3

Database

4

PRISM uses these costs when selecting the next diagnostic.

Real vs Simulated Diagnostics

PRISM currently combines real diagnostics with controlled simulation.

Real diagnostics

The following diagnostics can operate against real Internet targets:

DNS resolution

Ping

HTTP requests

Simulated diagnostics

The distributed-system failure scenarios are currently controlled simulations.

This provides deterministic and reproducible experiments for evaluating the investigation strategy.

The distinction is intentional:

Real Internet Diagnostics
        +
Controlled Failure Simulation
        ↓
Adaptive Investigation Engine

Failure Replay

PRISM can replay the simulated system state over successive investigation steps.

For database lock contention, the replay demonstrates the progression of:

Lock wait
   ↓
Waiting transactions
   ↓
Connection pool pressure
   ↓
Application request latency

Example:

Step

Lock Wait

Waiting Transactions

Pool Usage

Latency

0

5 ms

0

32%

100 ms

1

400 ms

6

56%

500 ms

2

1000 ms

15

80%

1300 ms

3

1800 ms

24

96%

2200 ms

The frontend provides an interactive replay interface for stepping through these states.

Evaluation

PRISM includes a deterministic benchmark comparing an adaptive investigation strategy with a fixed diagnostic strategy.

Current benchmark:

Scenario

Adaptive

Fixed

Healthy

3

3

DNS failure

1

3

Network failure

2

3

HTTP failure

3

3

High latency

2

3

Total

11

15

This represents a:

26.7% reduction in diagnostic tests

for the controlled benchmark.

Both strategies achieve 100% diagnosis accuracy in this benchmark.

These results should be interpreted as results from the controlled evaluation scenarios, not as a general claim about all network troubleshooting environments.

Running the Backend

From the project root:

Optional: configure the PostgreSQL connection used by real database checks.
If unset, PRISM uses the local development default
`dbname=prism user=postgres host=localhost port=5432`.

PowerShell:

```
$env:PRISM_DB_DSN = "postgresql://username:password@hostname:5432/database_name"
```

Optional: persist anonymized, local feature observations for future ML work.
This is disabled by default. Stored observations contain aggregate diagnostic
features and engine predictions, but never raw targets, URLs, DSNs, or errors.

```powershell
$env:PRISM_TELEMETRY_ENABLED = "true"
$env:PRISM_TELEMETRY_DB_PATH = "C:\path\to\prism_telemetry.sqlite3"
```

If `PRISM_TELEMETRY_DB_PATH` is not set, PRISM writes to
`data/prism_telemetry.sqlite3` under the project root. A verified incident label
is intentionally not assigned during an investigation; it must be added later
by an independent review process.

### Controlled collection infrastructure

PRISM includes an internal `CollectionRunner` for future local, controlled
experiments. It directly invokes the existing DNS, ping, HTTP, and optional
database collectors; it does not invoke or alter the adaptive diagnosis engine.
Controlled observations are recorded with the
`controlled_experiment` source, allow at most ten rounds per session, require
a 30-second minimum gap between rounds, use four ping probes, and do not assign
verified labels automatically. No API endpoint starts collection and no
collection runs until a future experiment tool explicitly invokes the runner.

### Controlled Docker experiments

`docker-compose.experiments.yml` defines a disposable, internal Docker network
with no published host ports. It contains a local CoreDNS server, a deterministic
HTTP service, a disposable PostgreSQL database, and an explicit experiment
controller. PRISM startup never runs this environment.

From PowerShell, run one scenario explicitly:

```powershell
cd C:\C2C
.\scripts\run-controlled-experiment.ps1 -Scenario baseline
```

Supported scenarios are `baseline`, `dns_failure`, `network_failure`,
`http_failure`, `high_latency`, and `db_lock_contention`.

The script starts only the dedicated Docker services, invokes the controller
once, then always runs `docker compose down -v --remove-orphans`. The controller
independently validates the configured condition before it writes telemetry. A
failed validation exits without creating a verified label or telemetry row.
The database-lock scenario runs a disposable lock holder and waiter against the
Compose PostgreSQL container only.

To stop an interrupted run manually:

```powershell
docker compose -f C:\C2C\docker-compose.experiments.yml down -v --remove-orphans
```

### Multi-session controlled collection

Campaigns are explicit, sequential commands. They use only the disposable
Docker environment, never use host networking or published ports, and do not
run when PRISM starts. Each campaign session gets a new UUID; a session has at
most ten rounds and rounds remain at least 30 seconds apart. A failed validated
experiment never creates a verified observation.

Start a small campaign (example: two independently initialized healthy
sessions, each with two bounded rounds):

```powershell
cd C:\C2C
.\venv\Scripts\python.exe .\scripts\run-collection-campaign.py --scenario baseline --sessions 2 --rounds 2
```

Resume an interrupted campaign using the printed campaign ID:

```powershell
.\venv\Scripts\python.exe .\scripts\run-collection-campaign.py --resume <campaign-id>
```

Inspect progress, which reports observations separately from independent
sessions and includes the latest dataset manifest when available:

```powershell
.\venv\Scripts\python.exe .\scripts\run-collection-campaign.py --progress
```

Export verified controlled telemetry after a batch and inspect its SHA-256:

```powershell
.\venv\Scripts\python.exe .\scripts\export-ml-dataset.py --database .\data\prism_telemetry.sqlite3 --output .\data\ml_export
Get-Content .\data\ml_export\ml_dataset_manifest.json
```

The `high_latency` profile represents controlled server-side HTTP delay and is
canonically labelled `application_latency`; it is not a network-path latency
experiment. Campaign data is for research collection only; PRISM does not
train or deploy a model automatically.

### Unified all-scenario collection

The unified command runs the six scenarios sequentially, exports and verifies
the dataset after each successful scenario, and stops at the first failed
round. It delegates every round to the existing isolated runner, so validation,
manifest provenance, bounded probes, and Docker cleanup are unchanged.

Run a small pilot only when you are ready to create observations:

```powershell
cd C:\C2C
.\venv\Scripts\python.exe .\scripts\run-unified-collection.py --sessions 2 --rounds 2
```

This creates 12 independently initialized sessions and up to 24 observations.
It does not run automatically and does not train or deploy a model.

.env\Scripts\Activate.ps1

Then:

uvicorn backend.main:app --reload

The backend runs at:

http://127.0.0.1:8000

API documentation:

http://127.0.0.1:8000/docs

Running the Frontend

Open another terminal:

cd frontend
npm install
npm run dev

The frontend runs at:

http://localhost:5173

API Endpoints

Health

GET /health

Real Investigation

POST /investigate

Runs diagnostics against the supplied target.

Simulated Investigation

POST /investigate/simulated

Runs an adaptive investigation against a controlled failure scenario.

Example:

{
  "target": "api.example.com",
  "failure": "db_lock_contention"
}

Simulated Replay

POST /replay/simulated

Returns the simulated system timeline for replay.

Technology Stack

Backend

Python

FastAPI

Pydantic

Requests

dnspython

Frontend

React

Vite

JavaScript

CSS

Investigation

Hypothesis-based reasoning

Shannon entropy

Information-value heuristic

Diagnostic cost model

Hackathon Demonstration

The primary demonstration focuses on:

Failure
   ↓
Adaptive Investigation
   ↓
Evidence Collection
   ↓
Diagnosis
   ↓
Failure Replay

The main scenario is database lock contention and its cascading effects on application performance.

The project demonstrates how an adaptive investigation layer can decide which diagnostic to execute next instead of blindly executing every available test.
