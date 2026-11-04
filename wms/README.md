# Segen WMS (standalone service)

This directory is the reusable partner-warehouse WMS template. It runs as its own service and database, not mounted inside the ERP/CRM. The default is one shared multi-warehouse deployment managed from HR: every warehouse is a tenant that HR opens, syncs and stops through the platform API (`WMS_PLATFORM_KEY`, `ext/platform.py`; in HR: 仓库 › 开通 WMS). Each warehouse has its own administrator, client portal accounts, worker accounts, inventory, operation history and warehouse-specific HR / ERP keys; every query is filtered by tenant, and clients within a warehouse are isolated by client code. A single-warehouse deployment (its own service and database, pinned with `WMS_INSTANCE_SLUG`) is set up only when a client contract requires it.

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

## Architecture layers mapped to the WMS workspace

| Layer | WMS implementation |
|---|---|
| Business systems | ERP work tasks and approved warehouse work scope; third-party client order/inventory records remain isolated inside the partner WMS; OMS handles channel orders and fulfillment programs. |
| System interfaces | ERP task inbox and minimal execution outbox; tenant-scoped connector events; appointment and return records; warehouse-local order and stock status. Customer orders, SKU/client/bin identifiers and inventory records are not sent to the ERP; each outbox event carries only an operation code and its quantity (for `count` the counted quantity, for `count_adjust` the signed submitted adjustment). |
| Warehouse management | Inbound appointments/receipts/putaway; staffing task dispatch and reports; warehouse/client/product/location data; returns; transfer and FIFO replenishment; inventory, labels and count-variance flow pool; task execution and audit history. |
| Inventory flow pool | Count observation → pending review → approved amount/reason → explicit submit. Until submit, the inventory ledger and client book balance stay unchanged. Only one open variance may exist per SKU/bin; a bin count of a lot-tracked SKU is compared with that bin's lots. Submission is refused if the book changed since the count (reject and recount), otherwise it updates SKU stock and the lots once and records an immutable operation/outbox event. Rejected variances do not change stock. |
| Device and shop-floor control | Browser/PDA scan workflows and label output are supported. PLC, conveyor, RGV/AGV and RFID integrations remain adapter/infrastructure work and are not shown as active controls. |

The left navigation follows the warehouse workflow and groups the flow pool under **库存管理**. The home page links directly to it; the flow page summarizes pending review, pending submission, and submitted adjustments.

The WMS is the system of record for partner warehouse inventory and warehouse execution events. ERP/CRM can issue a warehouse task to the WMS task inbox; the warehouse owns its acceptance and execution state. A worker scan changes the WMS ledger once and creates an outbox entry in the same database transaction. The outbox retries transient failures and sends a stable `external_ref` to the existing ERP ingestion API, which is idempotent. The worker does not enter the same operation a second time in the ERP.

OMS keeps the sales channel separate from the fulfillment program and warehouse operation type. Each platform/carrier connection is tenant-scoped; connector secrets are encrypted, and inbound order events use a connector key plus an idempotency key. Outbound order updates are durably queued and visible in the event log. Platform-specific polling, OAuth signing, label purchasing and shipment reporting require a provider adapter and that provider's authorized app credentials; the generic connector template is not represented as a live marketplace integration.

An ERP employee number must be assigned to each worker account. Configure the WMS tenant with the ERP worksite code and the warehouse-specific ERP API key. In the ERP, configure that key as a warehouse-scoped ingest source and map worker identifiers / generic operation codes as needed. The outbound allowlist contains only an opaque event ID, employee number, work date, operation code, operational quantity/error count, duration field and worksite code. `receipt`, `putaway`, `count`, `count_adjust`, `pick`, `pack`, `ship`, `return`, `transfer`, `dock_in`, `dock_out`, `vehicle_checkin`, `vehicle_dispatch`, and `exception` are sent in the `op` field. The `qty` field is the operation quantity: for `count` it is the physically counted quantity and for `count_adjust` it is the signed approved adjustment, so count results and stock deltas do reach the ERP as bare numbers. Customer, order, SKU, bin, address, tracking, customs and free-text note fields stay in the partner WMS. Duration is currently sent as zero and is not a measured duration; replace it with validated elapsed work time before using time-based productivity or billing.

Third-party WMS vendors can either post normalized events to the ERP's existing authenticated ingest API or use a vendor adapter that maps their scan events to that API. This standalone service does not couple their inventory databases to the ERP. Each vendor/warehouse receives a distinct API key and warehouse scope in the ERP.

## Included in this first standalone slice

- Per-warehouse instance pinning plus tenant-scoped warehouse admin, worker terminal, and client portal roles.
- Idempotent task intake for inbound, outbound, return, transfer and service work instructions; task queue and release/accept/start/exception/complete transitions. Shenyi ERP instructions must contain only work scope and must not contain commercial order or inventory detail.
- SKU, barcode, FNSKU, client code, location and stock balance.
- Warehouse zone/bin master with location type, capacity, putaway priority and pick-path sequence; stock lots retain receipt date, bin, quality status and reserved quantity.
- Storage/pick separation: OMS release checks pick-zone availability only; shortages become replenishment work. Replenishment moves the oldest available storage lots into a pick bin without changing total stock.
- FIFO lot allocation to manually generated pick waves, deterministic aisle/bin route ordering, worker pick confirmation, and guarded shipment posting.
- A first OMS order lifecycle with separate channel and service codes; the test set includes standard, 快转, FBA, FBC, FBE, MSF, MCF, VC and VFLEX profiles without assuming identical meanings across providers.
- Mobile-first scan UI for receiving, putaway, counts, picking, packing, shipment, returns, transfers, exceptions, vehicle check-in/dispatch and dock occupation/release.
- Inbound appointment week calendar with local date/time booking, actual arrival confirmation, overlapping-slot capacity control, live dock assignment, occupied/free dock board, unloading completion and automatic dock release.
- Department-specific CSV templates, preview/validation, explicit commit, failed-row exports and work-task exports for headhaul, customs, inbound, putaway, inventory control, picking, outbound, returns, destruction and claims. Imports create work instructions; physical inventory changes still require the warehouse scan/approval workflow.
- Repeatable, tenant-scoped `DEMO-` test dataset, added from the warehouse-admin UI. It includes storage and pick bins, dated stock lots, replenishment settings, eight service-code orders, and an OMS order designed to exercise the shortage → replenish → FIFO pick → shipment path.
- Receipt and return increase inventory; shipment decreases inventory; negative stock is blocked. Count variances enter a separate flow pool and do not change client book stock until a warehouse administrator reviews and explicitly submits them. The submitted adjustment is recorded in the immutable history and ERP outbox.
- ZPL label generation for SKU / barcode / FNSKU and location.
- Platform connector templates for inbound order normalization (webhook/API push), idempotent sync history, and outbound order status queueing; service types and operation mappings can be configured per connector.
- Shipment records that store tracking numbers and carrier-returned ZPL, PDF, PNG, EPL or HTML content; label print/reprint actions and copies are audited.
- Billing documents with line items, currency in minor units, explicit tax rates and draft/issue states; issue is blocked until shipment. Invoice printing is audited.
- Encrypted per-tenant ERP API keys, an asynchronous retryable outbox, and a sync status view for warehouse administrators.
- No public sign-up; tenant creation is an offline operator command. Client accounts see only their assigned client code; workers only see their own operation history.

This is a reusable framework, not a finished commercial WMS. The connector inbox accepts normalized orders and the outbox records status updates, but dedicated production adapters for marketplace OAuth/polling, carrier label purchase/tracking, platform-specific returns, carton/LPN/pallet inventory, complete ASN disposition, advanced yard dispatch, and labor optimization remain follow-on work. A saved label is returned to the client for its printer workflow; the server does not install or control a warehouse printer driver. Billing supports auditable drafts and issue gates; legal invoice numbering, VAT obligations, seller identity and accounting exports still need configuration for the billing entity and jurisdiction. Appointment and dock records provide a warehouse-local schedule and live occupancy workflow; they do not replace a full TMS or carrier appointment integration. See [PARTNER_WMS_TEMPLATE.md](PARTNER_WMS_TEMPLATE.md) for the standard workflow and extension boundary.

## Overseas-warehouse extension (`/api/v2`, `ext/`)

Modelled on the scope of Lingxing / Ecang-style 3PL overseas-warehouse systems. Four front ends share one backend:

| Page | Who | Purpose |
|---|---|---|
| `/console` | admin, worker | Desktop admin console (the former v1 workspace is merged in: dock appointments, locations, replenishment, count-variance review, ERP work tasks, bulk import/export, operation history, accounts / ERP connection / demo data): dashboard, exception centre, ASN/receiving, putaway, order review & waves, pack station, carrier handover, returns, VAS, stock, counts, reports, clients/balances, prices & carrier channels, fees & statements, SKU master |
| `/pda` | admin, worker | Handheld scan flows: receive, putaway, pick (bin + product verified), pack check, truck loading, move, blind count, return receipt/inspection, universal scan lookup. Wrong scans beep and vibrate. |
| `/oms` | client (admin can preview) | Client portal: balance & fees, products, inbound ASN, orders (single + CSV batch), address edit, cancel/intercept, return advice & unknown-parcel claim, VAS requests, stock/age/expiry, statements, replies to exceptions |
| `/` | all | Single sign-in: clients go to `/oms`, workers on handhelds to `/pda`, staff to `/console` (`/?choose=1` shows the choice) |

Business types: parcel / pallet / container (ISO 6346 check digit) inbound; B2C dropship; B2B, FBA, WFS, TEMU replenishment (carton labels required); transfer; self pickup; returns incl. unknown parcels; relabel / kitting / dekitting / photo / inspection / repack; cycle counts; holds and destruction; prepaid billing with storage tiers.

Error-proofing (each enforced server-side, not only in the UI):

- **Inbound**: ASN must be submitted and arrived before receiving; box-count and seal mismatches raise exceptions; receipts are idempotent by `event_id`; over-receipt needs an admin and a reason; lot/expiry mandatory for controlled SKUs; short shelf life and goods not on the ASN go to quarantine on hold; damaged units are received as damaged; another client's goods are refused; discrepancies are reported to the client on finish.
- **Putaway**: the scanned product must match the task; target must be a storage/pick bin, not frozen, within capacity and respecting single-SKU bins.
- **Order review**: address/postcode check per country, carrier channel coverage and weight limit, client balance + credit, total stock; failures put the order on hold with the reason instead of failing later.
- **Picking**: bin and product scans must match the allocation; intercepted orders cannot be picked; short picks release the reservation, reallocate FEFO from other bins, open a count task and an exception.
- **Packing**: only ordered items, never more than ordered; parcel weight compared with the SKU master (±15 % or 150 g; admin override with reason); carrier max weight; duplicate tracking numbers refused; FBA/WFS/TEMU cartons need a box label.
- **Handover**: a parcel can only be loaded onto a manifest of its own carrier; intercepted orders are refused at the truck; orders ship (stock out + fees) only when all their parcels are handed over.
- **Cancel / intercept**: before picking releases stock; after picking marks the order intercepted and raises a put-back exception; shipped orders must use a return.
- **Returns**: return quantities validated against what was shipped; grade C/D cannot be restocked; unknown parcels are logged and can be claimed by tracking number (clients see limited fields).
- **Inventory**: frozen bins during counts; blind count, recount by a different person, agreed variances go to the review flow pool (no silent stock change); holds cannot cover reserved stock; expired stock cannot be released; destruction only for held/damaged stock with a client approval reference.
- **Billing**: every automatic fee has an idempotency key; fees deduct from the prepaid balance; voids refund and are blocked once on an issued statement; daily storage accrual by m³ × age tier; SKUs without dimensions are flagged.
- **Monitors** (every 10 minutes, or `POST /api/v2/monitors/run`): orders past cut-off, ASNs not received after 48 h, putaway older than 24 h, expiry warnings and auto-hold of expired lots, stale waves, low balances, book-vs-lot mismatches, over-capacity bins, unclaimed returns > 30 days, yard no-shows, blocked ERP outbox. Set `WMS_DISABLE_MONITOR=1` to switch the loop off.

### Containers, pallet / carton marks, transload and labels

**Transload / cross-dock (快拆, `/api/v2/transload`)** — modelled on the standalone CDW unloading tool, with every rule enforced server-side:
forecast per destination warehouse (pasted from Excel) → pallet marks with QR `container|destination|P01` (numbers continue when marks are appended, unused marks can be voided) → gate-in with photos (open door + seal) → per-pallet receipt with the box count typed or scanned box by box (each box code once per container; boxes missing from the advised list or belonging to another destination are flagged) → putaway → close with the empty-container photo (unreceived marks need confirmation and become a client exception; box differences per destination are reported) → outbound plan (received pallets only, matching destination, one open plan per pallet) → loading with plate + dock photos, plan-only scanning, temporary additions with a reason, tail-pallet split into `P01R` (keeps the original receipt date), pallets taken off the truck must be confirmed back, full-truck photo to finish → statistics per container × destination and CSV export.
Fees: unloading per container size at gate-in, per pallet and per box at close, per pallet at loading, and per pallet-day after the client's free days (`transload_free_days`, default **14**; day 1 is the receipt day, charging starts on day 15).

**Dropship arrivals as containers (一件代发来货)** — every ASN is a container. Arrival types: container, pallet, LTL, parcel, mixed carton, FBA return, removal order, transfer, walk-in, plus unplanned arrivals. Carton marks `ASN|C001|SKU|qty` are generated from units per box (mixed cartons `ASN|C001|MIX|n` carry a contents list) and pallet marks `ASN|CLIENT|P01`. Scanning a carton mark receives the whole carton; about 1 in 10 cartons (stable per code) is a sample that must be opened and counted, mixed cartons are always counted, and differences become client exceptions. Container ASNs need the gate-in photo on arrival and the empty-container photo on finish. Unplanned goods are logged with photos, cannot be received, and are claimed by the client with the full reference and the contents.

**Labels and printers (`ext/labels.py`)** — templates for FNSKU, EAN-13, UPC-A, Walmart WFS (GTIN), TEMU, SKU Code 128, suffocation warning, pallet mark, carton mark and location label, rendered as ZPL (Zebra and the ZPL emulations of Honeywell, SATO, Citizen, Godex, Toshiba TEC, Printronix, Brother TD-4), TSPL (TSC, Gprinter, Xprinter, HPRT, iDPRT, Munbyn), EPL2 (legacy Zebra / Godex), DPL (Datamax / Honeywell) or HTML for any printer with an OS driver (Brother QL, DYMO, Rollo, A4 laser). 203 / 300 / 600 dpi. Codes are validated before printing (FNSKU format, GTIN check digits). Printer profiles are set per warehouse; the browser opens HTML in a print window, sends ZPL to a running Zebra Browser Print, or downloads a `.prn` file. Reprints need a reason and every print is recorded.
Relabel VAS orders print the target SKU's label (quantity still to do + spare %), and cannot be completed until the labels were printed and a sample of applied labels (3 units) scans as the target SKU — never the old one.
EPL2 and DPL output is generated from the printer manuals but has not been tested on physical printers; check the first print on each model.

Photos (`/api/v2/photos`) are compressed in the browser and stored in the database.

### One integrated system, upstream and downstream

The old v1 page is gone; every v1 function lives in the console / PDA, and the v1 API stays available for existing integrations (the v1 ship endpoint now books the same fee, event and platform push as the v2 handover). Data flows end to end:

```
shops (Amazon, Shopify, eBay, Walmart, TEMU, TikTok, WooCommerce) ──pull orders──┐
client ERP (领星, 易仓, 马帮, 积加, 通途 … via /openapi/v1 + API key) ──push──────┤
client portal /oms ───────────────────────────────────────────────────────────────┤
                                                                                  ▼
                        OMS review → wave → scan pick → pack check → live carrier label
                                                                                  │
carrier APIs (Sendcloud, EasyPost, Shippo, ShipStation, DHL Paket, DHL Express,   │
UPS, FedEx, GLS, PostNL, any REST carrier by config) ◄──── buy / void / track ────┤
                                                                                  ▼
             handover → stock out + fees → webhooks to the ERP → tracking pushed back to the shop
```

**Carriers (`ext/carriers.py`, `ext/shipping.py`)** — one adapter interface (create label, cancel, track, test). Accounts are per warehouse or per client (the client's own contract), credentials encrypted, sandbox / production. A channel in "live label" mode buys the label at the pack station from the weighed parcel: hand-typed tracking numbers are refused, a retry reuses a label already bought (reference `<order>-<parcel>`), carrier errors stop packing with the carrier's message, repack / cancel void labels at the carrier, non-EU parcels require HS code and declared value, postage is re-billed with an optional markup, tracking of handed-over parcels is polled and stored. Carriers without a built-in adapter are configured with the `generic_rest` JSON template (URL, auth, body placeholders, response paths) — no code change.

**ERP / open API (`ext/openapi.py`)** — per-client API keys (`X-Api-Key`, only the hash is stored), endpoints under `/openapi/v1` for products, inbound orders, orders (single / batch), cancel, address change, stock, returns and tracking — running the same business logic as the portal. Webhooks for 15 event types (order created / on hold / released / packed / shipped / cancelled, parcel tracking, inbound arrived / received / closed, returns, transload closed / loaded, client exceptions) are signed `X-Segen-Signature: sha256=HMAC(secret, timestamp + "." + body)`, sent only to public HTTPS endpoints, retried with backoff (1 min … 24 h) and reported when they keep failing.

**Shops (`ext/platforms.py`)** — OAuth authorisation (Amazon SP-API, Shopify, eBay, TikTok Shop) or API keys (Walmart, TEMU, WooCommerce). Orders are pulled every 15 minutes (configurable) and created through the normal order intake (deduplicated by platform order id; orders with unmapped SKUs stop with a client exception instead of becoming partial); after handover the tracking number is pushed back with retries. Amazon reads the shipping address with a restricted data token, which requires the developer app to be approved for PII.

Environment for integrations: `WMS_PUBLIC_URL` (OAuth redirect `<url>/api/v2/platform-oauth/callback`), optional `WMS_APP_<PLATFORM>_CLIENT_ID` / `_CLIENT_SECRET` (and `_APPLICATION_ID`, `_RU_NAME`, `_SERVICE_ID`, `_APP_KEY`, `_APP_SECRET`) for a shared developer app. Background jobs (webhooks, shop sync, platform push every minute; tracking every 30 minutes) run in a worker thread so external APIs never block requests.

The carrier and platform adapters follow the providers' published API contracts and are tested against recorded request / response shapes; each still needs a first run with real sandbox credentials before going live.

### 实时作业看板 (live work board)

Console → 总览 → 实时作业看板 shows every document being worked on in this warehouse, in lanes: container unloading, receiving, transload unloading, putaway, pick waves, outbound by cut-off time (with the orders at each stage, on hold / short picks flagged), VAS and returns awaiting inspection. Each card has a progress bar (scanned against planned) and a time bar (time used against its limit), the number of operators who scanned on that step in the last 10 minutes (a count, never names) and a state: overdue, at risk (forecast past the limit), stalled (no scan for 15 minutes), in progress, waiting. Outbound uses the orders' cut-off times; the other lanes use per-warehouse minutes counted from arrival / gate-in / task creation, which the admin sets under 时效设置 (`/api/v2/ui-layout/sla`). Refreshes every 15 s, has a full-screen mode, `GET /api/v2/live-work` (admin, worker).

### Jobs on the HR live board

Our WMS is one of the job sources of the HR live board (the others: jobs a site manager creates in HR, a client's system). Every integration round (60 s) the warehouse's active work — inbound being received, transload containers being unloaded, pick waves — plus work finished in the last day is sent to HR's `/api/v1/work-jobs/ingest` with the warehouse's ERP key (URL derived from `ERP_INGEST_URL`, or `HR_JOBS_URL`); only changed jobs are resent. HR upserts by reference, takes the quantity from our scans and closes the job when the work is finished here. Who works on a job and for how long is recorded in HR (site manager assigns, workers start / pause on their phone). Only work fields are sent: document number, planned and scanned quantity, status — no customer names, SKUs, addresses or notes. Pay records for this work keep coming from the scan feed (`/ops/ingest`); closing a WMS job does not create them a second time.

### Inbound booking (入仓预约) and dock scheduling (月台调度)

Two separate processes, linked on the day:

- **Inbound booking** = planning. A client (OMS), shipping line or haulier (entered by staff) requests a receiving slot, bound to the ASN, the transload container, the container number and / or the plate. The warehouse defines its receiving capacity per weekday window and cargo type (container / truck), schedules the booking into a window with free capacity (admin override with reason when full) and issues the booking number; the requester confirms (staff record who confirmed for shipping lines / hauliers) or declines with a new wish. Parcels do not book slots: their tracking numbers are forecast on the ASN, scanning one at receiving finds the ASN, every parcel is checked against the list (duplicates refused, parcels not forecast flagged), and forecast parcels that never arrived are reported when receiving is finished.
- **Dock scheduling** = the live yard (console board, PDA gate flow). Today's bookings appear on the board; a vehicle checks in at the gate (confirmed booking for today, matching container — otherwise admin override; arrivals outside the slot and walk-ins are flagged) and waits in the waiting area until a free dock is assigned; the dock card shows the vehicle, the booking and the ASN / transload progress; "work done" tells the driver (status page `/driver?t=…`, QR on the printed gate slip) to check out, and checking out releases the dock. A dropped container (full or empty, plate / description recorded) keeps its dock occupied or is moved to a yard spot; a pickup driver is sent straight to that dock and the dock is released when the driver checks out. Monitors flag no-shows, waits over 2 h, finished vehicles not checked out after 1 h and containers dropped for more than 48 h.

The old v1 dock-appointment API stays available for existing integrations; the console and PDA use the new flow.

### Full demo data and functional self-test

Console → 账号 / ERP / 演示数据 → **灌入全量演示数据并自检** (`POST /api/v2/admin/demo-full`, admin) walks every business flow through the real API as admin, two workers and two clients, checks the error-proofing rules on the way (about 30 wrong actions that must be refused), leaves data in every state for demos and training, and finally verifies that book stock equals lot stock. All data belongs to the clients DEMO-EC / DEMO-TL, DEMO- locations and demo.* users (fresh passwords shown once per run), so real clients, default prices and stock are not touched. It can be run repeatedly; each run uses new document numbers.

Stock always moves through `ext/common.py` (`stock_in`, `stock_out_lot`, `move_stock`), which keeps `SKU.on_hand`, lots and the operation ledger in step. Schema upgrades are additive and automatic at start-up (new columns are added, and VARCHAR columns are widened on PostgreSQL).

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
# Only for a single-warehouse deployment a client contract requires, pin it to that warehouse's slug
# (the shared multi-warehouse deployment leaves it unset; HR opens its warehouses through the platform API):
export WMS_INSTANCE_SLUG=demo-warehouse
uvicorn main:app --reload --port 8000
```

Open `http://localhost:8000`. For a dedicated warehouse instance, the login page reads the pinned slug from `WMS_INSTANCE_SLUG`; bootstrap must use that same slug. Bootstrap runs only when all three `WMS_BOOTSTRAP_*` values are set, and should be removed after the first administrator is created. Provision the dedicated warehouse tenant with `python manage.py --slug ... --name ... --admin ... --admin-name ...`; the password is requested interactively.

**Forgotten admin password.** Set `WMS_ADMIN_RESET_ONCE=1` and `WMS_ADMIN_RESET_PASSWORD` (12+ characters) on the service and redeploy: the admin named in `WMS_ADMIN_RESET_USER` (default: `WMS_BOOTSTRAP_ADMIN`) of the instance's warehouse gets that password and is re-activated. Remove both variables after logging in; while they are set, every restart puts that password back.

For local-only use, SQLite is the default. Production must set a managed PostgreSQL `DATABASE_URL` and keep durable backups. Do not deploy with SQLite on an ephemeral container filesystem.

## Deploy as a separate Render service

**Default: one shared multi-warehouse deployment, managed from HR.** Create one **Web Service and one managed PostgreSQL database** connected to this repository, set **Root Directory** to `wms`, and deploy its Dockerfile. Set `DATABASE_URL`, `WMS_JWT_SECRET`, `WMS_ENCRYPTION_KEY` and `WMS_PLATFORM_KEY` (at least 32 random characters); leave `WMS_INSTANCE_SLUG`, `WMS_SSO_SECRET` and `HR_JOBS_URL` unset, because they would apply to every warehouse of the deployment. In HR, register the service under 客户仓 WMS › WMS 部署 (address + the same platform key, then 测试连接), and open each warehouse from HR's 仓库 page (开通 WMS): the WMS creates the tenant, seeds locations and stores the HR address and keys, with no pairing code and no first-admin command. `WMS_HR_URL` (the HR address, https) gives the login page its 用集团账号登录 link when no warehouse is named in the address.

**Single-warehouse deployment, only when a client contract requires it:** a new Web Service and database as above, plus a unique `WMS_INSTANCE_SLUG` for that warehouse (the platform API then refuses any other warehouse with 409). With `WMS_PLATFORM_KEY` set it is still opened and managed from HR (register it as its own WMS 部署); without it, set `ERP_INGEST_URL` or pair it by 对接码 and provision the first tenant/admin through a one-off shell/console command. A sample variable file is in `.env.example`; do not use its placeholder values in production.

This repository change does not create a Render service or database. Those are separate billable resources and should be provisioned after service size, region, and database plan are chosen.

## Single sign-on from HR

HR (yb-hr-v6) is the account source. On the default shared deployment, HR's 开通 WMS writes each warehouse's sign-on secret and push key on both sides at once (no pairing code); people then enter with one click from HR, without a WMS password. A warehouse HR manages (`managed_by` 'hr') refuses a pasted pairing code, 断开 and the manual ERP key with 409; its link changes only from HR (同步, 同步并更换密钥, 停用 WMS). For a hand-made warehouse, an admin adds it in HR under **客户仓 WMS** (address, tenant slug, shared secret):

- **Hand-made warehouses: the pairing code.** In HR → 客户仓 WMS → 生成对接码, then in this WMS → 系统设置 → 对接 HR 系统 → paste → 连接. That stores the HR address, the ingest key and the single-sign-on secret for this tenant (encrypted with `WMS_ENCRYPTION_KEY`); no environment variables are needed. See `docs/WMS对接HR说明.md`.
- Older deployments can still set `WMS_SSO_SECRET` (at least 32 characters, the same value in HR) and `WMS_HR_URL` (the HR address, https) as environment variables; they are the fallback when the tenant has not been paired. Without either, `/sso` is off.
- With the HR address known (paired or `WMS_HR_URL`), the WMS login page shows **用集团账号登录** (opens HR at the WMS entrance) and **反馈 / 工单 → HR**.
- HR signs a one-time link valid for 60 seconds (`/sso?t=…`, HS256, issuer `yb-hr`, audience = tenant slug). Each link works once.
- The first entry creates the WMS user `hr:<username>`, linked by HR user id. Name, role, employee number and client code are refreshed from HR on every entry.
- Roles: HR admin and warehouse / operations managers → `admin`; team leaders and workers → `worker` (only for the HR warehouse the deployment is assigned to); client accounts only when HR names their client code.
- Deactivating a person in HR, changing their role or warehouse, or blocking them for this deployment calls `POST /api/v2/sso/revoke`. The WMS user is deactivated immediately, and every open session ends with it.
- HR stores the secret encrypted (key from `WMS_LINK_KEY`, else `SECRET_KEY`). Changing that key means re-entering the secrets.

## Security notes

- JWT sessions expire after ten hours and are held in browser session storage.
- Startup fails unless `WMS_JWT_SECRET` (at least 32 bytes) and a valid Fernet `WMS_ENCRYPTION_KEY` are set; `WMS_ALLOW_INSECURE_DEV=1` relaxes this for local development only.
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
- `GET/POST /api/v1/locations`, `PUT /api/v1/locations/{id}` — warehouse bin master and adjustable priority/capacity/pick sequence.
- `GET /api/v1/yard/appointments?from_at=...&to_at=...`, `POST /api/v1/yard/appointments` — time-window appointment calendar and dock-capacity guarded booking.
- `POST /api/v1/yard/appointments/{id}/arrive`, `/assign-dock`, `/complete`, `/cancel`, `GET /api/v1/yard` — actual arrival, available-dock assignment, live occupancy, dock release and appointment cancellation.
- `GET /api/v1/inventory/lots`, `POST /api/v1/inventory/lots` — lot, quality, location and reservation balances.
- `GET /api/v1/putaway/suggestions` — capacity-aware storage-bin recommendations ranked by priority.
- `POST /api/v1/replenishment/rules`, `GET /api/v1/replenishment/suggestions`, `POST /api/v1/replenishment/{sku}/execute` — min/max replenishment with FIFO source lots.
- `POST /api/v1/oms/orders`, `POST /api/v1/oms/orders/{id}/release`, `POST /api/v1/oms/waves`, `POST /api/v1/oms/waves/{id}/pick`, `POST /api/v1/oms/orders/{id}/ship` — first OMS-to-warehouse fulfillment loop. Send a client-generated `event_id` with pick confirmations (and `?event_id=` on replenishment execute) so retries are not applied twice.
- `GET/POST /api/v1/connectors`, `GET /api/v1/connectors/events` — tenant connector templates and auditable pull/push/webhook events. Each new connector must name the one `client_code` it may create orders for; other client codes are rejected with 403 (connectors created before this field existed are not restricted until recreated).
- `POST /api/v1/connectors/{id}/orders/inbound` — normalized order intake using `X-Connector-Key` and `idempotency_key`; external apps should map their native payload to the WMS order schema.
- `POST /api/v1/connectors/{id}/orders/{order_id}/push` — idempotently queue an outbound state update for its provider adapter.
- `GET /api/v1/oms/analytics` — service and status counts used by the operations chart.
- `POST /api/v1/oms/orders/{id}/shipments`, `POST /api/v1/shipments/{id}/print`, `GET /api/v1/shipments`, `GET /api/v1/print-records` — shipment labels and print history.
- `POST /api/v1/oms/orders/{id}/billing-documents`, `POST /api/v1/billing/documents/{id}/issue`, `POST /api/v1/billing/documents/{id}/print`, `GET /api/v1/billing/documents` — auditable billing drafts, shipment-gated issue, and print output.
- `GET /api/v1/bulk/modules`, `GET /api/v1/bulk/templates/{module}.csv`, `GET /api/v1/bulk/exports/{module}.csv` — department-specific import templates and work-task exports.
- `GET /api/v1/bulk/data-exports/{dataset}.csv` — department-linked operational records for appointments, receiving/putaway/count/picking/outbound/returns scans, inventory/lots/flow pool, OMS orders, shipments, pick allocations and billing documents. Customs and destruction currently export their department work queues because those workflows do not yet have separate domain ledgers.
- `POST /api/v1/bulk/imports/preview`, `POST /api/v1/bulk/imports/{id}/commit`, `GET /api/v1/bulk/imports/{id}/errors.csv` — row validation, explicit task creation and downloadable rejected rows.
- `POST /api/v1/admin/demo-data` — admin-only, idempotent demo dataset creation for a tenant.
- `POST /api/v1/scans` — worker/admin scan event; event IDs are idempotent. IDs starting with the system prefixes `flow-submit:`, `task:`, `oms-ship:` or `replenish:` are rejected.
- `GET /api/v1/operations`, `GET /api/v1/yard` — warehouse or role-scoped views.
- `GET /api/v1/labels/{sku}` — ZPL label payload.
- `PUT /api/v1/settings/erp`, `GET /api/v1/erp-sync` — admin-only ERP connector.
- `POST /api/v1/users` — warehouse-admin account provisioning.

Service-code mapping note: Amazon documents MCF as fulfilling orders placed outside Amazon; FBE is eMAG's integrated fulfillment service; MSF refers to Amazon India's Multi-Seller Flex program; and VC is a vendor relationship/account, not itself a warehouse operation. Default routes reflect that distinction: FBA stock preparation and VC vendor-direct records do not enter the parcel-pick wave; MCF/FBC/FBE orders route to the marketplace fulfillment owner; MSF/VFLEX and standard/快转 operations can enter partner-warehouse picking. A warehouse can override these defaults explicitly per order via the API. `VFLEX` and any internal use of `FBC` should be mapped to the partner's actual program and workflow at connection setup. See Amazon [SP-API Orders](https://developer-docs.amazon.com/sp-api/reference/getorders), [MCF API](https://developer.amazonservices.com/amazon-multi-channel-fulfillment-mcf-api), [eMAG FBE](https://marketplace.emag.ro/infocenter/grow-your-business/fbe/?lang=en), [TikTok Shop order/fulfillment integration guide](https://partner.tiktokshop.com/docv2/page/ct1jsxkb), [SHEIN fulfillment API portal](https://openapi-portal.sheincorp.com/), and [Cdiscount Fulfillment](https://marketplace.cdiscount.com/service/octopia-fulfillment/).

OpenAPI documentation is available at `/docs`.

## Process blocks and 问助手 (same as the HR side)

Every process page of the console and the client portal starts with one block (`W.guide`): the flow as a 串联图 (done / up now / 断点 / 堵点, numbers = documents waiting at that step), "现在做什么" with the plain-language how-to of the step that is up, 怎么做 (every step) and ✦ 问助手. The assistant (`/api/v2/assistant`) has five fixed skills (what to do now / explain / checklist / draft a message zh-en-de / what can go wrong). With `ANTHROPIC_API_KEY` set on the service it answers with Claude from the page's flow state (sanitised, no addresses, phones, tracking numbers or credentials); without it, when the call fails or after 30 questions per user and hour it answers from the step texts, so the button always works. Optional env: `ASSISTANT_MODEL`, `ASSISTANT_EFFORT`.

## Languages

Chinese is the source language of the pages. The language select in the top bar (console, PDA, client portal) switches the interface at run time: Chinese text is replaced from the warehouse's dictionary (`/api/v2/i18n/{lang}`, built-in core for menus and common words plus what the admin translated), everything rendered later is translated too, Arabic is right-to-left, and Chinese without a translation is reported back. The warehouse admin translates what is missing in 系统设置 › 界面翻译 with the AI provider (`GEMINI_API_KEY` free tier or `ANTHROPIC_API_KEY`), corrects entries by hand, exports / imports JSON. Dictionaries are per tenant.
