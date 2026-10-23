# Segen WMS (standalone service)

This directory is the reusable partner-warehouse WMS template. It is deployed as a separate service and database for each partner warehouse; it is not mounted inside the ERP/CRM. Each deployment has a warehouse administrator, client portal accounts, worker accounts, inventory, operation history and a warehouse-specific ERP API credential. Clients within that warehouse are isolated by client code. `WMS_INSTANCE_SLUG` pins a deployment to its assigned warehouse; application tenant checks remain as defense in depth.

## Architecture and data flow

```text
Warehouse worker / client / warehouse admin
                 │
                 ▼
    Standalone WMS API + mobile-first web UI
       ├── ERP-issued warehouse task inbox
       ├── warehouse/client-scoped inventory + event ledger
       └── retryable outbox ──X-API-Key──► ERP /api/v1/ops/ingest
```

The WMS is the system of record for partner warehouse inventory and warehouse execution events. ERP/CRM can issue a warehouse task to the WMS task inbox; the warehouse owns its acceptance and execution state. A worker scan changes the WMS ledger once and creates an outbox entry in the same database transaction. The outbox retries transient failures and sends a stable `external_ref` to the existing ERP ingestion API, which is idempotent. The worker does not enter the same operation a second time in the ERP.

An ERP employee number must be assigned to each worker account. Configure the WMS tenant with the ERP warehouse code and the warehouse-specific ERP API key. In the ERP, configure that key as an ingest source for the same warehouse and map worker identifiers / operation codes as needed. `receipt`, `putaway`, `count`, `pick`, `pack`, `ship`, `return`, `transfer`, `dock_in`, `dock_out`, `vehicle_checkin`, `vehicle_dispatch`, and `exception` are sent in the `op` field; create or map those operation types in the ERP for consistent reporting. Duration is reported as zero because individual scan duration is not inferred.

Third-party WMS vendors can either post normalized events to the ERP's existing authenticated ingest API or use a vendor adapter that maps their scan events to that API. This standalone service does not couple their inventory databases to the ERP. Each vendor/warehouse receives a distinct API key and warehouse scope in the ERP.

## Included in this first standalone slice

- Per-warehouse instance pinning plus tenant-scoped warehouse admin, worker terminal, and client portal roles.
- Idempotent ERP task intake for inbound, outbound, return, transfer and service jobs; task queue and release/accept/start/exception/complete transitions.
- SKU, barcode, FNSKU, client code, location and stock balance.
- Mobile-first scan UI for receiving, putaway, counts, picking, packing, shipment, returns, transfers, exceptions, vehicle check-in/dispatch and dock occupation/release.
- Receipt and return increase inventory; shipment decreases inventory; negative stock is blocked. Count variances enter a separate flow pool and do not change client book stock until a warehouse administrator reviews and explicitly submits them. The submitted adjustment is recorded in the immutable history and ERP outbox.
- ZPL label generation for SKU / barcode / FNSKU and location.
- Encrypted per-tenant ERP API keys, an asynchronous retryable outbox, and a sync status view for warehouse administrators.
- No public sign-up; tenant creation is an offline operator command. Client accounts see only their assigned client code; workers only see their own operation history.

This is a reusable framework, not a finished commercial WMS. Reservations, carton/LPN/pallet inventory, full ASN/order-line orchestration, guided wave planning, marketplace packing rules, carrier label purchasing, return disposition, configurable dock appointments and dedicated adapters for each external WMS vendor remain follow-on modules. Dock and vehicle status here is derived from the latest scan event, not a dispatch scheduling/appointment engine. See [PARTNER_WMS_TEMPLATE.md](PARTNER_WMS_TEMPLATE.md) for the standard workflow and extension boundary.

## Local run

Python 3.12 is recommended.

```bash
cd wms
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export WMS_JWT_SECRET="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
export WMS_ENCRYPTION_KEY="$(python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')"
export WMS_BOOTSTRAP_TENANT=demo-warehouse
export WMS_BOOTSTRAP_TENANT_NAME="Demo Warehouse"
export WMS_BOOTSTRAP_ADMIN=admin
export WMS_BOOTSTRAP_PASSWORD='change-this-demo-password'
# For a dedicated partner deployment, pin it to its warehouse slug:
export WMS_INSTANCE_SLUG=demo-warehouse
uvicorn main:app --reload --port 8000
```

Open `http://localhost:8000`. For a dedicated warehouse instance, the login page reads the pinned slug from `WMS_INSTANCE_SLUG`; bootstrap must use that same slug. Bootstrap runs only when all three `WMS_BOOTSTRAP_*` values are set, and should be removed after the first administrator is created. Provision the dedicated warehouse tenant with `python manage.py --slug ... --name ... --admin ... --admin-name ...`; the password is requested interactively.

For local-only use, SQLite is the default. Production must set a managed PostgreSQL `DATABASE_URL` and keep durable backups. Do not deploy with SQLite on an ephemeral container filesystem.

## Deploy as a separate Render service

For every partner warehouse, create a **new Web Service and a separate managed PostgreSQL database** connected to this repository, set **Root Directory** to `wms`, and deploy its Dockerfile. Set a unique `WMS_INSTANCE_SLUG`, `DATABASE_URL`, `WMS_JWT_SECRET`, and `WMS_ENCRYPTION_KEY` for that warehouse; set `ERP_INGEST_URL` to the ERP receiver. Provision the first tenant/admin through a one-off shell/console command after deploy. A sample variable file is in `.env.example`; do not use its placeholder values in production.

This repository change does not create a Render service or database. Those are separate billable resources and should be provisioned after service size, region, and database plan are chosen.

## Security notes

- JWT sessions expire after ten hours and are held in browser session storage.
- Passwords are PBKDF2-hashed. ERP API keys are encrypted at rest with Fernet; losing `WMS_ENCRYPTION_KEY` makes stored keys unreadable.
- Keep the WMS and ERP behind HTTPS. Use a long random JWT secret and a backed-up encryption key; do not commit secrets or `.env` files.
- Tenant is selected by slug at login and is bound into the signed token. Every warehouse query filters by token tenant; client reads also filter by client code.
- Database schema uses `create_all` for this initial slice. Before long-lived production operation, add versioned Alembic migrations and an explicit backup/restore runbook.

## API surface

- `POST /api/v1/auth/login` — tenant slug + user credentials.
- `POST /api/v1/integrations/erp/tasks` — ERP-issued task, authenticated with `X-API-Key` and `X-WMS-Tenant`.
- `GET /api/v1/tasks`, `POST /api/v1/tasks/{id}/transition` — role-scoped task queue and worker execution transitions.
- `GET /api/v1/flow-pool` — admin sees warehouse variances; each client sees only its own.
- `POST /api/v1/flow-pool/{id}/review`, `POST /api/v1/flow-pool/{id}/submit` — admin-only review and explicit inventory posting.
- `GET /api/v1/inventory`, `POST /api/v1/inventory` — tenant inventory; create is warehouse-admin only.
- `POST /api/v1/scans` — worker/admin scan event; event IDs are idempotent.
- `GET /api/v1/operations`, `GET /api/v1/yard` — warehouse or role-scoped views.
- `GET /api/v1/labels/{sku}` — ZPL label payload.
- `PUT /api/v1/settings/erp`, `GET /api/v1/erp-sync` — admin-only ERP connector.
- `POST /api/v1/users` — warehouse-admin account provisioning.

OpenAPI documentation is available at `/docs`.
