"""SPP bulk tool: browse customers, bulk-add subscriptions and inventory from CSV."""
import csv, hmac, io, json, logging, os, re, secrets, threading, time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from functools import wraps
from urllib.parse import quote

import requests

import issuance
from flask import Flask, Response, abort, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

logging.basicConfig(level=logging.INFO)
E = os.environ
app = Flask(__name__)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=E.get("COOKIE_SECURE", "1") == "1",  # set COOKIE_SECURE=0 only for local http
    PERMANENT_SESSION_LIFETIME=timedelta(hours=8),  # hard limit from login (login_required checks login_at)
    MAX_CONTENT_LENGTH=32 * 1024 * 1024,  # issuance exports are several MB; CSV uploads are capped by MAX_ROWS
)

# Connection settings: a value saved on the Settings page wins over the env var, which wins over the default.
# The auth server can differ per customer (see the 401 WWW-Authenticate header).
CONF = {
    "account_id": ("SPP_ACCOUNT_ID", ""),
    "client_id": ("SPP_CLIENT_ID", ""),
    "client_secret": ("SPP_CLIENT_SECRET", ""),
    "token_url": ("SPP_TOKEN_URL", "https://auth.sso.sectigo.com/auth/realms/apiclients/protocol/openid-connect/token"),
    "base_url": ("SPP_BASE_URL", "https://partnerapi.enterprise.sectigo.com/api/v1/partner"),
}
SETTINGS_FILE = E.get("SETTINGS_FILE", "data/settings.json")


def secret_key():
    """SECRET_KEY from the environment, else a random key created once and kept in data/secret_key (0600).
    It signs the login cookies, so it must never be in git."""
    if E.get("SECRET_KEY"):
        return E["SECRET_KEY"]
    path = os.path.join(os.path.dirname(SETTINGS_FILE) or ".", "secret_key")
    try:
        with open(path) as f:
            return f.read().strip()
    except FileNotFoundError:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        key = secrets.token_hex(32)
        with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            f.write(key)
        return key


app.secret_key = secret_key()
ACCOUNT_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")  # it goes into the URL path


def load_settings():
    try:
        with open(SETTINGS_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


SETTINGS = load_settings()


def conf(k):
    env, default = CONF[k]
    return SETTINGS.get(k) or E.get(env, default)


def write_private_json(path, data):
    """0600 (holds the API secret / password hashes) and atomic: a crash mid-write cannot leave a half file."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(data, f, default=str)  # dates are stored as "YYYY-MM-DD HH:MM:SS"
    os.replace(tmp, path)


def save_settings(new):
    write_private_json(SETTINGS_FILE, new)
    SETTINGS.clear()
    SETTINGS.update(new)
TERMS = {"ONE_YEAR": "One year", "TWO_YEARS": "Two years", "THREE_YEARS": "Three years", "FOUR_YEARS": "Four years",
         "FIVE_YEARS": "Five years"}
PLANS = {"ENTERPRISE_NO_CLM": "Enterprise No CLM", "ENTERPRISE_CLM_STD": "Enterprise CLM Std",
         "ENTERPRISE_CLM_PREMIER": "Enterprise CLM Premier", "ENTERPRISE_CLM_ENTERPRISE": "Enterprise CLM Enterprise"}
SUB_FIELDS = {"term", "autorenew", "start_date", "plan", "reference_id", "eula_recipient_email"}
INV_FIELDS = {"product", "quantity", "term", "start_date", "reference_id"}
# Product enum of PartnerInventoryItemModelCreateRequest (SPP "Set inventory on a service subscription"),
# grouped for the order form. Labels are ours; where an abbreviation is unclear the code is kept in the label.
PRODUCT_GROUPS = [
    ("SSL/TLS", {
        "PUB_SSL_ALL_FLEX": "SSL Flex, all types", "PUB_SSL_OVEV_FLEX": "OV/EV Flex", "PUB_SSL_DV_FLEX": "DV Flex",
        "PUB_SSL_OV_FLEX": "OV Flex", "PUB_SSL_EV_FLEX": "EV Flex",
        "PUB_SSL_DV_SDC": "DV single domain", "PUB_SSL_DV_MDC": "DV multi-domain", "PUB_SSL_DV_WC": "DV wildcard",
        "PUB_SSL_OV_SDC": "OV single domain", "PUB_SSL_OV_MDC": "OV multi-domain",
        "PUB_SSL_OV_MDC2": "OV multi-domain (MDC2)", "PUB_SSL_OV_MDC4": "OV multi-domain (MDC4)", "PUB_SSL_OV_WC": "OV wildcard",
        "PUB_SSL_EV_SDC": "EV single domain", "PUB_SSL_EV_MDC": "EV multi-domain",
        "PUB_SSL_QWAC_SDC": "QWAC single domain", "PUB_SSL_QWAC_MDC": "QWAC multi-domain",
        "PUB_SSL_QWAC_PSD2_SDC": "QWAC PSD2 single domain", "PUB_SSL_QWAC_PSD2_MDC": "QWAC PSD2 multi-domain",
        "PUB_DOMAIN_FLEX": "Domain Flex", "PUB_DOMAIN_DV": "Domain DV", "PUB_DOMAIN_OV": "Domain OV",
        "PUB_DOMAIN_EV": "Domain EV", "PUB_DOMAIN_QWAC": "Domain QWAC", "PUB_DOMAIN_QWAC_PSD2": "Domain QWAC PSD2"}),
    ("S/MIME (email)", {
        "PUB_SMIME_MV_OV": "S/MIME mailbox or organization validated", "PUB_SMIME_MV": "S/MIME mailbox validated",
        "PUB_SMIME_OV": "S/MIME organization validated"}),
    ("Code signing", {"PUB_CS_OV_EV": "Code signing OV or EV", "PUB_CS_OV": "Code signing OV", "PUB_CS_EV": "Code signing EV"}),
    ("Mark certificates (VMC/CMC)", {
        "PUB_MC_VMC": "Verified Mark Certificate (VMC)", "PUB_MC_CMC": "Common Mark Certificate (CMC)",
        "PUB_VMC_AD": "VMC (VMC_AD)", "PUB_CMC_AD": "CMC (CMC_AD)"}),
    ("Private CA", {
        "PRIV_SSL": "Private SSL", "PRIV_SSL_SINGLE": "Private SSL single domain", "PRIV_SSL_MULTI": "Private SSL multi-domain",
        "PRIV_SSL_WC": "Private SSL wildcard", "PRIV_CLIENT": "Private client", "PRIV_CS": "Private code signing",
        "PRIV_DEVICE": "Private device", "PRIV_CLIENT_DEVICE_FLEX": "Private client/device Flex",
        "PRIV_CERT_FLEX": "Private certificate Flex", "PRIV_CAS": "Private CA", "PRIV_TRIAL_CAS": "Private CA (trial)",
        "PRIV_PQC_CAS": "Private CA (post-quantum)"}),
    ("Automation (CLM)", {
        "CLM": "CLM", "CLM_STD": "CLM Standard", "CLM_PREMIER": "CLM Premier", "CLM_ENTERPRISE": "CLM Enterprise",
        "PUB_CLM": "CLM public", "PRIV_CLM": "CLM private", "SSL_CLM": "CLM SSL", "NON_SSL_CLM": "CLM non-SSL",
        "PUB_SSL_CLM": "CLM public SSL", "PRIV_SSL_CLM": "CLM private SSL", "PUB_CLIENT_CLM": "CLM public client",
        "PRIV_CLIENT_CLM": "CLM private client", "PUB_CS_CLM": "CLM public code signing",
        "PRIV_CS_CLM": "CLM private code signing", "PUB_DEVICE_CLM": "CLM public device",
        "PRIV_DEVICE_CLM": "CLM private device", "PUB_MARK_CLM": "CLM public mark", "PRIV_MARK_CLM": "CLM private mark"}),
]
# Sub-sections of the SSL/TLS panel on the order form (display only; labels come from PRODUCT_GROUPS).
SSL_SECTIONS = [
    ("DV", ["PUB_SSL_DV_SDC", "PUB_SSL_DV_MDC", "PUB_SSL_DV_WC"]),
    ("OV", ["PUB_SSL_OV_SDC", "PUB_SSL_OV_MDC", "PUB_SSL_OV_MDC2", "PUB_SSL_OV_MDC4", "PUB_SSL_OV_WC"]),
    ("EV", ["PUB_SSL_EV_SDC", "PUB_SSL_EV_MDC"]),
    ("Qualified", ["PUB_SSL_QWAC_SDC", "PUB_SSL_QWAC_MDC", "PUB_SSL_QWAC_PSD2_SDC", "PUB_SSL_QWAC_PSD2_MDC"]),
    ("Flex", ["PUB_SSL_ALL_FLEX", "PUB_SSL_OVEV_FLEX", "PUB_SSL_DV_FLEX", "PUB_SSL_OV_FLEX", "PUB_SSL_EV_FLEX"]),
    ("Domain", ["PUB_DOMAIN_FLEX", "PUB_DOMAIN_DV", "PUB_DOMAIN_OV", "PUB_DOMAIN_EV", "PUB_DOMAIN_QWAC", "PUB_DOMAIN_QWAC_PSD2"]),
]
PRODUCT_INFO = {code: (cat, label) for cat, g in PRODUCT_GROUPS for code, label in g.items()}
PRODUCTS = list(PRODUCT_INFO)
MAX_FORM_SUBS = 10  # subscriptions per form submit
MAX_CSV_BYTES = 2 * 1024 * 1024
MAX_ROWS = 500  # shortcut: runs inside one request, upgrade to a background job above a few hundred rows


class SPP:
    def __init__(self, over=None):  # over: unsaved settings, used by "Test connection"
        self.over, self._tok, self._exp = over or {}, None, 0
        self._lock = threading.Lock()  # parallel callers share one token fetch

    def c(self, k):
        return self.over[k] if k in self.over else conf(k)

    def token(self):
        with self._lock:
            if not self._tok or time.time() > self._exp - 60:
                if not (self.c("client_id") and self.c("client_secret")):
                    raise requests.RequestException("API client ID and secret are not set, see Settings")
                r = requests.post(self.c("token_url"), timeout=30, data={
                    "grant_type": "client_credentials",
                    "client_id": self.c("client_id"), "client_secret": self.c("client_secret")})
                r.raise_for_status()
                j = r.json()
                self._tok, self._exp = j["access_token"], time.time() + j.get("expires_in", 300)
            return self._tok

    def call(self, method, path, **kw):
        refreshed = False
        base = self.c("base_url").rstrip("/") + "/" + self.c("account_id")
        for attempt in range(4):
            r = requests.request(method, base + path, timeout=60,
                                 headers={"Authorization": "Bearer " + self.token()}, **kw)
            if SETTINGS.get("debug"):
                log_debug(method, path, kw, r)
            if r.status_code == 401 and not refreshed:
                self._tok, refreshed = None, True
                continue
            # Never retry a POST on 5xx: the create may have succeeded and a retry would duplicate it.
            if r.status_code == 429 or (r.status_code >= 500 and method == "GET"):
                time.sleep(2 ** attempt)
                continue
            break
        return r


DEBUG_MAX_BODY = 100_000  # characters of one response body in debug.log


def log_debug(method, path, kw, r):
    """Debug mode: one JSON line per SPP attempt in data/debug.log (0600). No headers, so no token or secret."""
    entry = {"time": datetime.now(timezone.utc).isoformat(), "method": method, "path": path,
             "params": kw.get("params"), "body": kw.get("json"), "status": r.status_code,
             "response": r.text[:DEBUG_MAX_BODY], "truncated": len(r.text) > DEBUG_MAX_BODY}
    try:
        path = os.path.join(os.path.dirname(SETTINGS_FILE) or ".", "debug.log")
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
    except OSError as e:  # debugging must never break the call
        app.logger.error("could not write the debug log: %s", e)


spp = SPP()
STORE, RESULTS = {}, {}  # shortcut: in-memory, so run gunicorn with 1 worker; use Redis/DB for more


def prune():
    cutoff = time.time() - 3600
    for d in (STORE, RESULTS):
        for k in [k for k, v in list(d.items()) if v["t"] < cutoff]:  # copy: other threads add entries meanwhile
            d.pop(k, None)


# ---------- auth + csrf ----------
def eq(a, b):
    return hmac.compare_digest(a.encode(), b.encode())


@app.before_request
def csrf_check():
    if request.method == "POST" and not eq(request.form.get("csrf", ""), session.get("csrf", "\0")):
        abort(400)


@app.context_processor
def inject():
    session.setdefault("csrf", secrets.token_urlsafe(16))
    return {"csrf": session["csrf"], "is_admin": role() == "admin", "account": conf("account_id"), "max_subs": MAX_FORM_SUBS, "products": PRODUCTS, "groups": PRODUCT_GROUPS, "ssl_sections": SSL_SECTIONS, "info": PRODUCT_INFO, "terms": TERMS, "plans": PLANS}


# ---------- users ----------
ROLES = ("admin", "user")
USERNAME_RE = re.compile(r"[A-Za-z0-9._@-]{1,64}")
MIN_PASSWORD = 8
DUMMY_HASH = generate_password_hash(secrets.token_urlsafe(16))  # same work for unknown users: no name probing by timing


# First admin, only until the first password change; .env may set it, else admin/admin.
BOOT_USER, BOOT_PASSWORD = E.get("APP_USER") or "admin", E.get("APP_PASSWORD") or "admin"


def users_file():
    return os.path.join(os.path.dirname(SETTINGS_FILE) or ".", "users.json")


def load_users():
    """{name: {"hash", "role"}}. Until an admin saves the first user, APP_USER/APP_PASSWORD from .env is the admin."""
    try:
        with open(users_file()) as f:
            users = json.load(f)
    except (OSError, ValueError):
        users = {}
    return users or {BOOT_USER: {"hash": None, "role": "admin", "must_change": True}}  # hash None: check BOOT_PASSWORD


def save_users(users):
    write_private_json(users_file(), {n: {**u, "hash": u["hash"] or generate_password_hash(BOOT_PASSWORD)}
                                      for n, u in users.items()})


def password_ok(u, pw):
    return check_password_hash(u["hash"], pw) if u["hash"] else eq(pw, BOOT_PASSWORD)


def must_change(name):
    """True until the account has set its own password. Accounts saved before this flag existed must change too."""
    return (load_users().get(name) or {}).get("must_change", True)


def role():
    return (load_users().get(session.get("user", "")) or {}).get("role")


def login_required(f):
    @wraps(f)
    def w(*a, **k):
        # not logged in, account deleted since, login older than 8 h, or an old cookie without login_at
        if not role() or time.time() - session.get("login_at", 0) > app.permanent_session_lifetime.total_seconds():
            session.clear()
            return redirect(url_for("login"))
        if must_change(session["user"]) and request.endpoint != "change_password":
            return redirect(url_for("change_password"))
        return f(*a, **k)
    return w


def admin_required(f):
    @wraps(f)
    @login_required
    def w(*a, **k):
        return f(*a, **k) if role() == "admin" else abort(403)
    return w


@app.route("/login", methods=["GET", "POST"])
def login():
    err = None
    if request.method == "POST":
        # shortcut: no lockout, put nginx limit_req on /login or keep the app behind a VPN
        name, pw = request.form.get("user", ""), request.form.get("password", "")
        u = load_users().get(name)
        if u:
            ok = password_ok(u, pw)
        else:
            check_password_hash(DUMMY_HASH, pw)  # unknown user: do the same work, so timing doesn't reveal valid names
            ok = False
        if ok:
            session.clear()
            session["user"] = name
            session["login_at"] = int(time.time())  # not permanent: the cookie ends when the browser closes
            app.logger.info("login %s", name)
            return redirect(url_for("dashboard"))
        err = "Invalid login"
    return render_template("login.html", err=err)


@app.get("/users")
@admin_required
def users_page():
    return render_template("users.html", users=load_users(), me=session["user"], roles=ROLES, msg=request.args.get("msg"),
                           min_pw=MIN_PASSWORD)


@app.post("/users")
@admin_required
def users_change():
    f, users, me = request.form, load_users(), session["user"]
    action, name = f.get("action", ""), f.get("name", "").strip()
    new_role, pw = f.get("role", "user"), f.get("password", "")
    admins = [n for n, u in users.items() if u["role"] == "admin"]
    if action == "add":
        if not USERNAME_RE.fullmatch(name):
            return redirect(url_for("users_page", msg="Username: 1-64 letters, digits, . _ @ or -"))
        if name in users:
            return redirect(url_for("users_page", msg=f"User {name} already exists."))
        if len(pw) < MIN_PASSWORD or new_role not in ROLES:
            return redirect(url_for("users_page", msg=f"Password must be at least {MIN_PASSWORD} characters."))
        users[name] = {"hash": generate_password_hash(pw), "role": new_role, "must_change": True}  # user sets their own
    elif name not in users:
        abort(404)
    elif action == "delete":
        if name == me or (users[name]["role"] == "admin" and len(admins) == 1):
            return redirect(url_for("users_page", msg="You can't delete yourself or the last admin."))
        del users[name]
    elif action == "update":
        if new_role not in ROLES or (pw and len(pw) < MIN_PASSWORD):
            return redirect(url_for("users_page", msg=f"Password must be at least {MIN_PASSWORD} characters."))
        if new_role != "admin" and users[name]["role"] == "admin" and len(admins) == 1:
            return redirect(url_for("users_page", msg="There must be at least one admin."))
        users[name] = {**users[name], "role": new_role}
        if pw:  # an admin-set password is temporary: the user changes it at next login
            users[name].update(hash=generate_password_hash(pw), must_change=True)
    else:
        abort(400)
    save_users(users)
    app.logger.info("user %s %s by %s (role %s%s)", action, name, me, users.get(name, {}).get("role", "-"),
                    ", password set" if pw and action != "delete" else "")
    return redirect(url_for("users_page", msg=f"User {name}: {'added' if action == 'add' else action + 'd'}."))


@app.route("/password", methods=["GET", "POST"])
@login_required
def change_password():
    me, err = session["user"], None
    forced = must_change(me)
    if request.method == "POST":
        users, pw = load_users(), request.form.get("password", "")
        if len(pw) < MIN_PASSWORD:
            err = f"Use at least {MIN_PASSWORD} characters."
        elif pw != request.form.get("confirm", ""):
            err = "The two passwords don't match."
        elif password_ok(users[me], pw):
            err = "Choose a different password from the current one."
        else:
            users[me] = {**users[me], "hash": generate_password_hash(pw), "must_change": False}
            save_users(users)
            app.logger.info("password changed by %s", me)
            return redirect(url_for("dashboard"))
    return render_template("password.html", forced=forced, err=err, min_pw=MIN_PASSWORD)


@app.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.errorhandler(requests.RequestException)
def api_down(e):
    return f"SPP API error: {e}", 502


# ---------- customers ----------
def rows_of(j):
    # shortcut: assumes a plain list or a Spring-style {"content": [...]} page; confirm against a real response
    return j if isinstance(j, list) else j.get("content", [])


def scalar_cols(rows):
    cols = []
    for r in rows:
        cols += [k for k, v in r.items() if not isinstance(v, (dict, list)) and k not in cols]
    return cols


def all_pages(path, **params):
    out = []
    for page in range(1000):
        r = spp.call("GET", path, params={"page": page, "size": 100, **params})
        r.raise_for_status()
        rows = rows_of(r.json())
        if not rows:
            break
        out += rows
    return out


def safe(v):  # stop spreadsheet formula injection from API/CSV data
    v = "" if v is None else str(v)
    return "'" + v if v and v[0] in "=+-@" else v  # "" is "in" any string, so test v first


def csv_response(rows, cols, name):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    for r in rows:
        w.writerow([safe(r.get(c)) for c in cols])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={name}"})


@app.get("/")
@login_required
def home():
    return redirect(url_for("dashboard"))


CUSTOMERS = {"t": 0, "rows": [], "names": {}}
RESELLERS = {"t": 0, "names": {}}


def cached(cache, load):
    """Reload cache after 5 minutes; keep the last good copy when SPP cannot be reached."""
    if time.time() - cache["t"] > 300:
        try:
            cache.update(load(), t=time.time())
        except (requests.RequestException, ValueError, AttributeError) as e:
            app.logger.warning("customer/reseller list reload failed: %s", e)
            cache["t"] = time.time() - 240  # try again in a minute, not on every page view (each try can wait 15 s)
    return cache


def all_customers():
    def load():
        rows = all_pages("/customers")
        return {"rows": rows, "names": {str(c.get("id")): c.get("name") or "" for c in rows}}
    return cached(CUSTOMERS, load)["rows"]


def customer_names():
    """{customer id: name}; {} when SPP cannot be reached."""
    all_customers()
    return CUSTOMERS["names"]


def reseller_names():
    """{partner account id: name}: our resellers plus our own account (for direct customers)."""
    names = cached(RESELLERS, lambda: {"names": {str(r.get("id")): r.get("name") or "" for r in all_pages("/resellers")}})["names"]
    return {**names, conf("account_id"): pricing()["own_account"]}


def reseller_of(c, names):
    """The customer list only carries the partner account id (docs); look the name up, else use a name if SPP sent one."""
    pa = c.get("partner_account") or {}
    return names.get(str(pa.get("id"))) or pa.get("name") or str(pa.get("id") or "")


def filtered_customers(args, names):
    """The cached full customer list narrowed by the page's search and filters (AND), sorted by name if asked."""
    q, sel = args.get("q", "").strip().lower(), args.get("reseller", "")
    active, enf, sort = args.get("active", ""), args.get("enforcement", ""), args.get("sort", "")
    has_active = lambda c: any(sub.get("state", "ACTIVE") == "ACTIVE"
                               for s in c.get("services") or [] for sub in s.get("service_subscriptions") or [])
    enabled = lambda c: (c.get("license_enforcement") or "").upper() not in ("", "DISABLED")
    rows = [c for c in all_customers() if q in (c.get("name") or "").lower()
            and (not sel or reseller_of(c, names) == sel)
            and (active not in ("yes", "no") or has_active(c) == (active == "yes"))
            and (enf not in ("enabled", "disabled") or enabled(c) == (enf == "enabled"))]
    if sort in ("asc", "desc"):  # stable: equal names keep SPP order
        rows.sort(key=lambda c: (c.get("name") or "").lower(), reverse=sort == "desc")
    return rows


@app.get("/customers")
@login_required
def customers():
    p = {"page": max(0, request.args.get("page", 0, int)), "size": max(1, request.args.get("size", 20, int))}
    names, sel = reseller_names(), request.args.get("reseller", "")
    mine, start = filtered_customers(request.args, names), p["page"] * p["size"]
    rows = [dict(c, reseller=reseller_of(c, names)) for c in mine[start:start + p["size"]]]  # copies: rows are the cache
    has_next, pages = start + p["size"] < len(mine), max(1, -(-len(mine) // p["size"]))
    err = None if all_customers() else "Customers could not be loaded from SPP."  # failed load, not "no customers"
    g = request.args.get
    nf = bool(sel) + (g("active") in ("yes", "no")) + (g("enforcement") in ("enabled", "disabled"))
    return render_template("customers.html", p=p, rows=rows, error=err, sel=sel, has_next=has_next, pages=pages, nf=nf,
                           total=len(mine), resellers=sorted(set(names.values()) | ({sel} if sel else set()), key=str.lower))


@app.get("/customers/<cid>/subscriptions")
@login_required
def customer_subscriptions(cid):
    """HTML for one customer's subscriptions and inventory, loaded when the row is opened on the Customers page."""
    r = spp.call("GET", f"/customers/{quote(cid, safe='')}/servicesubscriptions")
    if not r.ok:
        return render_template("customer_subs.html", subs=[], error=f"SPP answered {r.status_code}: {r.text[:200]}")
    subs = rows_of(r.json())
    for s in subs:  # inventory comes as items_as_list (documented) or as a product tree under items (as SPP returns it)
        s["inventory"] = s.get("items_as_list") or [x for x in leaves(s.get("items")) if x.get("product")]
    prices, cur, used, reason = None, "", None, None
    if any(s["inventory"] for s in subs):
        used, reason = customer_usage(cid)
        try:
            cfg = pricing()
            table, cur, _ = load_prices(cfg)
            c = next((x for x in all_customers() if str(x.get("id")) == cid), {})
            group = issuance.price_group(customer_names().get(cid), reseller_of(c, reseller_names()),
                                         [x["name"] for x in cfg["special"]], cfg["own_account"])
            prices = table.get(group.lower(), {})
        except (requests.RequestException, ValueError) as e:
            app.logger.warning("customer %s prices failed: %s", cid, e)
    held = {}  # product: number of this customer's subscriptions holding it
    for s in subs:
        for p in {i.get("product") for i in s["inventory"]}:
            held[p] = held.get(p, 0) + 1
    for s in subs:
        if s["inventory"]:
            s["totals"] = t = inventory_values(s["inventory"], used, prices)
            t["shared_usage"] = any(i["used"] is not None and held[i.get("product")] > 1 for i in s["inventory"])
            if t["no_usage"]:  # say why Used is n/a
                if used is None:
                    t["usage_note"] = f"Usage could not be read from SPP ({reason})."
                elif not used:
                    t["usage_note"] = f"No usage row in SPP for customer {cid}."
                elif not any(i.get("product") in used for i in s["inventory"]):
                    t["usage_note"] = f"SPP usage for customer {cid} has no figures for the products of this subscription."
                else:
                    t["usage_note"] = (f"SPP usage for customer {cid} has no figures for "
                                       f"{', '.join(str(i.get('product')) for i in s['inventory'] if i['used'] is None)}.")
    return render_template("customer_subs.html", subs=subs, cid=cid, cur=cur)


USAGE_PATH = "/usages"


def customer_usage(cid):
    """({product code: {used, capacity, overage}} of one customer from SPP's partner usage list, None),
    or (None, short reason) when it cannot be read. Figures sit on the level PRODUCT nodes of each row's items tree;
    rows are per customer service, so all of the customer's rows are merged, a product's numeric figures summed."""
    def products(nodes):
        for x in nodes or []:
            if x.get("level") == "PRODUCT":
                yield x
            yield from products(x.get("children"))
    try:
        out = {}
        for row in all_pages(USAGE_PATH):
            if not isinstance(row, dict) or not all(isinstance(row.get(k), dict) for k in ("customer", "service", "items")):
                continue  # one malformed row must not hide the others
            if str(row["customer"].get("id")) == cid:
                for x in products(row["items"].get("children")):
                    f = out.setdefault(x.get("product"), dict.fromkeys(("used", "capacity", "overage")))
                    for k, v in ((k, num(x.get(k))) for k in f):
                        if v is not None:
                            f[k] = v if f[k] is None else f[k] + v
        return out, None
    except (requests.RequestException, ValueError, AttributeError, TypeError) as e:  # reason: never the message (URL, body)
        resp = getattr(e, "response", None)
        return None, f"SPP answered {resp.status_code}" if resp is not None else type(e).__name__


@app.get("/customers/names.json")
@login_required
def customer_names_json():
    return [{"id": i, "name": n} for i, n in customer_names().items()]


@app.get("/customers.csv")
@login_required
def customers_csv():
    """The customers the page is filtering for (all pages of them, same order), or all customers when nothing is filtered."""
    rows = [dict(c, scm_uri="; ".join(dict.fromkeys(s["scm_uri"] for s in c.get("services") or [] if s.get("scm_uri"))))
            for c in filtered_customers(request.args, reseller_names())]  # scm_uri: nested under services, so not a column by itself
    return csv_response(rows, scalar_cols(rows), "customers.csv")


# ---------- settings ----------
@app.route("/settings", methods=["GET", "POST"])
@admin_required
def settings():
    msg, ok, f = None, None, request.form
    if request.args.get("saved"):
        msg, ok = "Saved. All pages now use these settings.", True
    fields = [k for k in CONF if k != "client_secret"]
    vals = {k: f.get(k, "").strip() if request.method == "POST" else conf(k) for k in fields}
    # The secret is never sent back to the browser; a blank field keeps the current one.
    secret = f.get("client_secret", "").strip() or conf("client_secret")
    if request.method == "POST":
        bad_url = [k for k in ("token_url", "base_url") if not vals[k].startswith("https://")]
        if not ACCOUNT_RE.fullmatch(vals["account_id"]):
            msg = "Account ID may only contain letters, digits, - and _ (max 64)."
        elif not (vals["client_id"] and secret):
            msg = "API client ID and secret are required."
        elif bad_url:
            msg = f"{' and '.join(bad_url)} must start with https://"
        elif f.get("action") == "save":
            save_settings({**SETTINGS, **vals, "client_secret": secret, "debug": "debug" in f})
            spp._tok = None  # next call fetches a token with the new client
            app.logger.info("SPP settings changed by %s (account %s, client %s)", session["user"], vals["account_id"], vals["client_id"])
            return redirect(url_for("settings", saved=1))  # a GET page, so Back/refresh don't resubmit
        else:
            try:
                r = SPP({**vals, "client_secret": secret}).call("GET", "/customers", params={"page": 0, "size": 1})
                ok = r.ok
                msg = "Connection OK: token issued and the API accepted this account." if ok \
                    else f"SPP answered {r.status_code}: {r.text[:300]}"
            except requests.RequestException as e:  # token or network failure
                msg = f"Could not connect: {e}"
        ok = bool(ok)
    return render_template("settings.html", v=vals, msg=msg, ok=ok, secret_set=bool(conf("client_secret")), debug=SETTINGS.get("debug"),
                           saved=conf("account_id"), client=conf("client_id"), pricing=pricing(),
                           lists=price_lists() if conf("client_id") and conf("account_id") else None,
                           pricing_msg=request.args.get("pricing"), term=PRICE_TERM)


# ---------- issuance report pricing ----------
# Price groups of the issuance report template; each is mapped to an SPP price list in Settings.
DEFAULT_SPECIAL = ["Kesko Corporation", "OP Osuuskunta", "CGI Suomi Oy", "Fujitsu Finland Oy",
                   "Valtion tieto- ja viestintätekniikkakeskus Valtori", "2M-IT"]
LIST_ID_RE = re.compile(r"[A-Za-z0-9_-]{0,64}")  # goes into the URL path
PRICE_TERM = "ONE_YEAR"


def pricing():
    p = SETTINGS.get("pricing") or {}
    return {"own_account": p.get("own_account", "Mintly Oy"), "base": p.get("base", ""), "reseller": p.get("reseller", ""),
            "special": p.get("special", [{"name": n, "list": ""} for n in DEFAULT_SPECIAL])}


def price_lists():
    """[{id, name}] of the partner's SPP price lists, or None when they cannot be read."""
    try:
        return [{"id": str(x.get("id")), "name": x.get("name") or str(x.get("id"))} for x in all_pages("/pricelist")]
    except (requests.RequestException, ValueError, AttributeError):
        return None


def num(v):
    try:
        return float(str(v).replace(",", ".").replace(" ", ""))
    except (TypeError, ValueError):
        return None


def load_prices(cfg, term=PRICE_TERM):
    """Price table {group (lower case): {SPP product code: price}} from the mapped SPP price lists."""
    want = {issuance.BASE_GROUP: cfg["base"], issuance.RESELLER_GROUP: cfg["reseller"],
            **{s["name"]: s["list"] for s in cfg["special"]}}
    lists, table, warn, cur = {}, {}, [], set()
    for group, lid in want.items():
        if not lid:
            warn.append(f"No price list is chosen for '{group}' in Settings, so its certificates show no price.")
            continue
        if lid not in lists:
            r = spp.call("GET", f"/pricelist/{quote(lid, safe='')}")
            r.raise_for_status()
            lists[lid] = r.json()
            pl = lists[lid]
            if num(pl.get("modifier_rate")):
                warn.append(f"Price list '{pl.get('name')}' has a modifier rate of {pl['modifier_rate']}; "
                            "it is not applied, prices are shown as listed.")
        pl = lists[lid]
        cur.add(pl.get("currency") or "")
        # SPP returns either a flat items_as_list (as documented) or a product tree under items (as it really does)
        items = next((ti.get("items_as_list") or list(leaves(ti.get("items")))
                      for ti in pl.get("term_items") or [] if ti.get("term") == term), None)
        table[group.lower()] = {i.get("product"): num(i.get("price")) for i in items or []
                                if i.get("enabled") is not False and num(i.get("price")) is not None}
        if not table[group.lower()]:
            warn.append(f"Price list '{pl.get('name')}' ({group}) has no usable {term} prices.")
    return table, "/".join(sorted(c for c in cur if c)), warn


@app.post("/settings/pricing")
@admin_required
def settings_pricing():
    f = request.form
    special = [{"name": n.strip(), "list": l.strip()} for n, l in zip(f.getlist("special_name"), f.getlist("special_list"))
               if n.strip()][:30]
    ids = [f.get("base", "").strip(), f.get("reseller", "").strip(), *(s["list"] for s in special)]
    if not f.get("own_account", "").strip() or not all(LIST_ID_RE.fullmatch(i) for i in ids):
        return redirect(url_for("settings", pricing="invalid"))
    save_settings({**SETTINGS, "pricing": {"own_account": f["own_account"].strip(), "base": ids[0], "reseller": ids[1],
                                           "special": special}})
    try:
        os.remove(forecast_file())  # the saved estimate used the old price lists
    except FileNotFoundError:
        pass
    app.logger.info("Issuance pricing changed by %s", session["user"])
    return redirect(url_for("settings", pricing="saved"))


# ---------- issuance report ----------
def iso_day(s):
    s = s.strip()
    try:
        return datetime.strptime(s, "%d/%m/%Y").date()
    except ValueError:
        pass
    try:
        return date.fromisoformat(s)  # old ISO links keep working
    except ValueError:  # empty or hand-edited: no bound
        return None


def in_range(d, lo, hi):
    if not (lo or hi):
        return True
    if not isinstance(d, date):
        return False
    d = date(d.year, d.month, d.day)
    return (not lo or lo <= d) and (not hi or d <= hi)


def report_filters(rows, a):
    st, rs, cu = (a.get(k, d) for k, d in (("status", "Issued"), ("reseller", ""), ("customer", "")))
    lo, hi = iso_day(a.get("from", "")), iso_day(a.get("to", ""))
    q = a.get("q", "").strip().lower()
    return [r for r in rows if (not st or str(r.get("status") or "") == st) and in_range(r.get("issued"), lo, hi)
            and (not rs or str(r.get("reseller_name") or "") == rs) and (not cu or str(r.get("customer_name") or "") == cu)
            and (not q or q in str(r.get("customer_name") or "").lower())]


ISSUANCE = {"mtime": None, "data": None}  # the saved upload, cached until the file changes
DATE_FIELDS = ("issued", "expires", "revoked")


def issuance_file():
    return os.path.join(os.path.dirname(SETTINGS_FILE) or ".", "issuance.json")


def forecast_file():
    return os.path.join(os.path.dirname(SETTINGS_FILE) or ".", "forecast.json")


def issuance_data():
    """The last uploaded issuance report, kept in data/issuance.json until it is replaced or purged; None if none."""
    try:
        mtime = os.path.getmtime(issuance_file())
    except OSError:
        ISSUANCE.update(mtime=None, data=None)
        return None
    if ISSUANCE["mtime"] != mtime:
        with open(issuance_file(), encoding="utf-8") as f:
            data = json.load(f)
        for r in data["rows"]:
            for k in DATE_FIELDS:
                if isinstance(r.get(k), str):
                    try:
                        r[k] = datetime.fromisoformat(r[k])
                    except ValueError:
                        pass
        ISSUANCE.update(mtime=mtime, data=data)
    return ISSUANCE["data"]


@app.get("/issuance")
@login_required
def issuance_report():
    rep = issuance_data()
    if not rep:
        return render_template("issuance.html", msg=request.args.get("msg"))
    basis = request.args.get("basis") if request.args.get("basis") in ("profile", "sans") else "profile"
    rows = report_filters(rep["rows"], request.args)
    # reports uploaded before additional SANs could be priced on their own have no price without them
    extra = "exclude" if request.args.get("extra") == "exclude" and all("price_profile_excl" in r for r in rows) else "include"
    customers, key = issuance.summarize(rows, basis, extra)
    opts = {"status": sorted({str(r.get("status")) for r in rep["rows"] if r.get("status")}),
            "reseller": sorted({str(r.get("reseller_name")) for r in rep["rows"] if r.get("reseller_name")}, key=str.lower)}
    stats = {"count": len(rows), "total": sum(c["total"] for c in customers), "missing": sum(c["missing"] for c in customers),
             "dups": sum(r["wildcard_dup"] for r in rows)}
    return render_template("issuance.html", rep=rep, customers=customers, key=key, basis=basis, extra=extra, opts=opts, stats=stats,
                           a=request.args, status=request.args.get("status", "Issued"), msg=request.args.get("msg"))


@app.post("/issuance")
@login_required
def issuance_upload():
    f = request.files.get("file")
    if not f or not f.filename.lower().endswith(".xlsx"):
        return render_template("issuance.html", rep=None, error="Choose the issuance export as an .xlsx file.")
    try:
        rows = issuance.read_xlsx(f.stream)
        cfg = pricing()
        table, cur, warn = load_prices(cfg)
    except ValueError as e:
        return render_template("issuance.html", rep=None, error=str(e))
    except requests.RequestException as e:
        return render_template("issuance.html", rep=None, error=f"Could not load price lists from SPP: {e}")
    issuance.compute(rows, lambda name, code, group: table.get(group.lower(), {}).get(code),
                     [s["name"] for s in cfg["special"]], cfg["own_account"])
    write_private_json(issuance_file(), {"name": f.filename, "uploaded": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                         "by": session["user"], "cur": cur, "warn": warn, "rows": rows})
    app.logger.info("issuance data replaced with %s by %s: %d rows", f.filename, session["user"], len(rows))
    return redirect(url_for("issuance_report"))


@app.post("/issuance/purge")
@login_required
def issuance_purge():
    try:
        os.remove(issuance_file())
    except FileNotFoundError:
        pass
    app.logger.info("issuance data purged by %s", session["user"])
    return redirect(url_for("issuance_report", msg="Issuance data deleted."))


@app.get("/issuance/download")
@login_required
def issuance_download():
    rep = issuance_data()
    if not rep:
        abort(404)
    buf = io.BytesIO()
    issuance.write_xlsx(report_filters(rep["rows"], request.args), buf)
    name = rep["name"].rsplit(".", 1)[0] + "_report.xlsx"
    return Response(buf.getvalue(), mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f"attachment; filename=\"{quote(name)}\""})


def monthly_issued(rows, customer="", months=12):
    """Certificates issued per month (any status: by issue date) for the last `months` months of the data."""
    counts = {}
    for r in rows:
        m = issuance.month(r.get("issued"))
        if m and (not customer or str(r.get("customer_name") or "") == customer):
            counts[m] = counts.get(m, 0) + 1
    last = max((issuance.month(r.get("issued")) for r in rows if r.get("issued")), default="")
    if not last:
        return []
    y, mo = int(last[:4]), int(last[5:7])
    keys = []
    for _ in range(months):
        keys.append(f"{y:04d}-{mo:02d}")
        y, mo = (y - 1, 12) if mo == 1 else (y, mo - 1)
    return [(k, counts.get(k, 0)) for k in reversed(keys)]


def yearly_issued(rows, customer="", years=()):
    """Jan-Dec counts per year ("YYYY"), counted like monthly_issued; months outside the data (before its first or
    after its latest issue month) are None, so they draw no bar and stay out of the average."""
    counts, ms = {}, set()
    for r in rows:
        m = issuance.month(r.get("issued"))
        if m:
            ms.add(m)
        if m and (not customer or str(r.get("customer_name") or "") == customer):
            counts[m] = counts.get(m, 0) + 1
    first, last = min(ms, default=""), max(ms, default="")
    return {y: [counts.get(k, 0) if first <= k <= last else None for k in (f"{y}-{mo:02d}" for mo in range(1, 13))]
            for y in years}


def compare_years(values, comparable):
    """The first `cy` value that is a comparable year, as a list; anything else is ignored."""
    return [v for v in values if v in comparable][:1]


def avg(counts):
    """Mean of the months that have a count (None = not in the data yet), to 1 decimal."""
    vals = [c for c in counts if c is not None]
    return round(sum(vals) / len(vals), 1) if vals else 0


@app.template_filter("dict_without")
def dict_without(d, key):
    return {k: v for k, v in d.items() if k != key}


@app.template_filter("label")
def label(v):
    return TERMS.get(v) or PLANS.get(v) or v


@app.template_filter("scm_url")
def scm_url(v):
    base = "https://cert-manager.com/customer/"
    return v if v.startswith(base) else base + quote(v, safe="")


@app.template_filter("dmy")
def dmy(v):
    d = iso_day(v)
    return d.strftime("%d/%m/%Y") if d else v


@app.template_filter("money")
def money(v):
    return f"{v:,.2f}".replace(",", "\u00a0").replace(".", ",") if isinstance(v, (int, float)) else (v or "")


# ---------- dashboard ----------
def leaves(tree):
    for c in (tree or {}).get("children") or []:
        yield from (leaves(c) if c.get("children") else [c])


def future_estimate(customers, subs, table, special, now):
    """Renewal income of all active subscriptions, assumed to renew, by end_date: {"month"|"quarter"|"year": [(period, subs, amount)]},
    plus how many products had no price. subs: {customer id: [subscription]}; price = current_total x list price."""
    views, missing = {"month": {}, "quarter": {}, "year": {}}, 0
    for c in customers:
        group = issuance.price_group(c.get("name"), "", special, "").lower()
        for s in subs.get(c.get("id")) or []:
            try:
                end = datetime.fromisoformat(s.get("end_date"))
            except (TypeError, ValueError):
                continue
            end = end if end.tzinfo else end.replace(tzinfo=timezone.utc)
            if s.get("state") != "ACTIVE" or end <= now:
                continue
            items = [(i.get("product"), num(i.get("current_total", i.get("total"))))  # the list endpoint sends "total"
                     for i in s.get("items_as_list") or [x for x in leaves(s.get("items")) if x.get("product")]]
            items = [(p, n) for p, n in items if n and n > 0]
            if not items:
                continue
            amount = 0.0
            for p, n in items:
                price = table.get(group, {}).get(p)
                missing += price is None
                amount += n * (price or 0)
            for view, key in (("month", f"{end:%Y-%m}"), ("quarter", f"{end.year} Q{(end.month - 1) // 3 + 1}"),
                              ("year", str(end.year))):
                cnt, amt = views[view].get(key, (0, 0.0))
                views[view][key] = (cnt + 1, amt + amount)
    return {v: [(k, *d[k]) for k in sorted(d)] for v, d in views.items()}, missing


def inventory_values(items, used, prices):
    """Set cap, used, over and cap_value / over_value (x list price) on each inventory item, from SPP's usage figures.
    used: {product: {used, capacity, overage}}, prices: {product: price}; either None when SPP could not give them.
    Returns the priced totals and what was missing."""
    t = {"cap_value": None, "over_value": None, "no_usage": False, "no_price": False}  # None: nothing priced, shown blank
    for i in items:
        u, price = (used or {}).get(i.get("product")), (prices or {}).get(i.get("product"))
        cap = num(i.get("current_total")) if u is None else u["capacity"]  # no usage figures: show what is owned
        over = (u or {}).get("overage") or None  # 0 overage shows blank
        i.update(cap=cap, used=None if u is None else u["used"], over=over,
                 cap_value=None if price is None or cap is None else cap * price,
                 over_value=None if price is None or over is None else over * price)
        t["no_usage"] |= i["used"] is None
        t["no_price"] |= price is None
        for k in ("cap_value", "over_value"):
            if i[k] is not None:
                t[k] = (t[k] or 0) + i[k]
    return t


LOAD_ERROR = "The estimate could not be loaded from SPP. Check the connection in Settings and try again."


def load_forecast():
    """Everything the dashboard estimate card shows; reads every customer's subscriptions from SPP."""
    try:
        customers = all_pages("/customers")

        def fetch(c):
            r = spp.call("GET", f"/customers/{quote(str(c.get('id')), safe='')}/servicesubscriptions")
            r.raise_for_status()
            return rows_of(r.json())

        with ThreadPoolExecutor(max_workers=6) as pool:
            subs = {c.get("id"): rows for c, rows in zip(customers, pool.map(fetch, customers))}
        cfg = pricing()
        table, cur, warn = load_prices(cfg)
    except (requests.RequestException, ValueError) as e:
        app.logger.warning("future estimate failed: %s", e)
        return {"error": LOAD_ERROR}
    views, missing = future_estimate(customers, subs, table, [s["name"] for s in cfg["special"]], datetime.now(timezone.utc))
    return {"views": views, "missing": missing, "cur": cur,
            "warn": [w for w in warn if f"'{issuance.RESELLER_GROUP}'" not in w and f"({issuance.RESELLER_GROUP})" not in w]}


def forecast_cached():
    """The saved estimate, or None when there is none or it is unreadable."""
    try:
        with open(forecast_file(), encoding="utf-8") as f:
            fc = json.load(f)
        return fc if datetime.fromisoformat(fc["updated"]).tzinfo else None  # naive time: cannot age it, so no cache
    except (OSError, ValueError, KeyError, TypeError):
        return None


def forecast(refresh=False):
    """What the estimate card shows: the saved copy, reloaded from SPP when asked, missing or over 24 h old."""
    fc = forecast_cached()
    if not refresh and fc and datetime.now(timezone.utc) - datetime.fromisoformat(fc["updated"]) <= timedelta(hours=24):
        return fc
    new = load_forecast()
    if "error" in new:
        return {**fc, **new} if fc else new
    new = {"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), **new}
    write_private_json(forecast_file(), new)
    return new


@app.get("/dashboard")
@login_required
def dashboard():
    rep, ic = issuance_data(), request.args.get("ic", "")
    monthly = monthly_issued(rep["rows"], ic) if rep else []
    custs = sorted({str(r.get("customer_name")) for r in rep["rows"] if r.get("customer_name")}, key=str.lower) if rep else []
    years = sorted({issuance.month(r.get("issued"))[:4] for r in rep["rows"] if r.get("issued")} - {""}, reverse=True) if rep else []
    cy = compare_years(request.args.getlist("cy"), years[1:])
    shown = yearly_issued(rep["rows"], ic, [years[0]] + sorted(cy, reverse=True)) if cy else {}
    fc = forecast_cached()  # a plain visit shows the saved copy at any age and never calls SPP
    if request.args.get("forecast"):
        fc = {**(fc or {}), "error": LOAD_ERROR} if request.args.get("failed") else forecast()
    return render_template("dashboard.html", rep=rep, monthly=monthly, ic=ic, custs=custs, fc=fc, years=years[1:], cy=cy,
                           shown={y: (c, avg(c)) for y, c in shown.items()}, mavg=avg([c for _, c in monthly]))


@app.post("/dashboard/forecast")
@login_required
def dashboard_forecast():
    failed = "error" in forecast(refresh=True)
    return redirect(url_for("dashboard", forecast=1, failed=1) if failed else url_for("dashboard", forecast=1))


# ---------- bulk ----------
def job(label, path, body):
    return {"label": label, "method": "POST", "path": path, "json": body}


def dt(v):
    """The API wants an ISO date-time. Accept that, or a date as 2026-11-25, 11/25/2026 (Excel, US) or 25.11.2026
    (Excel, Finnish); a time after the date is ignored. Returns None when the value is not a date."""
    v = v.strip()
    if "T" in v:
        try:
            return v if datetime.fromisoformat(v) else None
        except ValueError:
            return None
    for f in ("%Y-%m-%d", "%m/%d/%Y", "%d.%m.%Y"):
        try:
            return datetime.strptime(v.split(" ")[0], f).strftime("%Y-%m-%dT00:00:00Z")
        except ValueError:
            pass
    return None


def form_dt(v):
    """Form start dates are dd/mm/yyyy only, so 12/25/2026 is rejected instead of read as a US date."""
    try:
        return datetime.strptime(v.strip(), "%d/%m/%Y").strftime("%Y-%m-%dT00:00:00Z")
    except ValueError:
        return None


def parse_subs(rows, dt=dt):
    jobs, errs = [], []
    for n, r in enumerate(rows, 2):  # line 1 is the header
        cid = r.pop("customer_id", "")
        sr = {"term": "ONE_YEAR", "plan": "ENTERPRISE_NO_CLM", "autorenew": "false", **{k: v for k, v in r.items() if v}}
        if not cid:
            errs.append((n, "customer_id missing"))
        elif set(sr) - SUB_FIELDS:
            errs.append((n, f"unknown column(s): {', '.join(sorted(set(sr) - SUB_FIELDS))}"))
        elif sr["term"] not in TERMS:
            errs.append((n, f"bad term {sr['term']}"))
        elif sr["plan"] not in PLANS:
            errs.append((n, f"bad plan {sr['plan']}"))
        elif "start_date" in sr and not dt(sr["start_date"]):
            errs.append((n, f"bad start_date {sr['start_date']}, use e.g. 2026-11-25"))
        else:
            sr["autorenew"] = sr["autorenew"].lower() in ("true", "1", "yes")
            if "start_date" in sr:
                sr["start_date"] = dt(sr["start_date"])
            svc = {"service_type": "SCM_ENTERPRISE"}
            if "eula_recipient_email" in sr:
                svc["eula_recipient_email"] = sr.pop("eula_recipient_email")
            jobs.append({**job(f"line {n}: customer {cid}", f"/customers/{quote(cid, safe='')}/servicesubscriptions",
                                {"service_request": svc, **sr}), "customer_id": cid})
    return jobs, errs


def parse_inv(rows, dt=dt):
    # One row per product; rows with the same customer, subscription, term, start date and reference become one order.
    groups, errs, skipped = {}, [], []
    for n, r in enumerate(rows, 2):
        cid, sid = r.pop("customer_id", ""), r.pop("subscription_id", "")
        extra = {k for k, v in r.items() if v} - INV_FIELDS
        meta = tuple(r.get(k, "") for k in ("term", "start_date", "reference_id"))
        prod, qty = r.get("product", "").upper(), r.get("quantity", "")
        if not (cid and sid):
            errs.append((n, "customer_id and subscription_id are required"))
        elif extra:
            errs.append((n, f"unknown column(s): {', '.join(sorted(extra))}"))
        elif meta[0] and meta[0] not in TERMS:
            errs.append((n, f"bad term {meta[0]}"))
        elif meta[1] and not dt(meta[1]):
            errs.append((n, f"bad start_date {meta[1]}, use e.g. 2026-11-25"))
        elif qty.strip("0") == "":  # 0 or blank: a product left at 0 in the template CSV, nothing to buy
            skipped.append((n, f"{prod or 'product'}: quantity 0, not sent"))
        elif prod not in PRODUCTS:
            errs.append((n, f"bad product {prod or '(empty)'}"))
        elif not qty.isdigit() or int(qty) < 1:
            errs.append((n, f"quantity must be a whole number above 0, got {qty or '(empty)'}"))
        else:
            meta = (meta[0], dt(meta[1]) if meta[1] else "", meta[2])  # same date in any format -> one order
            groups.setdefault((cid, sid, meta), []).append({"product": prod, "current_total": int(qty)})
    jobs = []
    for (cid, sid, (term, start, ref)), items in groups.items():
        body = {"items_as_list": items}
        body.update({k: v for k, v in (("term", term), ("start_date", start), ("reference_id", ref)) if v})
        jobs.append(job(f"customer {cid} / subscription {sid} ({len(items)} items)",
                        f"/customers/{quote(cid, safe='')}/servicesubscriptions/{quote(sid, safe='')}/inventory", body))
    return jobs, errs, skipped


KINDS = {"subscriptions": parse_subs, "inventory": parse_inv}


def log_order(entry):
    """One JSON line per order sent to SPP, in data/orders.log next to the settings, and in the container log."""
    line = json.dumps(entry, ensure_ascii=False, default=str)
    app.logger.info("order %s", line)
    try:
        path = os.path.join(os.path.dirname(SETTINGS_FILE) or ".", "orders.log")
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError as e:  # the order is already placed; a log failure must not hide its result
        app.logger.error("could not write the order log: %s", e)


def run(jobs, user, kind):
    out = []
    for j in jobs:
        try:
            r = spp.call(j["method"], j["path"], json=j["json"])
            out.append({"row": j["label"], "status": r.status_code, "ok": r.status_code < 300, "detail": r.text[:300],
                        # SPP returns the created object's URI in Location; its id is the last segment
                        "new_id": (r.headers.get("Location") or "").rstrip("/").rsplit("/", 1)[-1] if r.status_code < 300 else "",
                        "customer_id": j.get("customer_id"), "body": j["json"]})
        except requests.RequestException as e:  # a POST that timed out may still have applied: check before re-running
            out.append({"row": j["label"], "status": "error", "ok": False, "detail": str(e)})
        log_order({"time": datetime.now(timezone.utc).isoformat(timespec="seconds"), "user": user, "kind": kind,
                   "order": j["label"], "request": f'{j["method"]} {j["path"]}', "body": j["json"],
                   "status": out[-1]["status"], "ok": out[-1]["ok"], "response": out[-1]["detail"]})
    return out


def add_future_totals(jobs, errs):
    """Turn each item's bought quantity into the totals SPP wants. current_total and total are held this term + bought:
    SPP answers 400 "Total can not be less than previous total for order." to a lower total (issue #135).
    future_total (held next term) is also a total, held next term + bought; without auto-renew it must be 0."""
    for j in list(jobs):
        try:  # shortcut: two GETs per order; fine for the form and normal CSVs, batch them if uploads get large
            r = spp.call("GET", j["path"].removesuffix("/inventory"))
            r.raise_for_status()
            j["renews"] = (r.json() or {}).get("autorenew") is not False  # shown on the preview; not sent
            r = spp.call("GET", j["path"])
            r.raise_for_status()
            tree = list(leaves((r.json() or {}).get("items")))
        except (requests.RequestException, ValueError, AttributeError) as e:
            errs.append((j["label"], f"skipped, the subscription or its inventory could not be read: {e}"))
            jobs.remove(j)
            continue
        # shown on the preview; not sent
        j["held_now"] = {leaf.get("product"): leaf.get("current_total") or 0 for leaf in tree}
        j["held"] = {leaf.get("product"): leaf.get("future_total") or 0 for leaf in tree}
        j["bought"] = {it["product"]: it["current_total"] for it in j["json"]["items_as_list"]}
        for it in j["json"]["items_as_list"]:
            bought = it["current_total"]
            it["current_total"] = it["total"] = j["held_now"].get(it["product"], 0) + bought  # SPP demands total too
            it["future_total"] = j["held"].get(it["product"], 0) + bought if j["renews"] else 0


def cost(amount, currency):
    """'<amount> <currency>', or '' when there is no amount (0 is a price)."""
    return "" if amount in (None, "") else f"{amount} {currency or ''}".strip()


def add_prices(jobs):
    """Ask SPP what each inventory order would cost (its preview call places no order)."""
    if len(jobs) > 20:  # shortcut: one API call per order, so big CSV uploads skip prices; batch them if needed
        for j in jobs:
            j["price_error"] = "Prices are shown for up to 20 orders at a time."
        return
    for j in jobs:
        try:
            r = spp.call("POST", j["path"].removesuffix("/inventory") + "/preview", json=j["json"])
            if not r.ok:
                j["price_error"] = f"SPP answered {r.status_code}: {r.text[:200]}"
                continue
            d = r.json()
            pv = d.get("preview") if isinstance(d, dict) else None
            cards, head, items = [], [], {}  # cards: (label, amount, invoice date); items: product -> one cell per head
            if isinstance(pv, dict):  # the live shape; wins over periods so a price is never shown twice
                cards, head = [("Price now", cost(pv.get("amount"), pv.get("currency")), pv.get("date"))], ["Quantity", "Price now"]
                for leaf in leaves(pv["items"] if isinstance(pv.get("items"), dict) else None):
                    if c := cost(leaf.get("amount"), pv.get("currency")):  # lines have no currency of their own
                        items[leaf.get("product")] = [leaf.get("quantity"), c]
            elif isinstance(d, dict):  # documented, unverified: only the periods SPP returned
                ps = [(l, d[f]) for l, f in (("Cost this period", "current_period"), ("Cost per next term", "future_period"))
                      if isinstance(d.get(f), dict)]
                cards, head = [(l, cost(p.get("amount"), p.get("currency")), None) for l, p in ps], [l for l, _ in ps]
                for i, (_, p) in enumerate(ps):
                    for leaf in leaves(p["items"] if isinstance(p.get("items"), dict) else None):
                        if c := cost(leaf.get("amount"), p.get("currency")):
                            items.setdefault(leaf.get("product"), [""] * len(ps))[i] = c
            if not (any(a for _, a, _ in cards) or items):  # never the silent "-"
                app.logger.warning("Preview price unreadable, response keys: %s",
                                   sorted(d) if isinstance(d, dict) else type(d).__name__)
                j["price_error"] = "SPP answered, but no price could be read."
                j["price_raw"] = r.text[:1500]  # shown on the page so the real shape can be read
                continue
            j["price"] = {"cards": cards, "head": head, "lines": items}
        except (requests.RequestException, ValueError) as e:  # never block the preview on the price
            j["price_error"] = f"Could not get the price: {e}"


CSV_REQUIRED = {"subscriptions": ["customer_id"], "inventory": ["customer_id", "subscription_id", "product", "quantity"]}


def read_csv(raw):
    """(column names, rows) of an uploaded CSV. Other people's Excel saves ';' (Finnish settings) or tab separated
    files, Windows-1252 text and headers like "Customer ID": find the separator, fall back to cp1252, normalise names."""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")
    rd = csv.DictReader(io.StringIO(text), delimiter=max(",;\t", key=text.split("\n", 1)[0].count))
    cols = rd.fieldnames = [re.sub(r"[\s\-]+", "_", (h or "").strip().lower()) for h in rd.fieldnames or []]
    return cols, [{k: (v or "").strip() for k, v in r.items() if k} for r in rd]


@app.get("/bulk/<kind>")
@login_required
def bulk_form(kind):
    if kind not in KINDS:
        abort(404)
    return render_template("bulk.html", kind=kind, customer_id=request.args.get("customer_id", ""),
                           subscription_id=request.args.get("subscription_id", ""))


@app.post("/bulk/<kind>/preview")
@login_required
def bulk_preview(kind):
    if kind not in KINDS:
        abort(404)
    f, form = request.files.get("file"), request.form
    if f and f.filename and (request.content_length or 0) > MAX_CSV_BYTES:  # the app-wide limit is 32 MB for Excel
        return render_template("bulk.html", kind=kind, error=f"CSV files can be at most {MAX_CSV_BYTES // 1024 // 1024} MB.")
    if f and f.filename:
        cols, rows = read_csv(f.read())
        missing = [c for c in CSV_REQUIRED[kind] if c not in cols]
        if missing:  # say what the file has, instead of one "customer_id missing" per row
            return render_template("bulk.html", kind=kind, error=f"The file has no column named {', '.join(missing)}. "
                                   f"Columns found: {', '.join(cols) or '(none)'}. Check the first line (header) of the file.")
    elif kind == "subscriptions":  # up to MAX_FORM_SUBS orders typed into the form, one value per field each
        cols = {k: form.getlist(k) for k in ("customer_id", *SUB_FIELDS)}
        n = len(cols["customer_id"])
        if not 1 <= n <= MAX_FORM_SUBS:
            return render_template("bulk.html", kind=kind, error=f"Add 1 to {MAX_FORM_SUBS} subscriptions at a time.")
        rows = [{k: (v[i] if i < len(v) else "").strip() for k, v in cols.items()} for i in range(n)]
    else:
        base = {k: form.get(k, "").strip() for k in ("customer_id", "subscription_id", "term", "start_date", "reference_id")}
        rows = [{**base, "product": p, "quantity": form["qty_" + p].strip()} for p in PRODUCTS if form.get("qty_" + p, "").strip()]
        if not rows:
            return render_template("bulk.html", kind=kind, error="Enter a quantity for at least one product.")
    if len(rows) > MAX_ROWS:
        return render_template("bulk.html", kind=kind, error=f"Max {MAX_ROWS} rows per upload, got {len(rows)}.")
    is_form = not (f and f.filename)
    # the form takes dd/mm/yyyy only; CSVs keep dt()'s formats, where 05/06/2026 is US
    jobs, errs, *rest = KINDS[kind](rows, form_dt if is_form else dt)  # parse_inv also returns rows skipped for quantity 0
    skipped = rest[0] if rest else []
    if is_form:
        errs = [(n, m.replace("e.g. 2026-11-25", "e.g. 25/11/2026")) for n, m in errs]
    if kind == "subscriptions" and not (f and f.filename):  # parsers count CSV lines (header = 1); the form counts entries
        errs = [(f"Subscription {n - 1}", m) for n, m in errs]
        for j in jobs:
            j["label"] = re.sub(r"^line (\d+)", lambda m: f"Subscription {int(m[1]) - 1}", j["label"])
    names = customer_names()  # show who each order is for on the preview and in the order log
    for j in jobs:
        j["label"] = re.sub(r"customer (\S+)", lambda m: f"customer {m[1]} ({names[m[1]]})" if names.get(m[1]) else m[0],
                            j["label"], count=1)
    if kind == "inventory":
        add_future_totals(jobs, errs)
        add_prices(jobs)
    prune()
    token = secrets.token_urlsafe(16)
    STORE[token] = {"user": session["user"], "kind": kind, "jobs": jobs, "errs": errs, "skipped": skipped, "t": time.time()}
    # Redirect to a GET page, so the browser's Back and refresh show it again instead of resubmitting the form.
    return redirect(url_for("bulk_preview_page", kind=kind, token=token))


@app.get("/bulk/<kind>/preview/<token>")
@login_required
def bulk_preview_page(kind, token):
    s = STORE.get(token)
    if s and s["user"] == session["user"]:
        return render_template("bulk.html", kind=s["kind"], jobs=s["jobs"], errs=s["errs"], skipped=s["skipped"], token=token)
    r = RESULTS.get(token)
    if r and r["user"] == session["user"]:  # already submitted (e.g. Back after Confirm): show what happened
        return redirect(url_for("bulk_results_page", kind=r["kind"], token=token))
    if kind not in KINDS:
        abort(404)
    return render_template("bulk.html", kind=kind, error="That preview has expired (previews are kept for an hour). Please start again.")


@app.post("/bulk/run")
@login_required
def bulk_run():
    token = request.form.get("token", "")
    s = STORE.pop(token, None)  # pop: a double click or refresh cannot run the batch twice
    if not s or s["user"] != session["user"]:
        abort(400)
    res = run(s["jobs"], s["user"], s["kind"])
    RESULTS[token] = {"user": s["user"], "kind": s["kind"], "rows": res, "t": time.time()}
    app.logger.info("bulk %s by %s: %d ok, %d failed", s["kind"], s["user"],
                    sum(r["ok"] for r in res), sum(not r["ok"] for r in res))
    return redirect(url_for("bulk_results_page", kind=s["kind"], token=token))


@app.get("/bulk/<kind>/results/<token>")
@login_required
def bulk_results_page(kind, token):
    r = RESULTS.get(token)
    if not r or r["user"] != session["user"]:
        if kind not in KINDS:
            abort(404)
        return render_template("bulk.html", kind=kind, error="Those results have expired (they are kept for an hour).")
    return render_template("bulk.html", kind=r["kind"], results=r["rows"], token=token)


@app.get("/bulk/results/<token>.csv")
@login_required
def bulk_results(token):
    s = RESULTS.get(token)
    if not s or s["user"] != session["user"]:
        abort(404)
    return csv_response(s["rows"], ["row", "status", "ok", "detail"], "results.csv")


INVENTORY_TEMPLATE_PRODUCTS = ["PUB_SSL_OV_SDC", "PUB_SSL_OV_MDC2", "PUB_SSL_OV_MDC", "PUB_SSL_OV_MDC4", "PUB_SSL_OV_WC"]


@app.get("/bulk/subscriptions/template.csv")
@login_required
def subscriptions_template():
    cols = ["customer_id", "term", "autorenew", "plan", "start_date", "reference_id", "eula_recipient_email"]
    ex = {"customer_id": "12345", "term": "ONE_YEAR", "autorenew": "true", "plan": "ENTERPRISE_NO_CLM",
          "start_date": "2026-12-01", "reference_id": "PO-1001", "eula_recipient_email": "name@example.com"}
    return csv_response([ex], cols, "subscriptions_template.csv")


@app.get("/bulk/results/<token>/inventory.csv")
@login_required
def bulk_inventory_template(token):
    """Add inventory CSV for the subscriptions just created: one row per product, quantity 0 to fill in."""
    s = RESULTS.get(token)
    if not s or s["user"] != session["user"]:
        abort(404)
    rows = [{"customer_id": r["customer_id"], "subscription_id": r["new_id"], "product": p, "quantity": 0}
            for r in s["rows"] if r["ok"] and r.get("new_id") for p in INVENTORY_TEMPLATE_PRODUCTS]
    return csv_response(rows, ["customer_id", "subscription_id", "product", "quantity"], "inventory_import.csv")
