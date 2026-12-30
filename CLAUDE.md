# SPP API Manager

Flask web app (Docker) for the Sectigo Partner Platform (SPP) API: customers and their subscriptions,
new subscriptions and inventory orders (form or CSV, always preview → confirm), a priced issuance report
from Sectigo's Excel export, users with admin/user roles. See `README.md` for running and operating it.

## Output, Code & Review Rules
- Always invoke `/ponytail full` for all coding, refactoring, and implementation tasks to write the smallest complete change.
- Always invoke `/caveman full` for all conversational replies, explanations, and prose.
- Invoke `/codex-review` whenever possible after completing code changes, finalizing implementation plans, or before wrapping up a task. If Codex CLI is unavailable or errors out, continue without blocking.

## Working rules
- Show a visual mockup (screenshot) before coding UI or layout changes, and wait for approval.
- Open a pull request and merge only when the user asks. Work on the session branch, then PR into `main`.
- Never commit `.env` or anything in `data/` (secrets, users, password hashes, customer data).
- Customer data the user uploads (issuance Excel files) stays in the scratchpad; never commit it or use it in tests.
- Every change keeps `pytest` green; new logic gets a test. Check UI changes in a browser (Playwright).

## Layout
- `app.py`: all routes and SPP client (`SPP.call` adds token, retries GET/429, never retries a POST on 5xx).
- `issuance.py`: issuance report logic (port of the Excel template's "Formulated data" columns), xlsx in/out.
- `templates/`: Jinja pages extending `base.html` (frame, menu, top card, design tokens in `:root`).
- `data/` (Docker volume, not in git): `settings.json`, `users.json`, `secret_key`, `issuance.json`, `forecast.json`, `orders.log`, `debug.log`.
- Tests: `test_app.py`, `test_issuance.py`. Run: `pip install -r requirements-dev.txt` then `pytest`.

## SPP API facts learned the hard way (docs differ from reality)
- Price lists and inventory come as a product tree under `items` (or `term_items[].items`), not only the
  documented flat `items_as_list`. Read both (`leaves()` helper).
- Inventory orders always need `future_total`; with auto-renew off it must be `0`. With auto-renew on it is a
  total: held next term + bought. Each item (preview and order) also needs `total`: SPP answers 400 "Total should be
  provided" without it, although the reference lists only `current_total`/`future_total`. `current_total` and `total`
  are both totals, held this term (inventory leaf `current_total`) + bought: SPP answers 400 "Total can not be less than
  previous total for order." to only the bought amount on a held product (issue #135).
- The price preview (`POST .../servicesubscriptions/{id}/preview`) answers (verified live) with a top-level `preview`
  {`date` (invoice date), string `amount`, `currency`, `items` tree whose PRODUCT leaves carry `amount`, `msrp_amount`
  and a fractional `quantity`} plus `term`; the amount is prorated for the rest of the term. The documented
  `current_period` / `future_period` shape is still read but unverified (it may appear with auto-renew on). If no amount
  is read, the page says so and shows SPP's raw body (first 1500 characters, escaped) under "Show SPP's answer", and the
  log lists the top-level keys.
- The customer list only has a subscription summary; inventory needs `GET /customers/{id}/servicesubscriptions`.
- A created object's id is the last segment of the `Location` header.
- Usage comes partner-wide from `GET /usages` (paged, one row per customer and service: `customer.id`, `service.id`, product
  figures `used`/`capacity`/`overage` on `level: PRODUCT` nodes of the `items.children` tree). `service.id` is not the
  subscription id from `GET /customers/{id}/servicesubscriptions`; the app merges a customer's rows per product (summed) and
  shows those figures for every subscription holding the product.
- Dates must be ISO date-time. Form start dates are dd/mm/yyyy only (`form_dt()`); `dt()`'s formats (Excel `11/25/2026`,
  `25.11.2026`, ISO) apply to CSV uploads only.

## Design
- Background: teal→black gradient (`#003330` → `#050505`), full-height dark menu, white rounded top card.
- Widgets white / light grey. Mint: `#2bb487` (on dark), `#1f9a72` chart bars, `#16875f` buttons (on white).
  Run the dataviz palette validator before changing chart colors.

## Security
- Login cookies are signed with `secret_key` (auto-generated in `data/`); every account must set its own
  password at first login; sessions are browser-session cookies (end when the browser closes) with a hard limit of 8 h from login; certificates are always verified (no SSL override).
- The app listens on 127.0.0.1 only; HTTPS comes from Nginx Proxy Manager in front (proxy_read_timeout 900s).
  App and NPM share the external Docker network `spp-network` (`docker network create spp-network`); NPM target `spp-tool:8100`.

## Setup and dev server (for agents and fresh checkouts)
- Fresh checkout: `pip install -r requirements-dev.txt`. No env files are needed; `data/` is created on first start.
- Dev server on a given port: `python3 -m flask --app app run --port <port>` (log in as `admin` / `admin`, then set a password).
- Container locally without `spp-network`: `docker compose -f docker-compose.local.yml up --build`.
- Validation: `python3 -m pytest -q` (same as `factory/checks.sh`).

## Software factory

`/factory run` builds every open GitHub issue labeled `factory` through
intake → spec → build → gate → review → approve, one PR per issue. State is in
`factory/jobs/` (gitignored); `factory/bin/job` is its only writer. Checks:
`factory/checks.sh`. Dashboard: `cd factory && python3 -m http.server`, then
open http://localhost:8000/dashboard.html.

Each job works in its own git worktree, a full checkout of the repo at
`.worktrees/<job-id>` (gitignored). A tool run from the repo root that doesn't
read `.gitignore` sees those copies too; exclude `.worktrees/` in its config.
