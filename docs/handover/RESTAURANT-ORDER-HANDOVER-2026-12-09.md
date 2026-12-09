# Restaurant-order workstream — audited status & handover

**Audit date:** 2026-12-09 (~20:40 UTC) · **Method:** every claim below was re-measured against
live services and fresh clones at the recorded SHAs. Prior in-repo docs were treated as claims,
not evidence — where they disagree with the measurement, the disagreement is reported (§7).

**Frozen identities** (read from `api.github.com` on 2026-12-09; all four repos are PUBLIC):

| repo | default branch | HEAD SHA | pushed |
|---|---|---|---|
| `cvm-services/contextvm-services` | `main` | `33d678a9f9b8ed99685c5230407fabd8c99c557c` | 2026-11-08T13:59:11Z |
| `cvm-services/cvm-orders` | `main` | `e17deb8488b5f0d03c3f086c80cc8a15f39cf6db` | 2026-11-08T13:55:34Z |
| `cvm-services/cvm-registry` | `main` | `abad285fd3f7623f7f3033aaec516b5df9a0691f` | 2026-11-08T13:55:26Z |
| `cvm-services/cvm-service-kit` | `main` | `b3b49f631afffbaa12254f7e13a34fa10a574eb2` | 2026-10-30T02:38:55Z |

Every `file:line` citation below is against those SHAs. Test runs were executed in separate
fresh clones of the same SHAs (citation clone untouched, harness clone runnable).

---

## 0. Verdict in one screen

| layer | state on 2026-12-09 | evidence |
|---|---|---|
| Venue menu catalog in git | **works** — 7 venue records, 791 items, hash-anchored | `deno task anchors` → `CHECK OK venues/anchors.json venues=7 items=791 menu_sha256=ad797133fb31` |
| Venue CVM server (MCP over Nostr) | **works** — 5 tools, 225 tests green | `deno task test` → `ok \| 225 passed \| 0 failed \| 1 ignored`; tools at `services/restaurant-cvm/server.ts:483,499,514,535,550` |
| Ring-signature (LSAG) trust gate | **built, tested, NOT WIRED** — zero call sites outside its own directory, and **zero CI coverage** | §3, §3b |
| Order service (pricing + state machine) | **works** — 258 tests, 84% line coverage | `deno task test` → `ok \| 258 passed (2 steps) \| 0 failed \| 6 ignored` |
| Order service **invoice rail** | **DOWN** — every invoice request 502s, reproducibly | `GET /api/orders/:id/invoice` → `502 {"reason":"rail_error","error":"LNURL receiver returned HTTP 502"}` (3/3 over ~10 min) |
| Facilitator console | **DOWN** — same upstream | `GET /console/` → 302 → `/lnurlp/facilitator` → 502 |
| Customer PWA (both generations) | **serving** | `/order/` 200 (1851 B), `/order-next/` 200, `/order-next-api/health` → `{"ok":true,"menu_items":1975,"margin_pct":10}` |
| Discovery dashboard | **serving, silently under-reporting** | `cvm.orangesync.tech/catalog.json` fresh (2026-12-09T19:21:59Z) but `services_kept: 1` of 4 replayable (§5) |
| Real paid end-to-end order | **achieved 2026-10-30**, then the rail path regressed | `docs/CHECKLIST-live-smoke.md:29-38` records two card charges of $2.22, treasury unchanged, venue ref `4`, order `o_026f787e026f` |

**One sentence:** the product's hard parts (menu integrity, server-side pricing, exactly-once
settlement, ring gate crypto) are built and tested; what is broken right now is one network
dependency — the LNURLP receiver on the facilitator host — and what is unfinished is the wiring
between the ring gate and both money paths.

---

## 1. What the system is (as built, not as planned)

```
customer (PWA)              facilitator host (x280)          venue
/order-next/  ──POST /orders──▶  customer-lnurlp :8793
   │                              │  prices from 1975-item menu
   │◀── BOLT11 invoice ───────────┘
   │  (via cvm-orders /api/* → LNURLP receiver on the facilitator host)
   │
   └── pays sats ──▶ treasury ──▶ assisted browser checkout (noVNC)
                                    card form → human captcha → phone
                                    → venue confirmation → venue_ref
```

Two generations of customer app coexist on the same host and are **not** the same stack:

| app | path | backend | catalog |
|---|---|---|---|
| gen-1 | `/order/` | `cvm-orders` at `127.0.0.1:8788` via `handle_path /api/*` | live `menu.json`, **17 venues** |
| gen-2 | `/order-next/` | `customer-lnurlp` on x280 over the FIPS mesh, `:8793`, prefix-stripped to `/order-next-api/*` | **18 venues / 1975 items** |

Routing is declared in `cvm-registry/deploy/caddy-vhost-cvm-pwa.caddy:56-95` (gen-1 `/api/*`,
`/lnurlp/*`, `/venue/view/*`, and gen-2 `/order-next-api/*`). Both apps are live; only gen-2 is
named as "the current customer app" by `docs/RUNBOOK-live-smoke.md:57`.

---

## 2. Money path — what is actually enforced

Server-side pricing is real and load-bearing: `POST /api/orders` with one 7.90 EUR item returned
`{"state":"awaiting_payment","subtotal":7900,"fee":1659,"total":9559}` — i.e. 1000 sats/EUR and a
**21%** fee, exactly `FEE_BASIS_POINTS = 2100` at `cvm-orders/src/catalog.ts:32-33`.

Structural guarantees (each has a test; not re-derived from prose):

- prices are never taken from the client — `src/catalog.ts:347` reads only `venue_slug` from the
  body and re-prices every line from the committed catalog;
- the order is born `awaiting_payment`, `paid` is reachable only through a rail-verified
  settlement claim;
- one payment request settles at most one order, forever (second order presenting the same quote →
  `settlement_proof_reused`, 409);
- a sweeper reconciles `awaiting_payment` orders with a live invoice so a closed tab cannot strand
  a paid invoice;
- unsupportable venues are refused **before an order exists**, with a dedicated reason
  (`venue_not_supportable`, `src/catalog.ts:363`) — measured live for 3 venues (§4).

### 2b. The blocker, measured

```
POST /api/orders                                  → 201 awaiting_payment   (works)
GET  /api/orders/<id>/invoice                     → 502 rail_error         (fails, 3/3)
GET  /lnurlp/facilitator                          → 502                    (fails)
GET  /.well-known/lnurlp/<name>                   → 502                    (fails)
GET  /console/                                    → 302 → /lnurlp/... → 502
```

The 502 body from the order service is `LNURL receiver returned HTTP 502` — the order service is
alive and correctly reporting that its **upstream invoice receiver** is unreachable. The Caddy
vhost routes `/lnurlp/*` and `/.well-known/lnurlp/*` to a fixed IPv6 upstream on the facilitator
host (`caddy-vhost-cvm-pwa.caddy:63-74`), and that host did not answer from this auditing machine
(SSH `:22` timed out).

**Consequence:** no order can be paid right now. Pricing, state machine, discovery, and both
customer front-ends are unaffected. This is a single-host availability fault, not a design defect —
and `docs/RUNBOOK-live-smoke.md:183+` already tabulates the failure modes for exactly this class.

---

## 3. Ring signatures — the honest state (this group's question)

### 3a. What exists

A complete LSAG implementation on secp256k1 with a fail-closed verification policy, all in
`services/restaurant-cvm/trust/` (756 Python LOC):

| file | role |
|---|---|
| `lsag.py` (156 LOC) | linkable ring signature; `r_i` multiplies generators, `c_i` multiplies pubkeys |
| `prover.py` (123 LOC) | builds the order-bound proof; canonical `_FIELD_ORDER` |
| `gate.py` (277 LOC) | the ordered policy, 12 stable reason strings, key-image seen-set |
| `trustset.py` (51 LOC) | pinned-set freshness + content hash |
| `policy.json` | `k_min: 4`, `expiry_s: 3600`, `seen_scope: order`, `required: true` |

The two rules that make it sound, both present in code:

- **ring ⊆ pinned set**, never "contains a trusted key" — `gate.py:145-156`, and the RED test
  `test_non_member_attack_must_fail` refuses the scraped-key ring;
- **the verifier rebuilds the bound message from its OWN order** and compares field-by-field
  *before* the signature check — `gate.py:99-116`, so a replayed or re-labelled proof answers
  `order-mismatch`.

Key-image semantics are per-order (`seen_scope: order`), and the seen-set runs last so a rejected
proof never burns a key image (module docstring `gate.py:12-18`; state at `gate.py:57-69`).

The governing decision is **ADR-0001 D12** (`docs/adr/0001-discovery-and-trust.md:193`): the ring
proof is **MANDATORY in v1**, uniformity chosen deliberately to remove the downgrade path, with
`anon_set_size` as a first-class published field and 1:1 mode required to be *labelled, never
silent*.

### 3b. What is NOT done — three verified gaps

**Gap 1 — the ring gate has no call site anywhere on a live path.**
`grep -rn 'OrderGate|verify_order_proof'` across the repo returns hits **only** inside
`services/restaurant-cvm/trust/` itself. The venue server's `order` tool
(`server.ts:550`, `required: ["venue_slug","items","fulfilment","when"]`, `additionalProperties:
false` at `server.ts:623`) accepts **no** `proof`, `ring`, or `set_hash` field. A client physically
cannot submit a ring proof to the served tool today.

**Gap 2 — the sats-paid money path has no ring concept at all.**
`cvm-orders` parses exactly `venue_slug`, `items`, `fulfilment`, `inputs`
(`src/catalog.ts:344-366`; full body-field set confirmed by grep). Neither the order service nor the
gen-2 `customer-lnurlp` service imports the trust module. So the path where money actually moves is
**less** ring-aware than the announcement path that never does.

**Gap 3 — the gate has zero CI coverage, and its tests are not hermetic.**
CI is `.ngit/act/workflows/ci.yml`; it runs `deno task check`, `deno task test`, `deno task anchors`,
`deno task venues:check`, plus a `bun` lane. **No workflow runs `pytest`** (verified: the only
`pytest` mentions in the repo are in `docs/plans/S5a-…md:130`). Running the gate's own suite from a
clean clone fails at collection:

```
FileNotFoundError: services/restaurant-cvm/trust/tests/keys.local.json
```

`keys.local.json` is gitignored by design (`.gitignore:11`). The generator that creates it,
`tests/gen_keys.py`, **also rewrites the committed public artifacts** — after running it,
`git status` shows `M trust/policy.json` and `M trust/sets/burger-vendors-berlin.json` (the
`verifier_id` and the set hash both change). After generation: `17 passed`. So the ring gate's
evidence today is: *green, but only on a machine where the committed set has been regenerated, and
never in CI.*

Note the ADR's own soundness floor vs the shipped demo set: `k_min: 4` in `policy.json`, and the
committed set carries **8** members — the ADR's production floor is 16 (`0001-…:143-146`). The
demo set is honestly labelled a demonstration, not an anonymity claim.

### 3c. The shortest honest path to "mandatory" being true

1. Make the gate runnable and gated in CI: a job that generates demo keys in a temp dir, points
   `policy.json`/set paths at the temp copies, runs `pytest`, and asserts the committed artifacts
   are unchanged afterwards (`git diff --exit-code`). Without that, "17 passed" is a local ritual.
2. Add `proof` to the served `order` tool schema (and to `cvm-orders`' `POST /orders`), then make
   the gate's `required: true` actually refuse an unproven call. This is the change that turns
   ADR-0001 D12 from an assertion into behaviour — and it is a schema + refusal change, not a
   cryptography change.
3. Publish `anon_set_size` alongside the order result, and render the 1:1 warning in the client
   (D12 requires both counterparties be warned; "a warning that exists only in a log is not a
   warning").
4. Decide, explicitly, whether the ring belongs on the *announcement* path (provider membership) or
   the *order* path (customer accountability) — or both. The code is shaped for the order path
   (`_MESSAGE_DOMAIN = b"restaurant-cvm/order/v1"`), while D12's prose is about provider claims.
   That mismatch is the single most important design question for a new contributor.

---

## 4. Catalog ↔ orderable-set gap (measured, not inferred)

The shipped gen-1 PWA offers every venue in the live `menu.json` (**17** venues). The order service
knows **7** (`cvm-orders/config/venues.json`). Probing `POST /api/orders` per live venue:

| result | count | venues |
|---|---|---|
| priced (reached pricing) | 3 | `doppelt-kaese-berlin`, `ristorante-matera-berlin`, `three-buddies-berlin` |
| `venue_not_supportable` | 3 | `chandi-berlin`, `la-mama-berlin`, `pizza-e-pasta-ruedesheimerplatz` |
| `unknown_venue` | **11** | the remaining catalog-only captures (`44pizza…`, `agni…`, `bb-paparazzi…`, `berlin-burrito…`, `com-a-sushi…`, `dalmacija…`, `dokmai…`, `lex-sushi…`, `papa-no…`, `pho-more…`, `sweet-jamaica…`) |

Two distinct causes:

- **11 of 17 venues are catalog-only records.** The deployed `menu.json` carries a
  `_catalog_sources` block whose `public_foodamigos` group (count 14) is annotated
  *"Catalog-only records use public storefront APIs; checkout remains unverified."* They are
  deliberately *not* orderable; presenting them as orderable is the failure mode
  `docs/venue-supportability.md` exists to prevent. **No generator for `_catalog_sources` exists in
  any of the four cloned repos** (grep across all four returns zero hits) — so that provenance block
  is produced by an out-of-repo step that nobody has committed.
- **The deployed `menu.json` matches no commit in `cvm-registry`.** Its sha256 is `22aaf827…`;
  sha256 of every historical blob of `site/menu.json` was computed — HEAD (`abad285`) is
  `c0c0b14e…`, and the only match for the order service's pinned
  `source_sha256 = db89b8fe…` is commit `3e9d34f` ("menu: recapture all 6 venues"). So the
  **order service is pinned three commits behind**, and the **live file is ahead of the repo by an
  uncommitted enrichment pass** (the same pass that adds `location` and the 11 catalog-only venues).
  Both halves of that drift explain why pricing works for some venues and not others.

Also worth flagging for the front-end: the gen-1 PWA displays a **facilitator fee of 8%**
(`site/order/app.js:204`) while the server charges **21%** (`catalog.ts:32-33`). Once an order
exists the UI shows the server's `total` (`app.js:195-197`), so the charge is correct — but the
pre-order basket estimate understates the total by 13 percentage points. And `app.js:131` renders a
hard-coded `⚡ 45 210 sats` wallet chip with no balance fetch behind it.

---

## 5. Discovery dashboard — serving, but structurally under-reporting

`https://cvm.orangesync.tech/catalog.json` (200) reports:

```
generated_at_iso: 2026-12-09T19:21:59Z     (fresh; policy fresh_ttl 900 s, max 21600 s)
counts: raw_events 500, after_dedupe 2, kept 2, services_kept 1
relay_status: damus  ok=false "websocket error"
              relay2 ok=true  500 events
```

Two independent defects, both reproduced:

**(a) The announcement query is not kind-scoped, so zap receipts crowd the window out.**
`collector/collect.ts:119-124` issues **one** REQ carrying service kinds, review kind, zap-receipt
kind and attestation kind together, with `limit: 2000` (`collect.ts:84`). Relay-side caps truncate
that to ~500 newest events per relay, and relay2 currently carries ~483-500 kind-9735 zap receipts,
which dominates the window. Measured:

| feed | service-kind events seen | kept | services |
|---|---|---|---|
| collector online (damus + relay2) | 14 | 2 | **1** |
| collector online (relay2 only) | 2 | 2 | 1 |
| replay of a raw `nak req` of kinds 11316-11320 from relay2 (36 events) | 36 | 8 | **4** |

Same relay, same allowlist, same code: the live collector sees 14 announcement events where a
direct relay read sees 36. The fix is cheap — one REQ per kind family, or service kinds with their
own higher limit, with zaps fetched separately.

**(b) The allowlist does not contain the venue keys that matter.**
`curators.json` lists **5** npubs (`curators.json:17,23,29,35,39`). Of the 10 `(pubkey, d)` venue
announcements live on relay2, **4 are allowlisted** — `nosms`, `cvm-lambda-01`,
`doppelt-kaese-berlin`, `pizza-e-pasta-ruedesheimerplatz`. The food-order workstream's own venues
(**chandi**, **doreedos-steakhaus**, **la-mama**, **three-buddies**, **ristorante-matera**) announce
under keys that are **not** listed, so the dashboard cannot render them by design. That is why a
live catalog reading `services_kept: 1` is *correct behaviour* given the allowlist — and why the
public dashboard currently shows one compute service and no restaurants.

---

## 6. Test evidence (exact commands, exact results)

Run in fresh clones at the SHAs in the header. Citation clones were left untouched
(`git status --porcelain` empty before and after).

| repo | command | result |
|---|---|---|
| contextvm-services | `deno task test` | `ok \| 225 passed \| 0 failed \| 1 ignored (4s)` |
| contextvm-services | `bun test <14 files importing bun:test>` | `210 pass, 0 fail, 391 expect() calls` |
| contextvm-services | `deno task anchors` | `CHECK OK venues=7 items=791 menu_sha256=ad797133fb31` |
| contextvm-services | `python3 -m pytest services/restaurant-cvm/trust/tests` | 17 passed **after** key generation (see §3b gap 3) |
| cvm-orders | `deno task test` | `ok \| 258 passed (2 steps) \| 0 failed \| 6 ignored (14s)`; coverage `All files 84.0% / 96.2% / 87.8%` |
| cvm-registry | `deno test --allow-read --allow-net --allow-env tests/` | `ok \| 224 passed \| 0 failed (7s)` |
| cvm-service-kit | `deno install` then `deno task test` | `ok \| 29 passed \| 0 failed (293ms)` — needs `deno install` first, `nostr-tools/relay` will not resolve otherwise |

GitHub Actions: only `cvm-orders` has workflow runs (12 total; last on `main` 2026-11-08 success).
The other three repos have **zero** Actions runs — their CI is ngit-native (`.ngit/act/workflows/ci.yml`)
and does not surface as a GitHub check.

**Not tested / not verified (stated so nobody inherits an assumption):** the x280 services could not
be reached from the auditing machine (FIPS-mesh only), so the deployed gen-2 code was verified only
through its public health and venues endpoints — not by reading the deployed tree. The Caddy config
was read from the repo, not from the running edge.

---

## 7. Prior docs that this audit contradicts

These are in the public repo today and will mislead the next reader:

| doc claim | measurement |
|---|---|
| `REPORT.md:105` — "PR #38 and PR #40 are both **unmerged**, so the served/anchored `venues/` set on main is still 5" | both merged **2026-10-11T23:49:27Z / 23:50:59Z**; `anchors` now reports **7 venues / 791 items** |
| `REPORT.md:100-104` — Three Buddies is "**Not served.** … nothing is announced for it" | kind-11316 `d=three-buddies-berlin` is live on `wss://relay2.orangesync.tech` under `npub1cdykh…`, created 2026-10-11T23:41Z |
| `docs/plans/PLAN-0005-orderable-venues.md:14` — "`services/restaurant-cvm/` contains only the ring-signature trust module … There is **no server, no MCP wiring, no tool handler**" | `server.ts` serves **5** tools (483/499/514/535/550) and passes 225 tests |
| `docs/INDEX.md:81` — "venue CVM servers (**6**)" | `venues/` on `main` holds **7** venue records |
| `cvm-service-kit/README.md:10` — "Payments (CEP-8) and the ring gate are still to come" | correct for the kit; the *gate itself* lives in `contextvm-services` and is complete (but unwired, §3b) |

Everything else checked out: the deployment map in `docs/INDEX.md:76-84` matches measured routing,
and the fee decision (21%) matches the code and a live priced order.

---

## 8. Ranked remaining blockers

1. **Facilitator-host LNURLP receiver unreachable → every invoice 502s → no order can be paid.**
   Single host, one upstream block in the Caddy vhost. Restoring it re-enables the whole paid flow;
   nothing else needs to change. (`§2b`)
2. **Ring gate unwired on both money paths** while ADR-0001 D12 declares it mandatory. Schema +
   refusal change, per §3c. This is the group's real deliverable.
3. **Ring gate not in CI and not hermetic** (§3b gap 3). Without this, gap 2's fix would ship
   unverifiable.
4. **Discovery collector truncates announcements because the REQ is not kind-scoped** (§5a). The
   dashboard currently advertises 1 of 4 renderable services.
5. **Five food-order venue keys missing from `curators.json`** (§5b) — a curation decision, not a
   code change, and it is what makes the restaurants invisible on the public map.
6. **`cvm-orders` catalog pinned to a stale `menu.json`** (`db89b8fe` vs live `22aaf827`), so 11 live
   catalog venues refuse as `unknown_venue` (§4).
7. **Gen-1 PWA shows 8% fee, server charges 21%**; plus a hard-coded wallet balance (§4).
8. **Four stale documents** (§7) — cheap to fix and disproportionately damaging while public.

---

## 9. Reproduce this audit

```bash
# identity
curl -s https://api.github.com/repos/cvm-services/contextvm-services | jq '.private,.pushed_at'
git clone https://github.com/cvm-services/contextvm-services && cd contextvm-services
git rev-parse HEAD        # expect 33d678a9f9b8ed99685c5230407fabd8c99c557c

# suites
deno task test && deno task anchors
bun test $(grep -rl 'from "bun:test"' --include='*.ts' services | grep -v node_modules)

# ring gate (note: generates keys, REWRITES the committed set — run in a throwaway clone)
python3 services/restaurant-cvm/trust/tests/gen_keys.py
python3 -m pytest services/restaurant-cvm/trust/tests -q
git diff --stat   # policy.json + sets/burger-vendors-berlin.json change: the finding in §3b

# live surfaces
curl -s  https://cvm-pwa.orangesync.tech/order-next-api/health
curl -s  https://cvm.orangesync.tech/catalog.json | jq '.counts,.collector.relay_status'
curl -s -X POST -H 'content-type: application/json' \
  -d '{"venue_slug":"doppelt-kaese-berlin","items":[{"sku":"331226","qty":1}],"fulfilment":"pickup","inputs":{}}' \
  https://cvm-pwa.orangesync.tech/api/orders        # 201, prices 7900+1659
curl -s -o /dev/null -w '%{http_code}\n' \
  https://cvm-pwa.orangesync.tech/api/orders/<id>/invoice   # 502 — the blocker

# the announcement-window defect
nak req -k 11316 -k 11317 wss://relay2.orangesync.tech | grep -c kind   # 36 events exist
# vs. collector run: services_kept: 1
```

---

## 10. One-paragraph chronology

Venue records and the CVM server were built and anchored in October 2026 (`anchors 7/791`), with the
LSAG ring gate landing as PR #5 as a standalone, well-tested module against ADR-0001's mandatory-ring
decision. Order pricing, exactly-once settlement and the sweeper were built in `cvm-orders` (258
tests, 84% coverage) and a **real** paid order was executed on 2026-10-30 — two $2.22 card charges,
treasury untouched, venue reference captured — which is the strongest single piece of evidence in the
workstream. A second customer front-end (`/order-next/`) and an assisted-checkout flow (card opt-in,
phone opt-in, human captcha) were added through November 7-8, after which all four repositories went
quiet. On the audit date the ordering surface, catalog, pricing and state machine all answer
correctly, while the LNURLP receiver behind the invoice endpoint does not — and the ring gate that the
architecture decision calls mandatory is still reachable by nobody.
