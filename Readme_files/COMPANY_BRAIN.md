# Company Brain — Problem Statement

Knovera / Orflax Stockflow. 30 Aug 2026.

This is the missing layer between the ERP and reliable AI automation. It is not a feature list and not an implementation plan.

## One sentence

Stockflow already records **what happened**. The company still runs because people remember **how we decide**. A company brain is the living map of that know-how, kept current, compiled into skills an agent can execute against Stockflow without inventing a second ledger.

## Why this exists

Tom Blomfield’s claim: models stopped being the blocker; **domain knowledge** is. Every company has critical know-how in heads, old threads, tickets, and databases. Humans vaguely remember where it lives. Agents cannot.

A company brain is not search and not a chatbot over documents. It is a map of how the company works — how a pricing exception is decided, how a gate override is handled, how an incident is answered — turned into an **executable skill file**. That is the layer between raw company data and automation that is safe and consistent.

Orflax is a concrete instance of that problem, with a working book of record.

## What Stockflow is (verified)

Factory accounting + inventory. Django monolith, Postgres on the factory box, Aurora for DR only. UI name **Knovera**. Handoff: [CONTEXT.md](CONTEXT.md). Product rules: [SPEC.md](SPEC.md). Modules: [FEATURES.md](FEATURES.md).

Built and in-repo: parties (immutable `CUST…` / `SUP…` codes), products / BOM / customised SKUs, purchases, production batches, dispatch (slip ≠ bill, gate QR, idempotent stock-out), sales vouchers (fetch-from-slip or stub slip), FY bill numbers, rate engine, raw-material price book, booking overlay, party vouchers, reports, user grants, 2FA, notifications, backup health, bulk e-invoice JSON.

Still open: RS-232 scale agent at the station, live GSTZen IRN, warehouse pilot, production polish from live use.

**Stockflow is the book of record. It is not the company brain.**

## The problem

The plant works because a clerk knows:

- this customer is last-billed, that one is rate-sheet, that one is a handshake;
- over-dispatch is allowed and reported, not blocked — except when the owner would shout;
- a party with a non-zero ledger or ungated slip must not be deleted (`Party.delete_blockers`, “voice rule” in `core/models.py`);
- saving a bill writes product-scope rate inputs back so the next bill inherits them (`core/rate_engine.py`);
- cost/margin **warns** on a loss sale and **does not block**;
- gate scan is lookup-then-confirm; typing a slip number is a fallback, not the norm.

None of that is a skill an agent can load. Some of it is Python. Some is a row. Some is a docstring. Most of the exceptions are still in a person.

If we do nothing: Stockflow keeps being a good ERP. AI on top of it will either refuse to act (useless) or act from generic accounting folklore (dangerous: wrong GST split, invented credit note, silent below-cost bill, double gate).

## Knowledge inventory

| Area | Encoded today | Still in heads |
| --- | --- | --- |
| Production | Batch → 10-unit PRINT → remainder; machine vs `manual` tag | When to skip the scale; what a remainder looks like; which station is lying |
| Dispatch / gate | Slip ≠ bill; QR then confirm; idempotent; negative stock allowed | When over-dispatch is OK; trusted vehicles; who may type a slip no |
| Billing / rates | Last-billed > `sale_rate`; rate engine; product-scope write-back on save | Handshake discounts; copper/PVC exception days; formula vs list customers |
| Parties | Immutable codes; delete iff ledger 0 and no ungated slips | Credit days vs real stop-ship; GSTIN quirks; dual customer/supplier treatment |
| Stock / BOM | Append-only ledger; BOM consume on entry; `available = on_hand − reserved` | Why a BOM drifted; adjust vs re-weigh; which SKU is that customer’s cut |
| Money | Receipts/payments against bills; loss sales warn, not block | When to take a loss; who may waive CD%; how refunds actually happen |
| GST / e-invoice | CGST+SGST vs IGST by state; bulk NIC JSON; GSTZen not wired | Portal rejects; HSN fights; IRN failure on an already-gated slip |
| Access / ops | Per-user grants; Owner 2FA; ntfy + bell; backup red after 36h | Night gate cover; when to ignore low-stock; restore playbook in practice |

### Where it lives

| Source | Example | Agent-ready? |
| --- | --- | --- |
| Python + tests | `Dispatch.gate_scan`, `Party.delete_blockers`, rate eval order | Buried in functions. Must be compiled into skills. |
| Postgres | Rate Card globals, `ProductRateValue`, last `BillLine` per party | Queryable, not explained. Why the rate is 743.74 is missing. |
| `Readme_files/` | SPEC two jobs; FEATURES locked decisions | Static. Drifts. Not executable. |
| Comments | `Voice rule: delete only when ledger is clear` | One owner sentence, half-encoded. |
| People | Clerk, gate phone, owner’s old Excel | The blocker. |

## What the brain is (for this company)

1. **Ingest** — Stockflow models and APIs, `Readme_files/`, voice rules already in code, and the exceptions people still carry (later: WhatsApp / email / portal rejects).
2. **Structure** — a living map of procedures, not a document dump. “How refunds get handled” / “how pricing exceptions are decided” / “how gate and bill disagree.”
3. **Keep current** — the product already has a primitive: save a bill → product-scope rate inputs become the new default. The brain must do the analogue for exceptions: when practice changes, the skill changes.
4. **Compile** — executable skills that call **existing** surfaces (`POST /api/gate/scan/`, `POST /rate/eval/`, `GET /bills/party-rates/<party_id>/`, bill fetch-from-slip). No parallel stock, bill, or party table.

## What it is not

- RAG over `Readme_files/`. Docs already describe the happy path.
- A dashboard copilot (“ask your inventory”). Facts are already on screen.
- A second ERP. Brain never becomes book of record.
- A rewrite of the rate engine, gate, or ledger. Those stay in Stockflow.

## First wedge

**Rate-and-exception skill.** Most money, most tacit, already half-encoded in `core/rate_engine.py` + last-billed defaults + `core/costing.py` loss hint.

Do not start with a plant-wide agent, e-invoice IRN, or scale hardware. Those are Stockflow delivery, not brain.

### Done when

1. Given party + product, an agent cites the same default rate path as `GET /bills/party-rates/` then rate engine, then `sale_rate` — and names which won.
2. Given a below-cost quote, the agent warns and does not silently save. Matches today’s hint: warn, do not block, unless a **named** exception skill says otherwise.
3. A spoken owner rule (“never delete party with open slips”) exists as a skill with a test, not only a docstring on `Party.delete_blockers`.
4. No new stock or bill table.

## Why now

The ERP is built enough to compile against. Warehouse pilot and live GSTZen are still ahead. That is the window to capture how the office actually bills and gates before the only copy is one person’s head.

Every company will need this layer. Orflax already has the rare input: a real operational system, not a wiki.
