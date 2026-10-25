# European cross-border operating model

## Purpose and design decision

This is the operating reference for a China-to-Europe cross-border commerce stack with independently operated partner WMS instances. It covers the commercial and physical chain from factory readiness to consumer delivery, but keeps Shenyi's ERP focused on outsourced labor and warehouse service delivery.

The system boundary is strict:

- The merchant, marketplace, customs broker, carrier and partner warehouse systems own commercial orders, customer identities, product/cargo master data, stock, transport documents and tracking.
- A partner WMS may hold the data it needs to run that partner's warehouse. It is an independent system and database per partner warehouse.
- Shenyi ERP receives only the agreed work scope and worker execution events needed for staffing, attendance, piece-rate/time metrics, exceptions and service-level reporting. No customer/order/product/inventory/transport record is replicated into Shenyi ERP.
- OMS and TMS can be deployed by the merchant or partner. Shenyi's WMS template offers warehouse execution and adapters; it does not become the system of record for every partner's commerce or freight data.

## End-to-end flow: factory to consumer

| Stage | Business work and hand-off | Typical accountable system/party | Optional service profile |
|---|---|---|---|
| 1. Product and market readiness | Product specification, HS classification, country-of-origin evidence, safety/technical documents, packaging data, language and consumer information, EPR registrations, marketplace listing readiness | Merchant/importer, factory, compliance provider, marketplace | Product compliance, testing, inspection, labeling, packaging redesign, translation |
| 2. Demand and supply planning | Forecast, purchase order, supplier confirmation, production milestones, component/material readiness, allocation by channel and destination | Merchant ERP/OMS, factory ERP | Forecasting, procurement, production follow-up, vendor consolidation |
| 3. Factory production and QC | Batch/lot creation, inline/final QC, quantity reconciliation, carton/pallet build, carton marks, dimensions/weight capture, release decision | Factory/QC system | Factory audit, sampling, rework, relabel, kitting, cartonization |
| 4. Origin collection | Pickup appointment, vehicle/driver check-in, loading count, seal, proof of collection, origin cross-dock or consolidation | Origin TMS/forwarder | Factory pickup, milk run, consolidation, export packing, palletizing |
| 5. Export documentation and clearance | Commercial invoice, packing list, export declaration, licenses/controlled-goods checks, export release | Exporter and customs broker | Export brokerage, document preparation, inspection coordination |
| 6. International transport | Book and tender cargo; hand-offs and milestones for air express, postal/e-commerce line, air cargo, LCL/FCL ocean, rail, road or multimodal; capacity, cutoff and exception control | Forwarder/carrier TMS | Economy/standard/express, DDP or DAP, direct injection, consolidation, insurance |
| 7. EU pre-arrival and border | Entry Summary Declaration/security filing, ENS data quality, carrier/broker submission, arrival and risk-control response | Carrier/forwarder and customs broker | ICS2 filing, house/master consignment data, broker representation |
| 8. Import customs, tax and release | Import declaration, importer of record, customs value/origin/classification, duty, import VAT, transit procedure if applicable, release and proof | Importer and customs broker | DDP/importer service, DAP, customs representation, transit/NCTS, fiscal representation where applicable |
| 9. EU receiving node | Receive at port/airport, bonded or transit warehouse, 3PL, marketplace fulfillment center, or cross-dock; discrepancy and damage handling | Destination WMS/3PL or marketplace | Deconsolidation, pallet breakdown, appointment/dock, bonded storage, cross-dock |
| 10. Inventory positioning | Putaway, reserve/pick-face replenishment, marketplace inbound, multi-channel availability and allocation, safety stock | Merchant OMS plus warehouse WMS | FBA/FBC/FBE/VC or other marketplace program, own-site stock, multi-warehouse split |
| 11. Order orchestration | Ingest order, payment/fraud/hold gate, promise date, destination/service eligibility, stock reservation, split/merge, fulfillment node selection, cancellation and backorder handling | Merchant OMS/channel connector | Marketplace order, DTC, B2B/wholesale, marketplace-fulfilled, seller-fulfilled |
| 12. Warehouse execution | Release task, wave/batch/cluster pick, FIFO/FEFO if product rules require, scan verification, pack, inserts/value-added work, label, manifest, sortation, dispatch | Partner WMS | One-piece parcel, FBA prep/replenish, FBC/FBE prep, Temu/TikTok/SHEIN channel rules, fast transfer, B2B pallet/carton |
| 13. Parcel and linehaul hand-off | Rate/service selection, carrier booking, label/manifest, bag/cage/pallet close, trailer/load scan, carrier collection and first-mile acceptance | TMS/carrier platform | Parcel, postal, locker, pickup point, bulky freight, linehaul injection, return label |
| 14. Last mile and proof of delivery | Event normalization, address/route exception, delivery attempt, safe place/neighbor/locker, signature/photo/POD where supported, consumer notifications | Carrier and delivery platform | Home, pickup point, locker, scheduled/bulky delivery, redelivery |
| 15. After-sales and reverse | Delivery issue, return authorization, label, collection/drop-off, EU return node, inspection/grading, restock/rework/dispose, refund/replacement, chargeback evidence | Merchant OMS/CRM, WMS, carrier, marketplace | Local returns, cross-border return, consolidation to China, refurbishment, relabel, liquidation |
| 16. Service settlement and controls | Reconcile marketplace/carrier/3PL invoices, labor and storage charges, accessorials, claims, VAT and refunds; close period and audit exceptions | Merchant finance plus each provider's billing system | Per-order, per-unit, per-hour, per-pallet, storage, materials, exception and SLA billing |

The actual route is a graph, not one mandatory chain. A shipment can go factory → EU consumer directly; factory → partner warehouse → consumer; factory → marketplace fulfillment center → consumer; or factory → EU cross-dock → another warehouse. Each transfer is a typed hand-off with a responsible party, event, documents, service level and exception owner.

## Product and shipment service catalogue

Do not treat sales channel, fulfillment owner and warehouse operation as one field. Store them as separate dimensions:

| Dimension | Examples | Purpose |
|---|---|---|
| Sales channel | Amazon, eBay, Kaufland, OTTO, TikTok Shop, SHEIN, Temu, Cdiscount, Shopify/DTC, wholesale | Where demand was created and which order/label/data rules apply |
| Fulfillment owner | Seller/partner warehouse, marketplace fulfillment, supplier/vendor direct, postal direct injection, 3PL | Who owns inventory and performs the physical fulfillment |
| Service product | FBA inbound prep, FBA replenishment, MCF, FBC/FBE, MSF, VFlex, VC vendor flow, fast transfer, one-piece fulfillment, return processing | Commercially named service, with marketplace-specific adapter and contract |
| Warehouse operation | Receive, count, inspect, label, relabel, putaway, replenish, pick, pack, sort, load, dispatch, return-grade, rework | Executable task and measurable labor event |
| Transport service | Express parcel, economy parcel, postal packet, air, ocean LCL/FCL, rail, road, multimodal, linehaul, locker/pickup | Booking, tracking, SLA and freight-charge treatment in the transport owner system |

FBA inbound preparation and MCF are distinct: the former prepares and sends merchant stock into an Amazon fulfillment network; MCF asks marketplace fulfillment to fulfill an off-Amazon order. FBC/FBE and other marketplace-operated programs should be represented as configurable provider services, not hard-coded warehouse workflows. MSF/VFlex or similarly named programs need a provider/account-specific code mapping because names and availability can differ by marketplace, geography and contract. VC is a vendor/wholesale relationship model; it is not a generic warehouse operation. Preserve the marketplace's raw code in its adapter and map it to a versioned internal service code.

Every service definition should configure:

- allowed sales channels, destination countries and fulfillment owners;
- inventory owner and authoritative system;
- required preconditions and documents;
- required scans, label formats, carton/pallet rules and cutoffs;
- workflow stages, exception routes, SLA clock start/stop and evidence requirements;
- cost basis and invoice units, taxes, currencies and surcharge categories;
- fields allowed to cross each API boundary.

## System responsibilities

| System | Owns | Does not become owner of |
|---|---|---|
| Merchant ERP/OMS | Product and commercial order master, channel connections, order promise/routing, inventory policy, sales/refund and finance reconciliation | Partner worker attendance and the partner's detailed bin execution ledger |
| Partner WMS | Its warehouse's stock ledger, bins/LPN/cartons, inbound/outbound/returns, scan history, warehouse clients, local labels and execution exceptions | Shenyi employee master, payroll, group-wide HR or another warehouse's private data |
| TMS / carrier adapters | Transport quote/booking, carrier assignment, label/manifest, handover, tracking events, POD, freight invoice and transport exceptions | Warehouse stock truth or HR timekeeping |
| Shenyi ERP | Worker identity/permissions, attendance, shift/assignment, accepted work scope, operation code, start/finish, quantity/error/time, exception workflow, labor/service KPI and customer contract scope | Merchant customer/recipient, SKU, stock balance, order/ASN/PO, address, tracking number, customs declaration or partner's financial invoice detail |
| SOP/quality module | Versioned procedure, training acknowledgement, work instruction and quality checklist | Duplicate inventory or shipment authority |

WMS should expose versioned APIs and event webhooks so that each partner can connect its own OMS/WMS/TMS. A later TMS can be a separate service with its own credentials, transport data store, carrier adapters and permission boundary. Keep WMS as the execution owner and TMS as the transport owner. The initial WMS may offer a small carrier-label adapter for testing, but it should not turn transport documents into Shenyi ERP records.

## Shenyi ERP integration contract: work scope only

### Allowed to enter Shenyi ERP

| Field | Example | Rule |
|---|---|---|
| Worksite scope code | `WH-DE-03` | Opaque site identifier mapped to the service contract inside Shenyi ERP |
| Worker number | `EMP-1042` | Must map to an active worker at that worksite; no customer identity embedded |
| Work operation code | `pick`, `pack`, `putaway`, `count`, `return_grade` | Versioned, generic code; details live in the partner WMS |
| Event ID | Random UUID / opaque idempotency token | Cannot encode order, SKU, tracking, client or product identifiers |
| Work date and timestamps | 2026-10-25 / UTC timestamps | Needed for attendance, productivity and audit; use timezone-aware source events |
| Operational quantity | 42 units handled, 1 exception | A work measurement only; not inventory or order state |
| Duration / shift / task status | 37 minutes, shift B, completed | Only if measured and necessary for labor accounting |
| Controlled exception category | `damage_observed`, `short_pick`, `device_issue` | Closed taxonomy; free text stays in source WMS |

### Must stay in partner / merchant systems

Customer or recipient names, emails, phone numbers and addresses; merchant/client identity except an internal contract mapping already held in Shenyi ERP; marketplace order, PO, ASN, invoice or return identifiers; SKU, barcode, FNSKU, title, image, lot/batch/serial and customs commodity code; stock/book/count quantities and inventory valuation; bin/location, carton/LPN/pallet identifiers; carrier, service, tracking number, label, manifest, route, POD and freight charges; customs declarations, EORI, IOSS/VAT identifiers, declared value and origin documents; arbitrary notes, photos or attachments that may reveal any of the above.

If the operation needs evidence, the partner WMS stores it and sends only a controlled exception code plus an opaque evidence reference that cannot be resolved from Shenyi ERP alone. Do not put the evidence URL or signed download token into the worker event.

### API rules

1. Use a separate source credential and worksite scope for each partner warehouse. Revoke and rotate independently.
2. Export from a transactional outbox with stable opaque event IDs, at-least-once delivery and ERP idempotency. A retry must not create duplicate labor records.
3. Construct an explicit allowlist payload. Never serialize a full WMS operation, order, SKU or task object.
4. Validate allowed operation codes, worker/site mapping, quantities and timestamp. Reject unknown free-text fields rather than silently persisting them.
5. Do not use client code as the default owner of ERP operation types. Map the source to a contracted worksite/service scope.
6. Keep integration logs limited to response code, event ID and error category. Redact credentials, response bodies and sensitive field values.
7. On task creation from Shenyi ERP to a partner WMS, send only a work instruction: opaque task token, work category, site, priority/due window, expected labor quantity if agreed, and required skill/SOP version. The partner's own OMS/WMS joins that task to client orders and inventory locally.
8. A partner may optionally send task state (accepted/started/completed/exception) and labor measurements. Do not enable stock, customer, product or freight synchronization as a side effect of that task API.

The current WMS outbox is designed around this rule and transmits only event ID, worker, date, operation code, quantity, error quantity, duration placeholder and warehouse scope. Before production time-and-piece-rate use, replace the current `hours = 0` placeholder with an explicit, validated duration measurement (or leave duration absent); zero must not be interpreted as measured work time.

## OMS design: configurable orchestration, not a giant fixed workflow

Model an order lifecycle as a state machine with capability gates. A route profile selects the necessary stages; it does not force every order through every service.

| Capability module | Main control points |
|---|---|
| Channel intake | Webhook/polling, signature verification, deduplication, raw payload retention in the merchant connector only, normalized order and cancellation events |
| Order validation | Payment/fraud/hold status, destination/service eligibility, product restrictions, address validation by the merchant/provider, cutoff and promised date |
| Allocation | Warehouse/marketplace/parcel-direct node, inventory reservation, split/merge, backorder, safety stock and priority rules |
| Fulfillment choice | Partner warehouse, FBA/FBC/FBE/other marketplace service, MCF/off-channel request, vendor-direct or direct ship |
| Work release | Idempotent task to WMS with minimal instruction; acceptance, workload/skill match, due window and queue visibility |
| Shipping handoff | TMS/carrier owns rate shop, booking, labels, manifest and tracking; OMS receives only the fulfillment status it needs |
| Customer outcome | Shipped/delivered/failed/return/refund state from channel/carrier adapter with reconciled event chronology |
| Settlement | Channel fees, carrier invoices, warehouse service fee and refund reconciliation in the responsible finance system |

Keep connector behavior behind provider adapters with documented capabilities: order pull/push, cancellation, split shipment, fulfillment request, label purchase, tracking upload, status callbacks, retry window, idempotency key and rate limits. A platform label being generated does not prove handover or shipment; represent `label_created`, `manifested`, `carrier_accepted`, `in_transit`, `delivered` and exception statuses separately.

## WMS design: specialized execution backbone

Keep the common ledger and audit trail stable; enable workflow profiles per partner, warehouse, client contract and service code.

| Area | Core behavior | Profile switches |
|---|---|---|
| Inbound | Appointment/arrival, unload, blind or expected receipt, quantity/condition check, discrepancy hold, LPN/carton capture, putaway | ASN required, scan level, sampling, photo evidence, cross-dock, bonded/marketplace label |
| Storage | Zone/bin type, capacity, SKU compatibility, fixed/floating slotting, reserve versus pick face, lot/serial/expiry attributes | FIFO/FEFO/lot policy, hazmat/temperature/oversize constraints |
| Replenishment | Min/max or demand-driven reserve-to-pick movement, path and task assignment | Cutoff, urgency, batch size, replenishment tolerance |
| Picking | Wave, batch, cluster, discrete or zone pick; shortest safe path; scan confirmation and shortage | Order cutoff, service priority, tote/carton separation, marketplace compliance |
| Packing and dispatch | Verification, carton choice, dunnage/inserts, weight/dimension, label/manifest, sort and load scan | Carrier/service mapping, label template/printer, dangerous goods, multi-parcel |
| Inventory control | Blind cycle count, recount, evidence, supervisor approval, flow-pool review and explicit submission | ABC frequency, tolerance, approval roles and freeze rules |
| Returns | Authorization/arrival, identity check in partner system, condition grade, quarantine/restock/rework/disposal, return-to-merchant | Marketplace returns, local EU returns, consolidation and refund evidence |
| Yard and dock | Appointment, vehicle/driver check-in, dock assignment, bay occupancy, load/unload start/end, seal, dispatch | Yard capacity, detention, carrier/vehicle fields, access rules |
| Value-added work | Kitting, relabel/repack, inserts, bundle, photos/QC, labor and material capture | SOP, scan evidence, billable unit and quality sample |
| Printing | Item/location/carton/pallet/shipping labels; versioned templates and print history | ZPL/PDF, A4/thermal, language, DPI, marketplace/carrier fields |
| Billing handoff | Warehouse-side billable activity codes and measured units; draft, review and issue under partner contract | Per unit/hour/order/pallet/storage/material/surcharge, currency and tax treatment |

Stock truth must be changed only by a committed WMS ledger event. A count observation is not an adjustment. Variance stays in the flow pool until review and explicit submission; the partner's customer book balance does not move before submission. ERP receives only the worker's count-work event, never the count result or inventory delta.

## TMS boundary and future module

Build TMS as a separate bounded service when transport operations need first-class ownership. It can include:

- carrier/service/rate cards, contracts, postcode/zone tables, surcharges and eligibility;
- pickup/delivery appointments, dock and vehicle slotting, tender/accept/reject, load plan and route manifest;
- carrier label purchase/void/reprint, document and customs data exchange in the transport owner's scope;
- tracking normalization, milestone SLA, missing-scan alerts, exception/claim workflow and proof of delivery;
- freight accrual, invoice match, dimensional-weight comparison, accessorial audit and cost allocation;
- return labels, reverse pickup, locker/pickup-point services and delivery preferences.

TMS should return to OMS only the order-facing state needed to inform the customer or marketplace. It should return to WMS only the warehouse handover instruction/status needed to run dispatch or returns. It should return to Shenyi ERP only warehouse worker events and service-scope metrics. Carrier credentials, recipient addresses, tracking, labels and freight bills do not cross into Shenyi ERP.

## Europe-specific compliance gates

These are workflow gates and evidence ownership fields, not legal advice or a substitute for merchant/broker review.

- **Customs identity and security:** determine who is exporter, importer, declarant and carrier; store EORI/representation responsibility in the customs owner system. The Commission says EORI is mandatory for customs operations and ICS2 requires relevant economic operators to connect; ICS2 is fully operational for all modes, including road and rail, from 1 September 2025. (Official sources: [EORI](https://taxation-customs.ec.europa.eu/customs/customs-procedures-import-and-export/customs-operations/economic-operators-registration-and-identification-number-eori_en), [ICS2](https://taxation-customs.ec.europa.eu/customs/customs-security/import-control-system-2_en)).
- **Customs value and duty:** make duty computation versioned by effective date, commodity code, origin, customs value and regime. Do not encode the former low-value duty relief as a permanent rule: from 1 July 2026, the EU applies a temporary €3 duty per item to qualifying consignments up to €150 through 1 July 2028, subject to the legal scope and current guidance. ([Commission guidance, updated 20 July 2026](https://taxation-customs.ec.europa.eu/news/guidance-and-legal-text-temporary-flat-fee-low-value-imports-which-will-apply-until-1-july-2028-2026-06-08_en)).
- **VAT:** route eligibility through the seller/importer tax setup; distinguish import VAT, IOSS, Union/non-Union OSS and local registrations. OSS/IOSS data and declarations belong in merchant tax/finance or the appointed intermediary system, not worker ERP. ([Commission VAT e-commerce report](https://taxation-customs.ec.europa.eu/news/eu-vat-rules-e-commerce-five-years-more-eur125-billion-vat-revenue-2026-09-03_en)).
- **Product safety:** enforce a release checklist for applicable GPSR and product-specific legislation, responsible economic operator, traceability, warnings/instructions and online offer information. The GPSR applies to products offered to EU consumers, subject to product-specific rules and exclusions. ([EUR-Lex GPSR summary](https://eur-lex.europa.eu/EN/legal-content/summary/general-product-safety-regulation-2023.html)).
- **Packaging:** capture packaging material/weight and producer responsibility by destination in merchant compliance records. PPWR applies from 12 August 2026; make requirements effective-dated and country/product aware rather than assuming one static label rule. ([Commission PPWR update](https://environment.ec.europa.eu/news/new-eu-rules-packaging-enter-application-2026-08-11_en)).
- **Additional controls:** add conditional profiles for CE/conformity, batteries, WEEE, textiles, food/contact materials, cosmetics, toys, chemicals, dangerous goods, sanctions and export controls only when product/service scope requires them. Each profile should identify the responsible party, required evidence, country, validity period and hold/release decision.

## Implementation order

1. Freeze and test the WMS → Shenyi ERP allowlist before building additional connectors.
2. Version the shared vocabulary: worksite, service scope, operation code, exception taxonomy, task token and event ID.
3. Add partner API contracts for task issue, task state and operation event; validate field allowlists at both ends.
4. Finish WMS profiles that support the current labor contracts: inbound, putaway/replenishment, pick/pack/ship, count flow pool, returns, value-added work and yard/dock.
5. Add OMS channel adapters and fulfillment profiles per provider capability, including cancellation and split/multi-parcel handling.
6. Add a separate TMS service once there is a named transport owner and carrier-account scope; never make carrier tracking a prerequisite for worker ERP reporting.
7. Add finance reconciliation in the system that owns the commercial invoice. Provide Shenyi ERP only its own labor/service charge units and contract rates.
8. Add dashboards with role-specific views: worker and supervisor work queue, warehouse execution, merchant order/inventory view, transport control tower, Shenyi workforce and service KPI. Shenyi HR should not see detailed terminal scan trails by default.

## Acceptance checks

- An ERP event can be traced to a worker, worksite, generic operation and time/quantity measurement, and can be replayed without duplication.
- Export payload schema rejects SKU, customer, order, inventory, location, address, carrier, tracking, customs and arbitrary-note fields.
- A partner WMS can run inbound through dispatch and returns without exposing its client or item master to Shenyi ERP.
- A single partner warehouse can enable only the required services; a marketplace order routed to marketplace fulfillment cannot accidentally enter the partner's pick wave.
- A count variance stays pending until approved and submitted; ERP sees count labor but not the observed count or resulting stock adjustment.
- Every transport and customs status has a named owning system and owner; `label_created` is distinct from carrier acceptance and delivery.
- VAT, customs, product-safety and packaging checks are effective-dated and block release when required evidence is missing or expired.

