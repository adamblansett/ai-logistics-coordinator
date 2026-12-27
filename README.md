# AI Logistics Coordinator

> Open-source, self-hosted AI logistics coordination platform for freight tracking, shipment route optimization, carrier communications, and inventory discrepancy alerts.

**Version:** `v1.1.0` · **Roadmap Stage:** Phase 1 & Phase 2 Operations · **Status:** Phase 2 Production Hardening, Prometheus Telemetry & Playwright E2E Verified

## Implemented Core Capabilities

- **Freight Tracking (`backend/app/tracking/`):** Ingests JSON carrier webhooks (with optional HMAC-SHA256 `X-Webhook-Signature` verification) and X12 **EDI 214** payloads (`B10`, `AT7`, `MS1`, `G62`, `L11`), normalizes carrier status codes, detects SLA ETA slips and operational exceptions (`ETA_SLIP`, `DETENTION`, `CUSTOMS_HOLD`, `WEATHER_DISRUPTION`, `PORT_CONGESTION`, `TEMPERATURE_EXCURSION`), and auto-indexes resolved exceptions into operational memory.
- **Route Optimization (`backend/app/routing/`):** Evaluates active carrier lanes across multi-constraint objectives (`BALANCED`, `LOWEST_COST`, `FASTEST_TRANSIT`, `HIGHEST_RELIABILITY`, `LOWEST_CARBON`), incorporates live corridor disruption penalties, reefer/weight/budget/transit limits, and historical operational memory context, and applies dispatcher-approved re-routes to shipments.
- **Carrier Communications (`backend/app/comms/`):** Generates structured carrier drafts grounded in live shipment BOL/PRO telemetry, open alerts, and historical operational memory, enforcing strict `409 Conflict` approval gating before dispatching via `simulated`, `smtp`, or HMAC-signed `webhook` delivery adapters with retries and receipts.
- **Inventory Alerts (`backend/app/inventory/`):** Reconciles expected ASN/BOL line counts against warehouse receiving and damage counts, computes financial exposure and shrinkage percentages, raises SKU-level alerts (`SHORTAGE`, `OVERAGE`, `DAMAGED`, `UNEXPECTED_SKU`), and rolls up resolution back to parent reconciliations.
- **Operational Memory & Async Workers (`backend/app/memory/`, `backend/app/workers/`):** Deterministic L2-normalized vector indexing & semantic search (`pgvector`-ready) for playbooks and past resolutions, plus Celery + Redis periodic SLA breach sweeps and resilient bulk EDI 214 ingestion (`/api/v1/workers/*`).
- **Auth, RBAC, Telemetry & Production Hardening (`backend/app/core/`):** HS256 JWT + `X-API-Key` authentication (`VIEWER`, `WAREHOUSE`, `DISPATCHER`, `WEBHOOK_INGESTOR`, `ADMIN`) with verified actor attribution in audit logs, sliding-window `RateLimitMiddleware`, rate-limit-exempt Prometheus `GET /metrics` exposition (HTTP counters, SHA-256 audit-chain health, Celery/inline worker metrics, and operational gauges), optional OpenTelemetry instrumentation, and container startup migrations (`backend/entrypoint.sh`).
- **Operations Control Tower UI (`frontend/`):** React 18 + TypeScript + Tailwind Control Tower with KPI summary dashboard, one-click demo scenario seeding, Sign-In modal, shipment & EDI 214 ingestion console, route optimizer, guarded carrier outbox with delivery receipts, inventory reconciler, Memory & Ops workbench, and audit chain verifier.

## Architecture & Engineering Standards

- **Backend (`backend/`):** Python 3.12+, FastAPI, Pydantic v2, SQLAlchemy 2 async ORM + Alembic migrations (`backend/alembic/`), typed settings with production fail-fast validation, pure ASGI security-header and Prometheus telemetry middleware, and SHA-256 hash-chained `audit_logs` (`/api/v1/audit/verify`).
- **Frontend (`frontend/`):** React 18, TypeScript, Vite, Tailwind CSS, Vitest + Testing Library unit tests, and Chromium Playwright E2E tests (`frontend/e2e/`) served behind unprivileged Nginx in production.
- **Privacy & AI Guardrails:** Local-first `LLMRouter` supporting offline deterministic `mock` execution, local `ollama` inference, and guarded cloud `gemini` fallback with deterministic outbound PII scrubbing (`EMAIL`, `PHONE`, `SSN`, `API_KEY`) when `LLM_REDACT_PII_FOR_CLOUD=true`.
- **Containers & CI (`.github/workflows/ci.yml`):** Multi-stage Dockerfiles, PostgreSQL (`pgvector`) + Redis Compose topology, Ruff + Mypy + Pytest checks, TypeScript + Vitest + Vite build, Chromium Playwright E2E suite, `npm audit`, and Trivy filesystem scanning.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the domain module architecture and API surface.

## Quickstart

### Backend (Local Dev & Tests)

```bash
cd backend
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
alembic upgrade head
uvicorn app.main:app --reload --port 8000
```

Load a realistic demo workspace (5 shipments, EDI 214 exceptions, 6 carrier lanes, disruptions, pending drafts, and inventory alerts):

```bash
curl -X POST http://127.0.0.1:8000/api/v1/demo/seed
```

Scrape Prometheus metrics (exempt from rate limiting):

```bash
curl http://127.0.0.1:8000/metrics
```

Verify lint, types, and tests:

```bash
ruff check app tests
mypy app
pytest -v
```

### Frontend (Local Dev & Tests)

```bash
cd frontend
npm ci
npm run dev
```

Verify typecheck, unit tests, production bundle, and Chromium Playwright E2E tests:

```bash
npx tsc --noEmit
npm run test
npm run build
npx playwright install --with-deps chromium
npm run test:e2e
```

### Docker Compose

```bash
docker compose up --build
```

- Frontend UI: `http://localhost:3000`
- Backend API & OpenAPI Docs: `http://localhost:8000/docs`
- Prometheus Metrics: `http://localhost:8000/metrics`

---

## License

Licensed under the [MIT License](LICENSE).

---

## Production Deployment & Custom Engineering

Need this platform deployed privately in your VPC, integrated with internal systems, or reviewed for production readiness?

- **Architecture Case Study:** [https://adamblansett.com/portfolio/ai-logistics-coordinator/](https://adamblansett.com/portfolio/ai-logistics-coordinator/)
- **Related Solution / Service:** [Private AI & Automation for Logistics & Supply Chain](https://adamblansett.com/solutions/ai-for-logistics/)
- **Next Steps:** [Book a free 30-minute call](https://adamblansett.com/book/) or start with a fixed-scope [48-Hour Codebase Audit ($2,500)](https://adamblansett.com/services/#codebase-audit). Size your private GPU stack with the [LLM GPU & VRAM Calculator](https://adamblansett.com/tools/llm-gpu-calculator/).
