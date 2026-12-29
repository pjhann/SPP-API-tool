# SPP API Manager

Web tool for the Sectigo Partner Platform (SPP) API: browse customers and their subscriptions, create
subscriptions, add inventory (from a form or CSV), and build a priced issuance report from Sectigo's Excel export.

## Run it

Requires Docker Desktop. The app joins a Docker network named `spp-network`, which Nginx Proxy Manager (NPM)
joins too. Create it once:

```bash
docker network create spp-network
```

Then, from this folder:

```bash
docker compose up -d --build
```

Open http://localhost:8100. The app only listens on this computer (127.0.0.1). To reach it from other
machines, put an HTTPS reverse proxy in front of it (and limit login attempts there, e.g. nginx `limit_req`),
or keep it behind the VPN.

**Locally (no NPM):** on your own computer skip the network step and run
`docker compose -f docker-compose.local.yml up --build`, then open http://localhost:8100.

**With NPM:** add `spp-network` to NPM's compose file (`networks: [default, spp-network]`, and under `networks:`
`spp-network: {external: true}`), then make a proxy host with Forward Hostname `spp-tool`, port `8100`, scheme
`http`. In its Advanced tab set `proxy_read_timeout 900s;`, `proxy_send_timeout 900s;` and
`client_max_body_size 32m;` (long CSV orders, Excel uploads).

**First login:** if no user has been saved yet, log in as `admin` / `admin` (or `APP_USER` / `APP_PASSWORD`
from `.env`) and set a new password straight away. Every account must set its own password at its first login.

**Then, as admin:** Settings → enter the SPP partner account ID, API client ID and secret, Test connection,
Save. For the issuance report, map the price groups to SPP price lists under Settings → Issuance report pricing.

**Certificates issued per month:** the Dashboard chart shows the last 12 months with a dashed average line. Pick
an earlier year in the "Compare with" dropdown and press Show to see Jan-Dec bars for both years side by side, each
with its own average line (taken over the months the saved data covers).

**Future income estimate:** on the Dashboard, "Load estimate" assumes all active inventory renews: it counts every
active subscription by end date (month, quarter, year), valued at current quantity x the ONE_YEAR list price. It uses the same
Settings price mapping: a special customer's list, otherwise the base list. The Dashboard shows the last saved
estimate when it opens, with its Updated time; Refresh reloads it from SPP. "Load estimate" appears only when nothing
is saved.

## Configuration

Everything is optional; see `.env.example`. Copy it to `.env` only if you need a value. Never commit `.env`
(it is in `.gitignore`).

| Value | Default |
|---|---|
| `SECRET_KEY` | random, created once in `data/secret_key` |
| `APP_USER` / `APP_PASSWORD` | `admin` / `admin`, only until the first password change |
| `SPP_*` | set on the Settings page instead |
| `COOKIE_SECURE` | `1`; set `0` only when using plain http on another host than localhost |

## Data and backup

Everything the app keeps is in `./data` (mounted into the container). Files are readable only by the app.

| File | Content |
|---|---|
| `settings.json` | SPP account, API client ID **and secret**, price list mapping |
| `users.json` | users, roles, password hashes |
| `secret_key` | signs login cookies; deleting it logs everyone out |
| `issuance.json` | the last uploaded issuance report (Issuance report → Delete data removes it) |
| `forecast.json` | the last future income estimate from the Dashboard (shown when the Dashboard opens; deleted when price-list mappings change) |
| `orders.log` | one JSON line per subscription/inventory order sent to SPP |
| `debug.log` | raw SPP API calls and responses while Debug mode is on (Settings); can contain customer data, is never rotated, delete it when no longer needed |

- Back up `./data` with your normal backups. Restoring it restores users, settings and the order history.
- Keep this folder **out of OneDrive or other cloud sync**: `settings.json` holds the API client secret.

## Users

Admins manage accounts on the Users page and are the only ones who can open Settings. Users can use
everything else. A password set by an admin is temporary: the user chooses their own at next login.
Anyone can change their password from the menu. Logins end when the browser is closed, and at the latest 8 hours after login.

## Upgrade

```bash
git pull origin main
```

```bash
docker compose up -d --build
```

Data in `./data` is kept. Dependencies are pinned in `requirements.txt`; to upgrade one, change its version,
run the tests, and rebuild.

## Tests

```bash
pip install -r requirements-dev.txt
```

```bash
pytest
```
