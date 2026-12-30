import os
import tempfile
os.environ.update(SECRET_KEY="x", APP_USER="u", APP_PASSWORD="p", SPP_ACCOUNT_ID="123", SPP_CLIENT_ID="i",
                  SPP_CLIENT_SECRET="s", COOKIE_SECURE="0", SETTINGS_FILE=os.path.join(tempfile.mkdtemp(), "settings.json"))
import csv
import io
import json
import re
import time
import pytest
import app as a


@pytest.fixture(autouse=True)
def no_customer_lookup(monkeypatch):
    monkeypatch.setattr(a, "customer_names", lambda: {})  # tests that need names set their own
    monkeypatch.setattr(a, "must_change", lambda name: False)  # the forced first-login change has its own test


def test_subs_parse():
    jobs, errs = a.parse_subs([
        {"customer_id": "7", "term": "TWO_YEARS", "autorenew": "false", "plan": "ENTERPRISE_NO_CLM"},
        {"customer_id": "", "term": "ONE_YEAR"},
        {"customer_id": "8", "term": "BAD"},
        {"customer_id": "9/../x", "foo": "1"},
    ])
    assert len(jobs) == 1 and jobs[0]["json"] == {"service_request": {"service_type": "SCM_ENTERPRISE"},
                                                  "term": "TWO_YEARS", "autorenew": False, "plan": "ENTERPRISE_NO_CLM"}
    assert [n for n, _ in errs] == [3, 4, 5]


def test_inventory_groups_and_encodes():
    jobs, errs, skipped = a.parse_inv([
        {"customer_id": "7", "subscription_id": "s/1", "product": "PUB_SSL_DV_SDC", "quantity": "5", "term": "ONE_YEAR"},
        {"customer_id": "7", "subscription_id": "s/1", "product": "pub_ssl_ev_mdc", "quantity": "2", "term": "ONE_YEAR",
         "start_date": "2027-01-01"},
        {"customer_id": "7", "subscription_id": "s/1", "product": "NOPE", "quantity": "1"},
        {"customer_id": "7", "subscription_id": "s/1", "product": "PRIV_SSL", "quantity": "0"},
        {"customer_id": "7", "subscription_id": "s/1", "product": "PRIV_SSL", "quantity": "1", "colour": "x"},
    ])
    assert [n for n, _ in errs] == [4, 6] and [n for n, _ in skipped] == [5] and len(jobs) == 2  # qty 0: skipped, not an error
    assert jobs[0]["json"] == {"items_as_list": [{"product": "PUB_SSL_DV_SDC", "current_total": 5}], "term": "ONE_YEAR"}
    assert jobs[1]["json"]["start_date"] == "2027-01-01T00:00:00Z"
    assert "s%2F1" in jobs[0]["path"]


def test_eula_goes_into_service_request():
    jobs, _ = a.parse_subs([{"customer_id": "7", "eula_recipient_email": "x@y.z", "start_date": "2027-01-01"}])
    assert jobs[0]["json"] == {"service_request": {"service_type": "SCM_ENTERPRISE", "eula_recipient_email": "x@y.z"},
                               "start_date": "2027-01-01T00:00:00Z", "term": "ONE_YEAR", "plan": "ENTERPRISE_NO_CLM", "autorenew": False}


def test_subscription_defaults():
    jobs, errs = a.parse_subs([{"customer_id": "7"}])
    body = jobs[0]["json"]
    assert not errs and body["term"] == "ONE_YEAR" and body["plan"] == "ENTERPRISE_NO_CLM" and body["autorenew"] is False


def test_dashboard_has_no_customer_report(monkeypatch):
    def boom(*args, **kw): raise AssertionError("SPP called")
    monkeypatch.setattr(a, "all_pages", boom)
    monkeypatch.setattr(a.spp, "call", boom)
    c = a.app.test_client()
    with c.session_transaction() as s:
        s["user"] = "u"
        s["login_at"] = int(time.time())
    r = c.get("/dashboard?uris=acme&csv=1")
    page = r.get_data(as_text=True)
    assert r.status_code == 200 and r.mimetype == "text/html" and "Content-Disposition" not in r.headers
    assert "Customer report" not in page and 'name="uris"' not in page


class FakeResp:
    status_code, text, headers = 201, "{}", {"Location": "https://x/api/v1/partner/1/customers/7/servicesubscriptions/new-1"}


def test_flow_runs_once(monkeypatch):
    calls = []
    monkeypatch.setattr(a.spp, "call", lambda m, p, **kw: calls.append((m, p)) or FakeResp())
    c = a.app.test_client()
    assert c.get("/customers").status_code == 302  # login required
    with c.session_transaction() as s:
        s["csrf"] = "t"
    assert c.post("/login", data={"user": "u", "password": "p", "csrf": "t"}).status_code == 302
    with c.session_transaction() as s:
        s["csrf"] = "t"
    r = c.post("/bulk/subscriptions/preview", data={"csrf": "t", "file": (io.BytesIO(b"customer_id,term\n7,ONE_YEAR\n"), "a.csv")}, follow_redirects=True)
    token = r.get_data(as_text=True).split('name="token" value="')[1].split('"')[0]
    assert not calls  # preview sends nothing
    assert c.post("/bulk/run", data={"csrf": "t", "token": token}, follow_redirects=True).status_code == 200
    assert c.post("/bulk/run", data={"csrf": "t", "token": token}, follow_redirects=True).status_code == 400  # no double run
    assert calls == [("POST", "/customers/7/servicesubscriptions")]
    assert c.post("/bulk/run", data={"token": token}, follow_redirects=True).status_code == 400  # csrf enforced
    assert c.get("/dashboard").status_code == 200


OLD_PRODUCTS = set("""PUB_SSL_ALL_FLEX PUB_SSL_OVEV_FLEX PUB_SSL_DV_FLEX PUB_SSL_OV_FLEX PUB_SSL_EV_FLEX
PUB_SSL_DV_SDC PUB_SSL_DV_MDC PUB_SSL_DV_WC PUB_SSL_OV_SDC PUB_SSL_OV_MDC PUB_SSL_OV_MDC2 PUB_SSL_OV_MDC4 PUB_SSL_OV_WC
PUB_SSL_EV_SDC PUB_SSL_EV_MDC PUB_SSL_QWAC_SDC PUB_SSL_QWAC_MDC PUB_SSL_QWAC_PSD2_SDC PUB_SSL_QWAC_PSD2_MDC
PUB_DOMAIN_FLEX PUB_DOMAIN_DV PUB_DOMAIN_OV PUB_DOMAIN_EV PUB_DOMAIN_QWAC PUB_DOMAIN_QWAC_PSD2
PUB_SMIME_MV_OV PUB_SMIME_MV PUB_SMIME_OV PUB_CS_OV_EV PUB_CS_OV PUB_CS_EV PUB_MC_VMC PUB_MC_CMC PUB_VMC_AD PUB_CMC_AD
PRIV_SSL PRIV_SSL_SINGLE PRIV_SSL_MULTI PRIV_SSL_WC PRIV_CLIENT PRIV_CS PRIV_DEVICE PRIV_CLIENT_DEVICE_FLEX PRIV_CERT_FLEX
PRIV_CAS PRIV_TRIAL_CAS PRIV_PQC_CAS CLM CLM_STD CLM_PREMIER CLM_ENTERPRISE PUB_CLM PRIV_CLM SSL_CLM NON_SSL_CLM
PUB_SSL_CLM PRIV_SSL_CLM PUB_CLIENT_CLM PRIV_CLIENT_CLM PUB_CS_CLM PRIV_CS_CLM PUB_DEVICE_CLM PRIV_DEVICE_CLM
PUB_MARK_CLM PRIV_MARK_CLM""".split())


def test_product_groups_cover_spp_enum():
    codes = [c for _, g in a.PRODUCT_GROUPS for c in g]
    assert len(codes) == len(set(codes)) == len(OLD_PRODUCTS) == 65 and set(codes) == OLD_PRODUCTS
    assert [cat for cat, _ in a.PRODUCT_GROUPS][0] == "SSL/TLS" and a.PRODUCT_INFO["PUB_DOMAIN_DV"][0] == "SSL/TLS"
    assert a.PRODUCT_INFO["CLM_STD"][0] == "Automation (CLM)"


def test_ssl_sections_cover_ssl_group():
    codes = [c for _, cs in a.SSL_SECTIONS for c in cs]
    assert len(codes) == len(set(codes)) and set(codes) == set(dict(a.PRODUCT_GROUPS)["SSL/TLS"])


def test_inventory_form_groups_ssl(monkeypatch):
    monkeypatch.setattr(a.spp, "call", lambda *x, **k: FakeResp())
    c = a.app.test_client()
    with c.session_transaction() as s:
        s["user"], s["csrf"] = "u", "t"
        s["login_at"] = int(time.time())
    page = c.get("/bulk/inventory").get_data(as_text=True)
    heads = [page.index(f"<h4>{h}</h4>") for h in ("DV", "OV", "EV", "Qualified", "Flex", "Domain")]
    assert heads == sorted(heads) and page.index("<h4>Domain</h4>") < page.index("S/MIME (email)")
    assert all(page.count(f'name="qty_{code}"') == 1 for code in a.PRODUCTS)


def test_inventory_preview_shows_price(monkeypatch):
    calls = []
    held = {"items": {"children": [{"product": "PUB_SSL", "children": [
        {"product": "PUB_SSL_OV_WC", "current_total": 10, "future_total": 8, "children": []}]}]}}

    class R:
        ok, status_code, text = True, 200, ""
        def __init__(self, body, text=""): self.body, self.text = body, text
        def raise_for_status(self):
            if not self.ok:
                raise a.requests.HTTPError(self.status_code)
        def json(self): return self.body
    line = lambda amount: {"children": [{"product": "PUB_SSL", "level": "FAMILY", "children": [
        {"product": "PUB_SSL_OV_WC", "level": "PRODUCT", "amount": amount, "children": []}]}]}
    price = R({"current_period": {"amount": "120.50", "currency": "EUR", "items": line("45.25")},
               "future_period": {"amount": "300.00", "currency": "EUR", "items": line("100.00")}})
    resp = {"SUB": R({"autorenew": True}), "GET": R(held), "POST": price}
    key = lambda m, p: "SUB" if m == "GET" and not p.endswith("/inventory") else m
    monkeypatch.setattr(a.spp, "call", lambda m, p, **kw: calls.append((m, p, kw.get("json"))) or resp[key(m, p)])
    c = a.app.test_client()
    with c.session_transaction() as s:
        s["user"], s["csrf"] = "u", "t"
        s["login_at"] = int(time.time())
    form = {"csrf": "t", "customer_id": "7", "subscription_id": "9", "qty_PUB_SSL_OV_WC": "3", "qty_PRIV_SSL_WC": "2"}
    page = c.post("/bulk/inventory/preview", data=form, follow_redirects=True).get_data(as_text=True)
    sent = [{"product": "PUB_SSL_OV_WC", "current_total": 13, "future_total": 11, "total": 13},  # 10 / 8 held + 3 bought
            {"product": "PRIV_SSL_WC", "current_total": 2, "future_total": 2, "total": 2}]         # not held yet
    assert [(m, p) for m, p, _ in calls] == [("GET", "/customers/7/servicesubscriptions/9"),
                                            ("GET", "/customers/7/servicesubscriptions/9/inventory"),
                                            ("POST", "/customers/7/servicesubscriptions/9/preview")]  # no order placed
    assert calls[2][2]["items_as_list"] == sent
    assert "OV wildcard" in page and "120.50 EUR" in page and "300.00 EUR" in page and "Confirm and submit" in page
    assert "<td>OV wildcard</td><td class=\"num\">45.25 EUR</td><td class=\"num\">100.00 EUR</td>" in page  # per-item costs
    token = page.split('name="token" value="')[1].split('"')[0]
    assert a.STORE[token]["jobs"][0]["json"]["items_as_list"] == sent  # the confirmed order sends the same totals
    row = lambda code: page.split(f'{code}</small></td>')[1].split("</tr>")[0]  # held now, buy now, total after order
    assert row("PUB_SSL_OV_WC").startswith('<td class="num">10</td><td class="num">3</td><td class="num"><b>13</b></td>')
    assert row("PRIV_SSL_WC").startswith('<td class="num">0</td><td class="num">2</td><td class="num"><b>2</b></td>')

    assert "Show SPP" not in page
    resp["POST"] = R({"foo": 1}, '{"foo": 1}')  # an OK answer we cannot read: say so and show the body
    page = c.post("/bulk/inventory/preview", data=form, follow_redirects=True).get_data(as_text=True)
    assert "SPP answered, but no price could be read" in page and "Confirm and submit" in page
    assert "Show SPP's answer</summary><pre style=\"margin-top:8px;overflow-wrap:anywhere\">{&#34;foo&#34;: 1}</pre></details>" in page
    resp["POST"] = R({}, "x" * 2000)  # cut to the first 1500 characters
    page = c.post("/bulk/inventory/preview", data=form, follow_redirects=True).get_data(as_text=True)
    assert "x" * 1500 in page and "x" * 1501 not in page
    resp["POST"] = R({}, "<script>alert(1)</script>")  # escaped, never run
    page = c.post("/bulk/inventory/preview", data=form, follow_redirects=True).get_data(as_text=True)
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page and "<script>alert(1)</script>" not in page
    resp["POST"] = R({"current_period": {"amount": 0, "currency": "EUR"}})  # zero is a price
    page = c.post("/bulk/inventory/preview", data=form, follow_redirects=True).get_data(as_text=True)
    assert "<b>0 EUR</b>" in page and "no price could be read" not in page and "Show SPP" not in page
    assert "Cost per next term" not in page  # a period SPP did not return gets no card
    for amount, shown in ((12.5, "12.5 EUR"), ("12,50", "12,50 EUR")):  # amounts show as SPP gives them
        resp["POST"] = R({"current_period": {"amount": amount, "currency": "EUR"}})
        page = c.post("/bulk/inventory/preview", data=form, follow_redirects=True).get_data(as_text=True)
        assert f"<b>{shown}</b>" in page and "no price could be read" not in page
    live = ('{"preview":{"date":"2026-12-31","amount":"56.11","items":{"children":[{"friendly_name":"Public Certificates",'
            '"level":"FAMILY","children":[{"friendly_name":"SSL Certificates","level":"TYPE","children":[{"friendly_name":"OV",'
            '"level":"CATEGORY","children":[{"product":"PUB_SSL_OV_SDC","friendly_name":"OV Single Domain Certificate",'
            '"family":"Public Certificates","category":"OV","type":"SSL Certificates","start_date":"2026-12-29",'
            '"end_date":"2027-11-23","order_date":"2026-12-29","amount":"56.11","msrp_amount":"250","quantity":"0.9041096",'
            '"customer":{"id":"<customer id>","name":"<customer name>"},"level":"PRODUCT"}]}]}]}]},"currency":"USD"},'
            '"term":"ONE_YEAR"}')  # SPP's live answer (issue #109), ids and names replaced
    resp["POST"] = R(json.loads(live), live)
    page = c.post("/bulk/inventory/preview", data=form, follow_redirects=True).get_data(as_text=True)
    assert "<span class=\"muted\">Price now</span><b>56.11 USD</b><small class=\"muted\">invoiced 2026-12-31</small>" in page
    assert "<td>OV single domain</td><td class=\"num\">0.9041096</td><td class=\"num\">56.11 USD</td>" in page
    assert "Cost per next term" not in page and "no price could be read" not in page and "Show SPP" not in page
    assert "Confirm and submit" in page
    for body in ('{"preview": "x"}', '{"preview": {}}'):  # a preview we cannot read
        resp["POST"] = R(json.loads(body), body)
        page = c.post("/bulk/inventory/preview", data=form, follow_redirects=True).get_data(as_text=True)
        assert "SPP answered, but no price could be read" in page and "Show SPP's answer" in page
        assert body.replace('"', "&#34;") in page

    class Down(R):
        ok, status_code = False, 500
        def raise_for_status(self): raise a.requests.HTTPError("500 boom")
    resp["POST"] = Down({}, "boom")
    page = c.post("/bulk/inventory/preview", data=form, follow_redirects=True).get_data(as_text=True)
    assert "Price not available" in page and "Confirm and submit" in page and "Show SPP" not in page  # failed price still previews
    resp["GET"] = Down({}, "boom")
    page = c.post("/bulk/inventory/preview", data=form, follow_redirects=True).get_data(as_text=True)
    assert "could not be read" in page and "Confirm and submit" not in page  # never guess the total
    resp["SUB"] = R({"autorenew": False})  # no auto-renew: the inventory is still read for the held total
    page = c.post("/bulk/inventory/preview", data=form, follow_redirects=True).get_data(as_text=True)
    assert "could not be read" in page and "Confirm and submit" not in page
    resp["GET"], calls[:] = R(held), []  # no auto-renew: SPP wants future_total, and it must be 0
    page = c.post("/bulk/inventory/preview", data=form, follow_redirects=True).get_data(as_text=True)
    assert [(m, p) for m, p, _ in calls] == [("GET", "/customers/7/servicesubscriptions/9"),
                                            ("GET", "/customers/7/servicesubscriptions/9/inventory"),
                                            ("POST", "/customers/7/servicesubscriptions/9/preview")]
    assert "Auto-renew is off" in page and "Confirm and submit" in page
    off = [{"product": "PUB_SSL_OV_WC", "current_total": 13, "future_total": 0, "total": 13},  # issue #135: held + bought
           {"product": "PRIV_SSL_WC", "current_total": 2, "future_total": 0, "total": 2}]
    assert calls[2][2]["items_as_list"] == off
    token = page.split('name="token" value="')[1].split('"')[0]
    assert a.STORE[token]["jobs"][0]["json"]["items_as_list"] == off
    resp["GET"], calls[:] = R({"items": {"children": []}}), []  # issue #103: SPP answered 400 "Total should be provided."
    issue = {"csrf": "t", "customer_id": "7", "subscription_id": "9", "term": "ONE_YEAR", "start_date": "08/01/2026",
             "qty_PUB_SSL_OV_SDC": "1", "qty_PUB_SSL_OV_WC": "1"}
    page = c.post("/bulk/inventory/preview", data=issue, follow_redirects=True).get_data(as_text=True)
    body = {"items_as_list": [{"product": "PUB_SSL_OV_SDC", "current_total": 1, "future_total": 0, "total": 1},
                              {"product": "PUB_SSL_OV_WC", "current_total": 1, "future_total": 0, "total": 1}],
            "start_date": "2026-01-08T00:00:00Z", "term": "ONE_YEAR"}
    assert calls[2][2] == body
    token = page.split('name="token" value="')[1].split('"')[0]
    assert a.STORE[token]["jobs"][0]["json"] == body
    assert "Enter a quantity" in c.post("/bulk/inventory/preview", data={**form, "qty_PUB_SSL_OV_WC": "", "qty_PRIV_SSL_WC": ""}, follow_redirects=True).get_data(as_text=True)


def test_settings(monkeypatch, tmp_path):
    monkeypatch.setattr(a, "SETTINGS_FILE", str(tmp_path / "d" / "settings.json"))
    monkeypatch.setattr(a, "SETTINGS", {})
    used = []

    class R:
        ok, status_code, text = True, 200, "[]"
    monkeypatch.setattr(a.SPP, "call", lambda self, m, p, **kw: used.append((self.c("account_id"), self.c("client_secret"))) or R())
    monkeypatch.setattr(a, "price_lists", lambda: [])  # Settings also lists price lists; not what this test counts
    c = a.app.test_client()
    with c.session_transaction() as s:
        s["user"], s["csrf"] = "u", "t"
        s["login_at"] = int(time.time())
    form = {"csrf": "t", "account_id": "acc-2", "client_id": "cid2", "client_secret": "", "action": "test",
            "token_url": "https://auth.example/token", "base_url": "https://api.example/partner"}
    page = c.get("/settings").get_data(as_text=True)
    assert 'value="123"' in page and 'value="i"' in page and '"s"' not in page  # env values shown, secret not
    assert "letters, digits" in c.post("/settings", data={**form, "account_id": "../x"}).get_data(as_text=True)
    assert "https://" in c.post("/settings", data={**form, "base_url": "http://api.example"}).get_data(as_text=True)
    assert "Connection OK" in c.post("/settings", data=form).get_data(as_text=True)
    assert used == [("acc-2", "s")] and a.conf("account_id") == "123"  # blank secret keeps current; test does not save
    c.post("/settings", data={**form, "client_secret": "new-secret", "action": "save"})
    assert a.conf("account_id") == "acc-2" and a.conf("client_secret") == "new-secret" and a.conf("base_url") == "https://api.example/partner"
    assert a.load_settings()["client_id"] == "cid2" and os.stat(a.SETTINGS_FILE).st_mode & 0o077 == 0
    assert "new-secret" not in c.get("/settings").get_data(as_text=True)
    assert a.load_settings()["debug"] is False and 'name="debug" >' in c.get("/settings").get_data(as_text=True)
    c.post("/settings", data={**form, "action": "save", "debug": "on"})
    assert a.load_settings()["debug"] is True and 'name="debug" checked>' in c.get("/settings").get_data(as_text=True)
    c.post("/settings", data={**form, "debug": "on"})  # Test connection does not save the box
    c.post("/settings", data={**form, "action": "save"})
    assert a.load_settings()["debug"] is False


def debug_spp(monkeypatch, tmp_path, debug, answers):
    monkeypatch.setattr(a, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.setattr(a, "SETTINGS", {"debug": debug})
    monkeypatch.setattr(a.time, "sleep", lambda s: None)

    class Tok:
        def raise_for_status(self): pass
        def json(self): return {"access_token": "tok-XYZ", "expires_in": 300}

    class R:
        def __init__(self, status, text): self.status_code, self.text = status, text
    monkeypatch.setattr(a.requests, "post", lambda *x, **k: Tok())
    left = list(answers)
    monkeypatch.setattr(a.requests, "request", lambda *x, **k: R(*left.pop(0)))
    return a.SPP({"client_id": "cid", "client_secret": "sec-ABC", "account_id": "acc", "base_url": "https://api.example"})


def test_debug_off_writes_no_log(monkeypatch, tmp_path):
    assert debug_spp(monkeypatch, tmp_path, False, [(200, "[]")]).call("GET", "/customers").status_code == 200
    assert not (tmp_path / "debug.log").exists()


def test_debug_log_one_line_per_attempt_without_credentials(monkeypatch, tmp_path):
    spp = debug_spp(monkeypatch, tmp_path, True, [(429, "slow"), (200, '[{"id": 1}]'), (201, "x" * (a.DEBUG_MAX_BODY + 5))])
    assert spp.call("GET", "/customers", params={"page": 0}).status_code == 200
    spp.call("POST", "/customers", json={"name": "Äcme"})
    path = tmp_path / "debug.log"
    assert os.stat(path).st_mode & 0o077 == 0
    raw = path.read_text(encoding="utf-8")
    assert "tok-XYZ" not in raw and "sec-ABC" not in raw and "Bearer" not in raw and "cid" not in raw
    lines = [json.loads(l) for l in raw.splitlines()]
    assert [set(l) for l in lines] == [{"time", "method", "path", "params", "body", "status", "response", "truncated"}] * 3
    assert [(l["method"], l["path"], l["params"], l["body"], l["status"]) for l in lines[:2]] == [
        ("GET", "/customers", {"page": 0}, None, 429), ("GET", "/customers", {"page": 0}, None, 200)]
    assert lines[1]["response"] == '[{"id": 1}]' and lines[1]["truncated"] is False
    assert lines[2]["body"] == {"name": "Äcme"} and lines[2]["truncated"] is True and len(lines[2]["response"]) == a.DEBUG_MAX_BODY


def test_multiple_subscriptions_from_form(monkeypatch):
    calls = []
    monkeypatch.setattr(a.spp, "call", lambda m, p, **kw: calls.append(p) or FakeResp())
    c = a.app.test_client()
    with c.session_transaction() as s:
        s["user"], s["csrf"] = "u", "t"
        s["login_at"] = int(time.time())

    def form(n, **over):
        d = {k: [""] * n for k in ("customer_id", *a.SUB_FIELDS)}
        d["customer_id"] = [str(100 + i) for i in range(n)]
        d.update(over)
        return {"csrf": "t", **d}
    page = c.post("/bulk/subscriptions/preview", data=form(3, plan=["", "ENTERPRISE_CLM_STD", ""], customer_id=["100", "", "102"]), follow_redirects=True).get_data(as_text=True)
    assert "Subscription 1: customer 100" in page and "Subscription 3: customer 102" in page
    assert "Subscription 2: customer_id missing" in page and "2 order(s) ready" in page and not calls
    token = page.split('name="token" value="')[1].split('"')[0]
    c.post("/bulk/run", data={"csrf": "t", "token": token}, follow_redirects=True)
    assert calls == ["/customers/100/servicesubscriptions", "/customers/102/servicesubscriptions"]
    assert "1 to 10 subscriptions" in c.post("/bulk/subscriptions/preview", data=form(11), follow_redirects=True).get_data(as_text=True)


def test_dates_from_excel_csv():
    z = "2026-11-25T00:00:00Z"
    assert a.dt("2026-11-25") == a.dt("11/25/2026") == a.dt("25.11.2026") == a.dt("11/25/2026 0:00") == z
    assert a.dt("2026-11-25T10:00:00Z") == "2026-11-25T10:00:00Z"
    assert a.dt("11/25/2026T00:00:00Z") is None and a.dt("25/11/2026") is None and a.dt("soon") is None
    jobs, errs = a.parse_subs([{"customer_id": "7", "start_date": "11/25/2026"}, {"customer_id": "8", "start_date": "31/12/2026"}])
    assert jobs[0]["json"]["start_date"] == z and [n for n, _ in errs] == [3]
    jobs, errs, _ = a.parse_inv([{"customer_id": "7", "subscription_id": "9", "product": "PRIV_SSL", "quantity": "1", "start_date": "11/25/2026"},
                              {"customer_id": "7", "subscription_id": "9", "product": "PRIV_CS", "quantity": "1", "start_date": "2026-11-25"}])
    assert not errs and len(jobs) == 1 and jobs[0]["json"]["start_date"] == z  # same day in two formats: one order


def test_form_start_date_is_dd_mm_yyyy(monkeypatch):
    class R:
        ok, status_code, text = True, 200, ""
        def __init__(self, body): self.body = body
        def raise_for_status(self): pass
        def json(self): return self.body
    sent = []  # auto-renew off: no inventory read, the preview POST gets the order body
    monkeypatch.setattr(a.spp, "call", lambda m, p, **kw: sent.append(kw.get("json")) or R({"autorenew": False} if m == "GET" else {}))
    c = a.app.test_client()
    with c.session_transaction() as s:
        s["user"], s["csrf"] = "u", "t"
        s["login_at"] = int(time.time())
    for kind in ("subscriptions", "inventory"):
        page = c.get(f"/bulk/{kind}").get_data(as_text=True)
        assert 'name="start_date" placeholder="DD/MM/YYYY"' in page and 'type="date"' not in page
    z, bad = "2026-06-05T00:00:00Z", "bad start_date 31/02/2026, use e.g. 25/11/2026"
    page = c.post("/bulk/subscriptions/preview", data={"csrf": "t", "customer_id": ["7", "8", "9"],
                  "start_date": ["05/06/2026", "31/02/2026", ""]}, follow_redirects=True).get_data(as_text=True)
    jobs = a.STORE[page.split('name="token" value="')[1].split('"')[0]]["jobs"]
    assert len(jobs) == 2 and jobs[0]["json"]["start_date"] == z and "start_date" not in jobs[1]["json"]  # 5 June, not May 6
    assert "<td>05/06/2026</td>" in page and "<td>now</td>" in page and f"Subscription 2: {bad}" in page
    inv = {"csrf": "t", "customer_id": "7", "subscription_id": "9", "qty_PRIV_SSL_WC": "2"}
    page = c.post("/bulk/inventory/preview", data={**inv, "start_date": "05/06/2026"}, follow_redirects=True).get_data(as_text=True)
    token = page.split('name="token" value="')[1].split('"')[0]
    assert a.STORE[token]["jobs"][0]["json"]["start_date"] == sent[-1]["start_date"] == z and "Start 05/06/2026" in page
    page = c.post("/bulk/inventory/preview", data={**inv, "start_date": ""}, follow_redirects=True).get_data(as_text=True)
    assert "start_date" not in sent[-1] and "Start now" in page
    page = c.post("/bulk/inventory/preview", data={**inv, "start_date": "31/02/2026"}, follow_redirects=True).get_data(as_text=True)
    assert bad in page and "Confirm and submit" not in page
    page = c.post("/bulk/subscriptions/preview", data={"csrf": "t", "customer_id": "7", "start_date": "25/12/2026"},
                  follow_redirects=True).get_data(as_text=True)
    assert a.STORE[page.split('name="token" value="')[1].split('"')[0]]["jobs"][0]["json"]["start_date"] == "2026-12-25T00:00:00Z"
    for v in ("12/25/2026", "2026-11-25", "25.11.2026", "31/02/2026"):  # only dd/mm/yyyy, never dt()'s CSV formats
        bad, n = f"bad start_date {v}, use e.g. 25/11/2026", len(sent)
        page = c.post("/bulk/subscriptions/preview", data={"csrf": "t", "customer_id": "7", "start_date": v},
                      follow_redirects=True).get_data(as_text=True)
        assert f"Subscription 1: {bad}" in page and "Confirm and submit" not in page and not list(a.STORE.values())[-1]["jobs"]
        page = c.post("/bulk/inventory/preview", data={**inv, "start_date": v}, follow_redirects=True).get_data(as_text=True)
        assert f"line 2: {bad}" in page and "Confirm and submit" not in page and not list(a.STORE.values())[-1]["jobs"]
        assert len(sent) == n  # nothing reached SPP, not even a price preview


def test_customer_subscription_dates_dd_mm_yyyy(monkeypatch):
    subs = [{"id": "sub-1", "start_date": "2026-01-08T10:00:00Z", "end_date": "2027-01-07T23:59:59Z"}]
    c = spp_stub(monkeypatch, [{"id": 7, "name": "Acme Oy", "services": []}], [], subs)
    part = c.get("/customers/7/subscriptions").get_data(as_text=True)
    assert "Start date: 08/01/2026" in part and "End date: 07/01/2027" in part


def test_orders_are_logged_with_customer_name(monkeypatch, tmp_path):
    monkeypatch.setattr(a, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.setattr(a, "customer_names", lambda: {"7": "Acme Oy"})
    monkeypatch.setattr(a.spp, "call", lambda m, p, **kw: FakeResp())
    c = a.app.test_client()
    with c.session_transaction() as s:
        s["user"], s["csrf"] = "u", "t"
        s["login_at"] = int(time.time())
    page = c.post("/bulk/subscriptions/preview", data={"csrf": "t", "customer_id": "7", "customer_name": "typed, not sent",
                                                       "plan": "ENTERPRISE_NO_CLM"}, follow_redirects=True).get_data(as_text=True)
    assert "customer 7 (Acme Oy)" in page and "typed, not sent" not in page
    token = page.split('name="token" value="')[1].split('"')[0]
    c.post("/bulk/run", data={"csrf": "t", "token": token}, follow_redirects=True)
    log = [json.loads(x) for x in (tmp_path / "orders.log").read_text(encoding="utf-8").splitlines()]
    assert len(log) == 1 and log[0]["user"] == "u" and log[0]["kind"] == "subscriptions" and log[0]["status"] == 201
    assert log[0]["order"] == "Subscription 1: customer 7 (Acme Oy)" and log[0]["request"] == "POST /customers/7/servicesubscriptions"
    assert log[0]["body"]["plan"] == "ENTERPRISE_NO_CLM" and "customer_name" not in log[0]["body"]


def spp_stub(monkeypatch, cust, resellers, subs=None, usage=(), pricelist=None):
    """Real customer/reseller lookups on top of a fake SPP; caches emptied.
    usage: the usage list's page 0 body, a list of page bodies, or None for a 500."""
    monkeypatch.undo()  # drop the autouse stubs
    monkeypatch.setattr(a, "must_change", lambda name: False)
    monkeypatch.setattr(a, "CUSTOMERS", {"t": 0, "rows": [], "names": {}})
    monkeypatch.setattr(a, "RESELLERS", {"t": 0, "names": {}})

    class R:
        ok, status_code, text = True, 200, ""
        def __init__(self, body): self.body = body
        def raise_for_status(self):
            if not self.ok:
                raise a.requests.HTTPError(self.status_code, response=self)
        def json(self): return self.body
    def call(m, p, params=None, **kw):
        page = (params or {}).get("page", 0)
        if p == "/customers":
            return R(cust if page == 0 else [])
        if p == "/resellers":
            return R(resellers if page == 0 else [])
        if p == "/pricelist/pl1":
            return R(pricelist)
        if p == "/usages":
            if usage is None:
                r = R(None)
                r.ok, r.status_code = False, 500
                return r
            pages = usage if usage and isinstance(usage[0], list) else [list(usage)]
            return R(pages[page] if page < len(pages) else [])
        assert p == "/customers/7/servicesubscriptions"
        return R(subs)
    monkeypatch.setattr(a.spp, "call", call)
    c = a.app.test_client()
    with c.session_transaction() as s:
        s["user"] = "u"
        s["login_at"] = int(time.time())
    return c


def test_customer_names_and_customers_page(monkeypatch):
    cust = [{"id": 7, "name": "Acme Oy", "license_enforcement": "LIMITED", "created": "2025-01-01T00:00:00Z", "partner_account": {"id": "r1"},
             "services": [{"scm_uri": "acme-uri-1", "service_subscriptions": [{"id": "sub-1", "state": "ACTIVE", "autorenew": False},
                                                                                {"id": "sub-2"}]}]}]  # summary only
    subs = [{"id": "sub-1", "state": "ACTIVE", "term": "ONE_YEAR", "autorenew": True, "current_plan": {"plan": "ENTERPRISE_CLM_STD"},
             "details": {"scm_uri": "https://cert-manager.com/customer/acme"},
             "items": {"children": [{"friendly_name": "Public Certificates", "level": "FAMILY", "children": [
                 {"product": "PUB_SSL_OV_SDC", "friendly_name": "OV SSL", "current_total": 5, "future_total": 5, "level": "PRODUCT"}]},
                 {"friendly_name": "Empty family", "level": "FAMILY", "children": []}]}}]
    c = spp_stub(monkeypatch, cust, [{"id": "r1", "name": "Elisa Oyj"}], subs)
    assert c.get("/customers/names.json").get_json() == [{"id": "7", "name": "Acme Oy"}]
    page = c.get("/customers").get_data(as_text=True)
    assert "Acme Oy" in page and "LIMITED" in page and 'data-subs="/customers/7/subscriptions"' in page
    assert '<a style="display:block" href="https://cert-manager.com/customer/acme-uri-1" target="_blank" rel="noopener">acme-uri-1</a>' in page
    assert "SCM URI: acme-uri-1" not in page  # SCM URI in its own cell, linked to the portal
    assert "sub-1" in page and "sub-2" in page  # subscription IDs on the row
    head = page[page.index('class="chead"'):]
    assert [head.index(h) for h in ("Customer name", "Customer ID", "SCM URI", "Subscription ID", "License enforcement")] == \
        sorted(head.index(h) for h in ("Customer name", "Customer ID", "SCM URI", "Subscription ID", "License enforcement"))
    assert 'class="btn dark" href="/customers.csv' in page
    assert "Reseller: Elisa Oyj" in page and "2025-01-01" not in page  # reseller named; created/modified no longer shown
    part = c.get("/customers/7/subscriptions").get_data(as_text=True)
    assert "Subscription sub-1" in part and "<div>Plan: Enterprise CLM Std</div>" in part and "<div>Term: One year</div>" in part
    assert "<div>Auto renew: Yes</div>" in part and '>SCM URI: <a href="https://cert-manager.com/customer/acme" target="_blank" rel="noopener">https://cert-manager.com/customer/acme</a></div>' in part
    assert "·" not in part and "→" not in part and "Start date:" not in part and "End date:" not in part  # no dates in this stub
    assert "ENTERPRISE_CLM_STD" not in part and "ONE_YEAR" not in part  # labels, not raw enums
    assert "OV SSL" in part and "Empty family" not in part and "No inventory" not in part  # inventory read from the tree
    assert "This term" not in part and "Next term" not in part and "Capacity value" in part and "n/a" in part  # no usage rows


def inventory_part(monkeypatch, usage=(), price_of=None, prices_down=False):
    """The subscriptions part for an OV SSL (5 owned) and a DV SSL (3 owned) inventory, priced from list pl1; split in table rows."""
    cust = [{"id": 7, "name": "Acme Oy", "partner_account": {"id": "r1"}, "services": []}]
    subs = [{"id": "sub-1", "state": "ACTIVE", "items_as_list": [
        {"product": "PUB_SSL_OV_SDC", "friendly_name": "OV SSL", "current_total": 5, "future_total": 9},
        {"product": "PUB_SSL_DV_SDC", "friendly_name": "DV SSL", "current_total": 3}]}]
    pl = {"name": "Base", "currency": "EUR", "term_items": [{"term": "ONE_YEAR", "items_as_list": [
        {"product": p, "price": v} for p, v in (price_of or {"PUB_SSL_OV_SDC": "10.00", "PUB_SSL_DV_SDC": "4"}).items()]}]}
    c = spp_stub(monkeypatch, cust, [{"id": "r1", "name": "Elisa Oyj"}], subs, usage, pl)
    monkeypatch.setattr(a, "SETTINGS", {"pricing": {"own_account": "Mintly Oy", "base": "pl1", "reseller": "pl1", "special": []}})
    if prices_down:
        monkeypatch.setattr(a, "load_prices", lambda cfg: (_ for _ in ()).throw(a.requests.ConnectionError("down")))
    r = c.get("/customers/7/subscriptions")
    assert r.status_code == 200
    part = r.get_data(as_text=True)
    return [re.sub(r"<[^>]+>", "|", row) for row in part.split("<tr>")[1:]], part


def usage_row(customer, service, *products):
    """A /usages row as SPP returns it: one per customer service, figures on PRODUCT nodes under FAMILY -> TYPE -> CATEGORY."""
    return {"partner": {"id": "r1", "name": "Elisa Oyj"}, "modified": "2026-12-13T04:03:19.726732Z",
            "customer": {"id": customer, "name": "x"}, "service": {"id": service, "name": "x"},
            "items": {"children": [{"friendly_name": "Public Certificates", "level": "FAMILY", "children": [
                {"friendly_name": "SSL Certificates", "level": "TYPE", "children": [
                    {"friendly_name": "OV", "level": "CATEGORY",
                     "children": [dict(level="PRODUCT", friendly_name="x", **p) for p in products]}]}]}]}}


OV = {"product": "PUB_SSL_OV_SDC", "used": 7, "capacity": 6, "overage": 1}
DV = {"product": "PUB_SSL_DV_SDC", "used": "2", "capacity": 3, "overage": 0}
USAGE = [usage_row(7, "svc-7", OV, DV),  # service id is never a subscription id
         usage_row(8, "svc-8", dict(OV, used=99, capacity=1, overage=98))]  # partner-wide list: other customers' rows are skipped


def test_customer_inventory_capacity_used_overage_values(monkeypatch):
    rows, part = inventory_part(monkeypatch, USAGE)
    cell = lambda row: [x for x in row.split("|") if x.strip()]
    assert cell(rows[0])[:3] == ["Product", "Capacity", "Used"] and "Capacity value (EUR)" in rows[0]
    assert cell(rows[1]) == ["OV SSL", "PUB_SSL_OV_SDC", "6", "7", "1", "60,00", "10,00"]  # API capacity, not current_total 5
    assert cell(rows[2]) == ["DV SSL", "PUB_SSL_DV_SDC", "3", "2", "12,00"]  # overage 0: blank, no overage value
    assert cell(rows[3]) == ["Total", "72,00", "10,00"]
    assert "This term" not in part and "Next term" not in part and "no price" not in part
    assert "Usage is for the customer's service as a whole" not in part  # one subscription: nothing shared
    assert not any(x in part for x in ("Usage could not", "No usage row", "SPP usage for"))
    assert inventory_part(monkeypatch, [[usage_row(8, "svc-9", DV)], [USAGE[0]], []])[0] == rows  # figures on page 1 are read


def test_customer_inventory_usage_merged_per_customer(monkeypatch):
    cust = [{"id": 7, "name": "Acme Oy", "partner_account": {"id": "r1"}, "services": []}]
    subs = [{"id": f"sub-{n}", "state": "ACTIVE", "items_as_list": [{"product": "PUB_SSL_OV_SDC", "current_total": 5}]} for n in (1, 2)]
    c = spp_stub(monkeypatch, cust, [{"id": "r1", "name": "Elisa Oyj"}], subs,
                 [usage_row("7", "svc-a", OV), usage_row("7", "svc-b", dict(OV, used=2, overage=None))])
    part = c.get("/customers/7/subscriptions").get_data(as_text=True)
    cells = [re.findall(r"<td[^>]*>([^<]*)</td>", t) for t in part.split("Subscription sub-")[1:]]
    assert [x[:3] for x in cells] == [["12", "9", "1"]] * 2  # customer's rows summed, same figures in both boxes
    assert part.count("Usage is for the customer's service as a whole, not per subscription.") == 2


def test_customer_usage_sums_numbers_only(monkeypatch):
    monkeypatch.setattr(a, "all_pages", lambda p: [usage_row(7, "svc-a", dict(OV, overage="x")),
                                                    usage_row(7, "svc-b", dict(OV, used=None, overage="x"))])
    assert a.customer_usage("7") == ({"PUB_SSL_OV_SDC": {"used": 7, "capacity": 12, "overage": None}}, None)


def test_customer_inventory_without_usage_or_price(monkeypatch):
    cell = lambda row: [x for x in row.split("|") if x.strip()]
    rows, part = inventory_part(monkeypatch, None)  # usage call answers 500
    assert cell(rows[1]) == ["OV SSL", "PUB_SSL_OV_SDC", "5", "n/a", "50,00"]
    assert "Usage could not be read from SPP (SPP answered 500)." in part
    rows, part = inventory_part(monkeypatch, [usage_row(7, "svc-7", OV)])  # no usage node for DV SSL
    assert cell(rows[1]) == ["OV SSL", "PUB_SSL_OV_SDC", "6", "7", "1", "60,00", "10,00"]
    assert cell(rows[2]) == ["DV SSL", "PUB_SSL_DV_SDC", "3", "n/a", "12,00"]
    assert "SPP usage for customer 7 has no figures for PUB_SSL_DV_SDC." in part
    rows, part = inventory_part(monkeypatch, USAGE, {"PUB_SSL_OV_SDC": "10.00"})  # DV SSL has no price
    assert cell(rows[2]) == ["DV SSL", "PUB_SSL_DV_SDC", "3", "2"] and cell(rows[3])[:3] == ["Total", "60,00", "10,00"]
    assert "Some products have no price" in part and "Usage could not" not in part
    rows, part = inventory_part(monkeypatch, USAGE, prices_down=True)  # price lists cannot be read: capacity and used still show
    assert cell(rows[1]) == ["OV SSL", "PUB_SSL_OV_SDC", "6", "7", "1"] and "Some products have no price" in part
    assert cell(rows[3])[:2] == ["Total", "Some products have no price in the mapped price lists."]  # blank totals, not 0,00


def test_customer_inventory_usage_note_names_the_cause(monkeypatch):
    rows, part = inventory_part(monkeypatch, [usage_row(8, "svc-8", OV)])
    assert "No usage row in SPP for customer 7." in part and "n/a" in rows[1]
    rows, part = inventory_part(monkeypatch, [usage_row(7, "svc-7", dict(OV, product="PUB_SSL_EV_SDC"))])
    assert "SPP usage for customer 7 has no figures for the products of this subscription." in part and "n/a" in rows[1]
    assert "not per subscription" not in part


def test_customer_inventory_skips_malformed_usage_rows(monkeypatch):
    bad = [dict(usage_row(7, "svc-7", OV), customer=None), {k: v for k, v in usage_row(7, "svc-7", OV).items() if k != "service"},
           dict(usage_row(7, "svc-7", OV), items=None), "junk"]
    rows, part = inventory_part(monkeypatch, bad + [usage_row(7, "svc-7", OV, DV)])
    assert [x for x in rows[1].split("|") if x.strip()][2:5] == ["6", "7", "1"]
    assert not any(x in part for x in ("Usage could not", "No usage row", "SPP usage for"))


def test_customer_usage_reason_is_status_or_class_name(monkeypatch):
    monkeypatch.setattr(a, "all_pages", lambda p: (_ for _ in ()).throw(a.requests.ConnectionError("https://x?token=secret")))
    assert a.customer_usage("7") == (None, "ConnectionError")


def test_scm_url_filter(monkeypatch):
    f = a.app.jinja_env.filters["scm_url"]
    assert f("acme-uri-1") == "https://cert-manager.com/customer/acme-uri-1"
    assert f("https://cert-manager.com/customer/acme") == "https://cert-manager.com/customer/acme"
    assert f("https://evil.example/x") == "https://cert-manager.com/customer/https%3A%2F%2Fevil.example%2Fx"
    assert f("//evil.example") == "https://cert-manager.com/customer/%2F%2Fevil.example"
    assert f('a"><script>') == "https://cert-manager.com/customer/a%22%3E%3Cscript%3E"
    cust = [{"id": 7, "name": "Acme Oy", "services": [{"scm_uri": 'a"<b>'}, {"scm_uri": "acme-2"}]}]
    page = spp_stub(monkeypatch, cust, [], []).get("/customers").get_data(as_text=True)
    assert 'href="https://cert-manager.com/customer/a%22%3Cb%3E"' in page and ">a&#34;&lt;b&gt;</a>" in page and 'a"<b>' not in page
    assert 'href="https://cert-manager.com/customer/acme-2"' in page  # two URIs, two links


def test_add_inventory_shortcut(monkeypatch):
    cust = [{"id": 7, "name": "Acme Oy", "partner_account": {"id": "r1"}, "services": []}]
    c = spp_stub(monkeypatch, cust, [{"id": "r1", "name": "Elisa Oyj"}], [{"id": "sub-1", "state": "ACTIVE"}])
    part = c.get("/customers/7/subscriptions").get_data(as_text=True)
    assert 'class="btn dark" style="padding:6px 14px;font-size:13px" href="/bulk/inventory?customer_id=7&amp;subscription_id=sub-1">Add inventory</a>' in part
    assert "Plan:" not in part and "<div>Auto renew: No</div>" in part
    page = c.get("/bulk/inventory?customer_id=7&subscription_id=sub-1").get_data(as_text=True)
    assert 'name="customer_id" list="cust-ids" autocomplete="off" required value="7"' in page
    assert 'name="subscription_id" required value="sub-1"' in page
    page = c.get("/bulk/inventory?customer_id=%3Cscript%3Ex").get_data(as_text=True)
    assert "<script>x" not in page and 'value="&lt;script&gt;x"' in page
    r = c.get("/bulk/inventory")
    assert r.status_code == 200 and 'required value=""' in r.get_data(as_text=True)
    page = c.get("/customers").get_data(as_text=True)
    assert 'class="btn dark" style="padding:6px 14px;font-size:13px" href="/bulk/subscriptions?customer_id=7">Add subscription</a>' in page
    page = c.get("/bulk/subscriptions?customer_id=7").get_data(as_text=True)
    assert 'name="customer_id" list="cust-ids" autocomplete="off" required value="7"' in page
    page = c.get("/bulk/subscriptions?customer_id=%3Cscript%3Ex").get_data(as_text=True)
    assert "<script>x" not in page and 'value="&lt;script&gt;x"' in page
    r = c.get("/bulk/subscriptions")
    assert r.status_code == 200 and 'autocomplete="off" required value=""' in r.get_data(as_text=True)


def test_customers_filtered_by_reseller(monkeypatch):
    mk = lambda i, pa: {"id": i, "name": f"Cust {i}", "partner_account": pa, "services": []}
    cust = [mk(1, {"id": "r1"}), mk(2, {"id": "123"}), mk(3, {"id": "r1"}), mk(4, {"id": "r9", "name": "Unlisted Oy"}), mk(5, {"id": "r1"})]
    c = spp_stub(monkeypatch, cust, [{"id": "r1", "name": "Elisa Oyj"}, {"id": "r2", "name": "No Customers Oy"}])
    page = c.get("/customers").get_data(as_text=True)
    for opt in ("Elisa Oyj", "Mintly Oy", "No Customers Oy"):  # dropdown: resellers + own account (SPP_ACCOUNT_ID 123)
        assert f"<option >{opt}</option>" in page
    assert "Reseller: Mintly Oy" in page and "Reseller: Unlisted Oy" in page  # direct customer; name sent by SPP
    page = c.get("/customers?reseller=Elisa+Oyj&size=2").get_data(as_text=True)
    assert "Cust 1" in page and "Cust 3" in page and "Cust 2" not in page and "Cust 5" not in page  # page 0 of 3 matches
    assert "reseller=Elisa+Oyj" in page and "<option selected>Elisa Oyj</option>" in page  # kept in the Next link
    page = c.get("/customers?reseller=Elisa+Oyj&size=2&page=1").get_data(as_text=True)
    assert "Cust 5" in page and "Cust 1" not in page
    assert "Cust 2" in c.get("/customers?reseller=Mintly+Oy").get_data(as_text=True)
    assert "not used together" not in c.get("/customers?reseller=Elisa+Oyj&q=x").get_data(as_text=True)


def test_customers_page_shows_filtered_count(monkeypatch):
    mk = lambda i, pa: {"id": i, "name": f"Cust {i}", "partner_account": pa, "services": []}
    cust = [mk(1, {"id": "r1"}), mk(2, {"id": "123"}), mk(3, {"id": "r1"}), mk(4, {"id": "r9", "name": "Unlisted Oy"}), mk(5, {"id": "r1"})]
    c = spp_stub(monkeypatch, cust, [{"id": "r1", "name": "Elisa Oyj"}])
    span = lambda q: f'<span class="muted">{q}</span>'
    assert span("1/3 · 5 customers") in c.get("/customers?size=2").get_data(as_text=True)
    assert span("1/2 · 3 customers") in c.get("/customers?reseller=Elisa+Oyj&size=2").get_data(as_text=True)
    assert span("2/2 · 3 customers") in c.get("/customers?reseller=Elisa+Oyj&size=2&page=1").get_data(as_text=True)
    assert span("1/1 · 1 customer") in c.get("/customers?reseller=Mintly+Oy").get_data(as_text=True)
    assert span("1/1 · 0 customers") in c.get("/customers?q=zzz-no-match").get_data(as_text=True)
    assert c.get("/customers").get_data(as_text=True).count("<h1") == 1  # page name only in the top card


def test_customers_page_survives_spp_failures_and_odd_paging(monkeypatch):
    mk = lambda i: {"id": i, "name": f"Cust {i}", "partner_account": {"id": "r1"}, "services": []}
    c = spp_stub(monkeypatch, [mk(1), mk(2), mk(3)], [{"id": "r1", "name": "Elisa Oyj"}])
    stub, seen = a.spp.call, []

    def flaky(m, p, params=None, **kw):
        seen.append((p, params))
        if p == "/resellers" and RESELLERS_DOWN:
            raise a.requests.HTTPError("500")
        if p == "/customers" and CUSTOMERS_DOWN:
            raise a.requests.HTTPError("500")
        return stub(m, p, params=params, **kw)
    RESELLERS_DOWN, CUSTOMERS_DOWN = True, False
    monkeypatch.setattr(a.spp, "call", flaky)
    # 1) a failing reseller call is tried once, not on every view; it is retried after a minute
    tries = lambda: sum(1 for p, _ in seen if p == "/resellers")
    c.get("/customers"), c.get("/customers")
    assert tries() == 1
    a.RESELLERS["t"] -= 61
    c.get("/customers")
    assert tries() == 2
    # 2) customer list down and no last good copy: an error, not "no customers"
    RESELLERS_DOWN = False
    a.RESELLERS["t"] = 0
    a.CUSTOMERS.update(t=0, rows=[])
    CUSTOMERS_DOWN = True
    page = c.get("/customers?reseller=Elisa+Oyj").get_data(as_text=True)
    assert "could not be loaded from SPP" in page and "could not be loaded" in c.get("/customers").get_data(as_text=True)
    CUSTOMERS_DOWN = False
    a.CUSTOMERS["t"] = 0
    # 3) page and size from the address are kept in range
    page = c.get("/customers?reseller=Elisa+Oyj&size=-1&page=-1").get_data(as_text=True)
    assert "Cust 1" in page and "Cust 2" not in page and "Cust 3" not in page  # page 0, size 1
    seen.clear()
    page = c.get("/customers?size=-5&page=-2").get_data(as_text=True)  # cached list, paged here: no SPP call
    assert "Cust 1" in page and "Cust 2" not in page and not [q for p, q in seen if p == "/customers"]
    # 4) Next shows only when there is a next page of the reseller's customers
    nxt = lambda url: "Next &rarr;" in c.get(url).get_data(as_text=True)
    assert nxt("/customers?reseller=Elisa+Oyj&size=2") and not nxt("/customers?reseller=Elisa+Oyj&size=2&page=1")
    assert not nxt("/customers?reseller=Elisa+Oyj&size=3") and not nxt("/customers?reseller=Elisa+Oyj&size=2&page=9")


def customer_mix(monkeypatch):
    sub = lambda **kw: [{"scm_uri": "u", "service_subscriptions": [{"id": "s", **kw}]}]
    cust = [{"id": 1, "name": "Acme Oy", "license_enforcement": "LIMITED", "partner_account": {"id": "r1"}, "services": sub(state="ACTIVE")},
            {"id": 2, "name": "beta Ab", "partner_account": {"id": "r1"}, "services": sub(state="SUSPENDED")},
            {"id": 3, "name": "ACME Two", "license_enforcement": "DISABLED", "partner_account": {"id": "r2"}, "services": []},
            {"id": 4, "name": "Cobalt", "license_enforcement": "", "partner_account": {"id": "r1"}, "services": sub()}]
    return spp_stub(monkeypatch, cust, [{"id": "r1", "name": "Elisa Oyj"}, {"id": "r2", "name": "Other Oy"}])


def test_customers_search_and_filters(monkeypatch):
    c = customer_mix(monkeypatch)
    names = lambda url: [n for n in ("Acme Oy", "beta Ab", "ACME Two", "Cobalt") if f"<b style=\"font-weight:500\">{n}</b>" in c.get(url).get_data(as_text=True)]
    assert names("/customers?q=acm") == ["Acme Oy", "ACME Two"] and names("/customers?q=+ACME+OY") == ["Acme Oy"]
    assert names("/customers?q=xyz") == [] and names("/customers") == ["Acme Oy", "beta Ab", "ACME Two", "Cobalt"]
    assert names("/customers?active=yes") == ["Acme Oy", "Cobalt"]  # ACTIVE or no state
    assert names("/customers?active=no") == ["beta Ab", "ACME Two"]  # SUSPENDED only, no services
    assert names("/customers?enforcement=enabled") == ["Acme Oy"]
    assert names("/customers?enforcement=disabled") == ["beta Ab", "ACME Two", "Cobalt"]  # missing, DISABLED, empty
    assert names("/customers?active=bogus&enforcement=x&sort=up") == ["Acme Oy", "beta Ab", "ACME Two", "Cobalt"]  # unknown: not set
    assert names("/customers?q=a&reseller=Elisa+Oyj&active=yes") == ["Acme Oy", "Cobalt"]  # AND
    assert names("/customers?q=acme&reseller=Elisa+Oyj&active=no") == []
    page = c.get("/customers").get_data(as_text=True)
    assert "<summary>Filters</summary>" in page and 'class="cfilters" open' not in page and 'name="filter"' not in page
    page = c.get("/customers?reseller=Elisa+Oyj&active=yes").get_data(as_text=True)
    assert '<details class="cfilters" open><summary>Filters (2)</summary>' in page
    assert '<option value="yes" selected>Yes</option>' in page and "not used together" not in page


def test_customers_page_label(monkeypatch):
    c = customer_mix(monkeypatch)
    label = lambda url, want: f'<span class="muted">{want} · ' in c.get(url).get_data(as_text=True)
    assert label("/customers?size=3", "1/2") and label("/customers?size=3&page=1", "2/2")  # 4 customers, rounded up
    assert label("/customers?reseller=Elisa+Oyj&size=2", "1/2") and label("/customers?q=xyz", "1/1")  # filtered count; none
    page = c.get("/customers?size=3&page=9").get_data(as_text=True)  # past the end: no redirect
    assert '<span class="muted">10/2 · 4 customers</span>' in page and "&larr; Prev" in page and "Next &rarr;" not in page
    assert "Page 0" not in c.get("/customers").get_data(as_text=True)


def test_customers_sort_paging_and_links(monkeypatch):
    c = customer_mix(monkeypatch)
    order = lambda url: [n for n in ("Acme Oy", "ACME Two", "beta Ab", "Cobalt") if n in c.get(url).get_data(as_text=True)]
    assert order("/customers?sort=asc&size=2") == ["Acme Oy", "ACME Two"] and order("/customers?sort=asc&size=2&page=1") == ["beta Ab", "Cobalt"]
    assert order("/customers?sort=desc&size=2") == ["beta Ab", "Cobalt"] and order("/customers?sort=desc&size=2&page=1") == ["Acme Oy", "ACME Two"]
    page = c.get("/customers?size=2").get_data(as_text=True)  # default: SPP order
    assert "Acme Oy" in page and "beta Ab" in page and "ACME Two" not in page
    page = c.get("/customers?q=a&reseller=Elisa+Oyj&active=yes&enforcement=disabled&sort=desc&size=1&page=1").get_data(as_text=True)
    link = "q=a&amp;reseller=Elisa+Oyj&amp;active=yes&amp;enforcement=disabled&amp;sort=desc"
    assert f"page=0&amp;size=1&amp;{link}" in page and f"/customers.csv?{link}" in page  # Prev and CSV
    page = c.get("/customers?q=a&reseller=Elisa+Oyj&active=yes&sort=asc&size=1").get_data(as_text=True)
    assert "page=1&amp;size=1&amp;q=a&amp;reseller=Elisa+Oyj&amp;active=yes&amp;sort=asc" in page and "Next &rarr;" in page
    assert "Download filtered as CSV" in page and "Download all as CSV" in c.get("/customers?sort=asc").get_data(as_text=True)


def test_customers_csv_filters_and_sort(monkeypatch):
    c = customer_mix(monkeypatch)
    table = lambda url: list(csv.DictReader(io.StringIO(c.get(url).get_data(as_text=True))))
    rows = table("/customers.csv?sort=desc")
    assert [r["name"] for r in rows] == ["Cobalt", "beta Ab", "ACME Two", "Acme Oy"] and rows[0]["scm_uri"] == "u"
    assert [r["name"] for r in table("/customers.csv?q=acme&sort=asc")] == ["Acme Oy", "ACME Two"]
    assert [r["name"] for r in table("/customers.csv?reseller=Elisa+Oyj&active=yes&enforcement=disabled")] == ["Cobalt"]
    c.get("/customers")  # the page's added reseller name must not leak into the cache and the CSV columns
    assert "reseller" not in table("/customers.csv")[0]


def test_csv_guard_keeps_empty_cells_empty():
    assert [a.safe(v) for v in ("", None, "ok", "=1+1", "+x", "-5", "@s", 0)] == ["", "", "ok", "'=1+1", "'+x", "'-5", "'@s", "0"]


def test_customers_csv_follows_the_filters(monkeypatch):
    mk = lambda i, pa: {"id": i, "name": f"Cust {i}", "partner_account": pa, "services": []}
    cust = [mk(1, {"id": "r1"}), mk(2, {"id": "123"}), mk(3, {"id": "r1"})]
    cust[0]["services"] = [{"scm_uri": "uri-a"}, {"scm_uri": "uri-a"}, {"scm_uri": "uri-b"}, {}]
    c = spp_stub(monkeypatch, cust, [{"id": "r1", "name": "Elisa Oyj"}])
    stub, seen = a.spp.call, []
    monkeypatch.setattr(a.spp, "call", lambda m, p, params=None, **kw: seen.append(params) or stub(m, p, params=params, **kw))
    csv_of = lambda url: c.get(url).get_data(as_text=True)
    assert all(f"Cust {i}" in csv_of("/customers.csv") for i in (1, 2, 3))  # nothing filtered: all customers
    out = csv_of("/customers.csv?reseller=Elisa+Oyj")  # all pages of the reseller's customers, not only the shown page
    assert "Cust 1" in out and "Cust 3" in out and "Cust 2" not in out
    table = list(csv.DictReader(io.StringIO(csv_of("/customers.csv"))))  # SCM URI column: unique, joined, "" if none
    assert [r["scm_uri"] for r in table] == ["uri-a; uri-b", "", ""]
    seen.clear()
    csv_of("/customers.csv?filter=name%3DAcme")  # no raw SPP filter any more
    assert all("filter" not in (x or {}) for x in seen)
    page = c.get("/customers?reseller=Elisa+Oyj").get_data(as_text=True)  # the button follows the page's filters
    assert "Download filtered as CSV" in page and "/customers.csv?reseller=Elisa+Oyj" in page
    assert "Download all as CSV" in c.get("/customers").get_data(as_text=True)


def test_subscription_recap_and_inventory_csv(monkeypatch, tmp_path):
    monkeypatch.setattr(a, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.setattr(a.spp, "call", lambda m, p, **kw: FakeResp())
    c = a.app.test_client()
    with c.session_transaction() as s:
        s["user"], s["csrf"] = "u", "t"
        s["login_at"] = int(time.time())
    page = c.post("/bulk/subscriptions/preview", data={"csrf": "t", "customer_id": "7", "plan": "ENTERPRISE_CLM_STD"}, follow_redirects=True).get_data(as_text=True)
    token = page.split('name="token" value="')[1].split('"')[0]
    page = c.post("/bulk/run", data={"csrf": "t", "token": token}, follow_redirects=True).get_data(as_text=True)
    assert "Subscriptions created" in page and "new-1" in page and "Enterprise CLM Std" in page
    assert 'href="/bulk/inventory?customer_id=7&amp;subscription_id=new-1">Add inventory</a>' in page
    csv_text = c.get(f"/bulk/results/{token}/inventory.csv").get_data(as_text=True).splitlines()
    assert csv_text[0] == "customer_id,subscription_id,product,quantity"
    assert csv_text[1:] == [f"7,new-1,{p},0" for p in a.INVENTORY_TEMPLATE_PRODUCTS]
    # the template goes straight back in: rows left at 0 are a yellow note, not an error, and nothing is sent
    up = "\n".join(csv_text).replace("PUB_SSL_OV_WC,0", "PUB_SSL_OV_WC,2").encode()
    jobs, errs, skipped = a.parse_inv([dict(zip(csv_text[0].split(","), line.split(","))) for line in up.decode().splitlines()[1:]])
    assert not errs and len(skipped) == 4 and jobs[0]["json"]["items_as_list"] == [{"product": "PUB_SSL_OV_WC", "current_total": 2}]
    a.save_users({"u": {"hash": None, "role": "admin"}, "other": {"hash": a.generate_password_hash("pw-other-1"), "role": "user"}})
    with c.session_transaction() as s:
        s["user"] = "other"
        s["login_at"] = int(time.time())
    assert c.get(f"/bulk/results/{token}/inventory.csv").status_code == 404


def test_users_and_roles(monkeypatch, tmp_path):
    monkeypatch.setattr(a, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    c = a.app.test_client()
    with c.session_transaction() as s:
        s["csrf"] = "t"
    login = lambda u, p: c.post("/login", data={"csrf": "t", "user": u, "password": p})
    post = lambda **d: c.post("/users", data={"csrf": "t", **d})
    assert login("u", "wrong").status_code == 200 and login("nobody", "p").status_code == 200   # rejected
    assert login("u", "p").status_code == 302                       # .env admin works before any user is saved
    with c.session_transaction() as s:
        s["csrf"] = "t"  # login starts a fresh session; a browser gets its new token with the next page
    assert c.get("/users").status_code == 200 and c.get("/settings").status_code == 200
    msg = lambda r: __import__("urllib.parse").parse.unquote_plus(r.headers.get("Location", "")) if r.status_code == 302 else f"HTTP {r.status_code}"
    assert "at least 8" in msg(post(action="add", name="eve", password="short", role="user"))
    assert "Username" in msg(post(action="add", name="bad name", password="long-enough", role="user"))
    assert "added" in msg(post(action="add", name="eve", password="eve-pass-1", role="user"))
    assert "already exists" in msg(post(action="add", name="eve", password="eve-pass-1", role="user"))
    stored = json.loads((tmp_path / "users.json").read_text())
    assert stored["eve"]["role"] == "user" and stored["eve"]["hash"] != "eve-pass-1" and stored["u"]["role"] == "admin"
    assert oct((tmp_path / "users.json").stat().st_mode & 0o777) == "0o600"
    assert "yourself or the last admin" in msg(post(action="delete", name="u"))
    assert "at least one admin" in msg(post(action="update", name="u", role="user"))
    c.post("/logout", data={"csrf": "t"})
    with c.session_transaction() as s:
        s["csrf"] = "t"
    assert login("eve", "eve-pass-1").status_code == 302
    with c.session_transaction() as s:
        s["csrf"] = "t"  # login starts a fresh session; a browser gets its new token with the next page
    assert c.get("/dashboard").status_code == 200                    # users use the tool
    assert c.get("/settings").status_code == 403 and c.get("/users").status_code == 403
    assert post(action="add", name="x", password="xxxxxxxx", role="admin").status_code == 403
    page = c.get("/dashboard").get_data(as_text=True)
    assert 'href="/settings"' not in page and 'href="/users"' not in page
    a.save_users({**a.load_users(), "eve": {**a.load_users()["eve"], "role": "admin"}})
    assert c.get("/settings").status_code == 200                     # role changes apply at once
    users = a.load_users(); del users["eve"]; a.save_users(users)
    assert c.get("/dashboard").status_code == 302                    # deleted account is logged out


def test_back_and_refresh_do_not_resubmit(monkeypatch, tmp_path):
    monkeypatch.setattr(a, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    calls = []
    monkeypatch.setattr(a.spp, "call", lambda m, p, **kw: calls.append(p) or FakeResp())
    c = a.app.test_client()
    with c.session_transaction() as s:
        s["user"], s["csrf"] = "u", "t"
        s["login_at"] = int(time.time())
    r = c.post("/bulk/subscriptions/preview", data={"csrf": "t", "customer_id": "7"})
    assert r.status_code == 302 and "/bulk/subscriptions/preview/" in r.location   # the preview is a GET page
    preview, token = r.location, r.location.rsplit("/", 1)[1]
    assert "Confirm and submit" in c.get(preview).get_data(as_text=True)           # refresh / Back shows it again
    r = c.post("/bulk/run", data={"csrf": "t", "token": token})
    assert r.status_code == 302 and "/bulk/subscriptions/results/" in r.location
    assert "Subscriptions created" in c.get(r.location).get_data(as_text=True)      # refresh on results: no resend
    back = c.get(preview)                                                            # Back to the submitted preview
    assert back.status_code == 302 and "/results/" in back.location and calls == ["/customers/7/servicesubscriptions"]
    assert "expired" in c.get("/bulk/subscriptions/preview/nope").get_data(as_text=True)


def test_first_login_forces_own_password(monkeypatch, tmp_path):
    monkeypatch.undo()  # use the real must_change
    monkeypatch.setattr(a, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    c = a.app.test_client()

    def login(u, p):
        with c.session_transaction() as s:
            s["csrf"] = "t"
        r = c.post("/login", data={"csrf": "t", "user": u, "password": p})
        with c.session_transaction() as s:
            s["csrf"] = "t"
        return r
    pw = lambda p, c2=None: c.post("/password", data={"csrf": "t", "password": p, "confirm": c2 or p})
    assert login("u", "p").status_code == 302                          # first admin from the environment
    assert c.get("/dashboard").location.endswith("/password")           # every page sends them to set a password
    assert c.get("/settings").location.endswith("/password")
    assert "Set a new password" in c.get("/password").get_data(as_text=True)
    assert "at least 8" in pw("short").get_data(as_text=True)
    assert "two passwords don" in pw("new-pass-123", "other-pass-123").get_data(as_text=True)
    assert pw("new-pass-123").location.endswith("/dashboard")
    assert c.get("/dashboard").status_code == 200
    c.post("/logout", data={"csrf": "t"})
    assert login("u", "p").status_code == 200                            # the setup password no longer works
    assert login("u", "new-pass-123").status_code == 302 and c.get("/dashboard").status_code == 200
    c.post("/users", data={"csrf": "t", "action": "add", "name": "eve", "password": "temp-pass-1", "role": "user"})
    assert "must set password" in c.get("/users").get_data(as_text=True)
    c.post("/logout", data={"csrf": "t"})
    login("eve", "temp-pass-1")
    assert c.get("/dashboard").location.endswith("/password")            # admin-set passwords are temporary too
    users = json.loads((tmp_path / "users.json").read_text())
    users["legacy"] = {"hash": a.generate_password_hash("legacy-pass-1"), "role": "user"}  # saved before the flag existed
    (tmp_path / "users.json").write_text(json.dumps(users))
    c.post("/logout", data={"csrf": "t"})
    login("legacy", "legacy-pass-1")
    assert c.get("/dashboard").location.endswith("/password")


def test_secret_key_created_when_not_set(monkeypatch, tmp_path):
    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.setattr(a, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    k1 = a.secret_key()
    assert len(k1) == 64 and a.secret_key() == k1 and oct((tmp_path / "secret_key").stat().st_mode & 0o777) == "0o600"


def test_big_csv_rejected_before_reading_and_logins_expire(monkeypatch):
    c = a.app.test_client()
    with c.session_transaction() as s:
        s["user"], s["csrf"] = "u", "t"
        s["login_at"] = int(time.time())
    big, before = io.BytesIO(b"customer_id\n" + b"7\n" * (a.MAX_CSV_BYTES // 2)), len(a.STORE)
    page = c.post("/bulk/subscriptions/preview", data={"csrf": "t", "file": (big, "big.csv")}).get_data(as_text=True)
    assert "at most 2 MB" in page and len(a.STORE) == before  # rejected, nothing parsed or stored
    with c.session_transaction() as s:
        s.clear(); s["csrf"] = "t"
    r = c.post("/login", data={"csrf": "t", "user": "u", "password": "p"})
    cookie = r.headers["Set-Cookie"]
    assert r.status_code == 302 and "Expires=" not in cookie and "Max-Age=" not in cookie
    assert a.app.permanent_session_lifetime.total_seconds() == 8 * 3600


@pytest.mark.parametrize("age, status", [(None, 302), (8 * 3600 + 1, 302), (0, 200)])
def test_login_ends_8h_after_login_and_old_cookies_are_rejected(age, status):
    c = a.app.test_client()
    with c.session_transaction() as s:
        s["user"] = "u"
        if age is not None:  # None: a cookie from before login_at existed
            s["login_at"] = int(time.time()) - age
    r = c.get("/dashboard")
    assert r.status_code == status
    if status == 302:
        assert r.headers["Location"].endswith("/login")
        with c.session_transaction() as s:
            assert "user" not in s


@pytest.mark.parametrize("raw", [
    b"customer_id;term\n7;ONE_YEAR\n",                       # Excel with Finnish settings
    b"customer_id\tterm\n7\tONE_YEAR\n",                     # tab separated
    b"\xef\xbb\xbfcustomer_id,term\n7,ONE_YEAR\n",           # UTF-8 with BOM
    b"Customer ID , Term\n7,ONE_YEAR\n",                     # headers with spaces and capitals
    b"customer_id;term;note\n7;ONE_YEAR;t\xe4m\xe4\n",       # Windows-1252 (umlauts)
])
def test_read_csv_accepts_other_peoples_files(raw):
    cols, rows = a.read_csv(raw)
    assert cols[:2] == ["customer_id", "term"] and rows[0]["customer_id"] == "7" and rows[0]["term"] == "ONE_YEAR"


def test_csv_without_required_column_gives_one_clear_error(monkeypatch):
    monkeypatch.setattr(a.spp, "call", lambda *x, **k: FakeResp())
    c = a.app.test_client()
    with c.session_transaction() as s:
        s["csrf"] = "t"
    c.post("/login", data={"user": "u", "password": "p", "csrf": "t"})
    with c.session_transaction() as s:
        s["csrf"] = "t"
    page = c.post("/bulk/subscriptions/preview", data={"csrf": "t", "file": (io.BytesIO(b"id;term\n7;ONE_YEAR\n"), "a.csv")}, follow_redirects=True).get_data(as_text=True)
    assert "no column named customer_id" in page and "Columns found: id, term" in page


def test_subscriptions_csv_template_downloads_and_uploads_cleanly(monkeypatch):
    monkeypatch.setattr(a.spp, "call", lambda *x, **k: FakeResp())
    c = a.app.test_client()
    with c.session_transaction() as s:
        s["csrf"] = "t"
    c.post("/login", data={"user": "u", "password": "p", "csrf": "t"})
    with c.session_transaction() as s:
        s["csrf"] = "t"
    assert "Download CSV template" in c.get("/bulk/subscriptions").get_data(as_text=True)
    r = c.get("/bulk/subscriptions/template.csv")
    assert r.mimetype == "text/csv" and r.headers["Content-Disposition"].endswith("subscriptions_template.csv")
    cols, rows = a.read_csv(r.data)
    jobs, errs = a.parse_subs(rows)
    assert cols[0] == "customer_id" and len(jobs) == 1 and not errs  # the template itself passes the importer's checks
    assert rows[0]["plan"] == "ENTERPRISE_NO_CLM"


def test_subscription_form_labels_and_defaults(monkeypatch):
    monkeypatch.setattr(a.spp, "call", lambda *x, **k: FakeResp())
    c = a.app.test_client()
    with c.session_transaction() as s:
        s["user"], s["csrf"] = "u", "t"
        s["login_at"] = int(time.time())
    page = c.get("/bulk/subscriptions").get_data(as_text=True)
    assert '<option value="ONE_YEAR" selected>One year' in page and '<option value="ENTERPRISE_NO_CLM" selected>Enterprise No CLM' in page
    assert 'value="false" selected>No' in page and "(default" not in page
    assert page.index("One year") < page.index("Two years") < page.index("Five years")
    inv = c.get("/bulk/inventory").get_data(as_text=True)
    assert '<option value="ONE_YEAR" selected>One year' in inv and "(default" not in inv
    page = c.post("/bulk/subscriptions/preview", data={"csrf": "t", "customer_id": "7"}, follow_redirects=True).get_data(as_text=True)
    assert "<td>Enterprise No CLM</td><td>One year</td>" in page and "<td>No</td>" in page


def test_login_page_has_icon():
    r = a.app.test_client().get("/login")
    assert r.status_code == 200 and b'rel="icon"' in r.data and b"data:image/svg+xml" in r.data


def test_future_estimate_groups_filters_and_prices():
    from datetime import datetime, timezone
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    sub = lambda end, inv, **kw: {"state": "ACTIVE", "autorenew": True, "end_date": end, "items_as_list": inv, **kw}
    custs = [{"id": 1, "name": "Acme"}, {"id": 2, "name": "kesko corporation"}]
    subs = {1: [sub("2027-02-15T00:00:00Z", [{"product": "A", "current_total": 3}]),
                sub("2027-03-01T00:00:00Z", [{"product": "A", "current_total": "2"}, {"product": "NOPRICE", "current_total": 5}]),
                sub("2027-08-01T00:00:00Z", [{"product": "A", "current_total": 1, "future_total": 99}], autorenew=False),  # counted, by current_total
                sub("2027-09-01T00:00:00Z", [{"product": "A", "future_total": 4}]),  # future_total only: adds nothing
                sub("2027-08-01T00:00:00Z", [{"product": "A", "current_total": 1}], state="SUSPENDED"),
                sub("2026-11-01T00:00:00Z", [{"product": "A", "current_total": 1}]),
                sub("not a date", [{"product": "A", "current_total": 1}]),
                sub("2027-08-01T00:00:00Z", [{"product": "A", "current_total": 0}, {"product": "A"}, {"product": "A", "current_total": "x"}]),
                sub("2028-01-10T00:00:00Z", None, items={"children": [{"children": [{"product": "A", "current_total": 1}]}]})],
            2: [sub("2027-02-20T00:00:00Z", [{"product": "A", "current_total": 1}])]}
    table = {"perushinnasto": {"A": 10.0}, "kesko corporation": {"A": 7.0}}
    views, missing = a.future_estimate(custs, subs, table, ["Kesko Corporation"], now)
    assert views["month"] == [("2027-02", 2, 37.0), ("2027-03", 1, 20.0), ("2027-08", 1, 10.0), ("2028-01", 1, 10.0)]  # Kesko: own list, 1 x 7
    assert views["quarter"] == [("2027 Q1", 3, 57.0), ("2027 Q3", 1, 10.0), ("2028 Q1", 1, 10.0)]
    assert views["year"] == [("2027", 4, 67.0), ("2028", 1, 10.0)]
    assert missing == 1
    one, _ = a.future_estimate(custs[:1], {1: subs[1][:1]}, table, [], now)
    assert (one["month"], one["quarter"], one["year"]) == ([("2027-02", 1, 30.0)], [("2027 Q1", 1, 30.0)], [("2027", 1, 30.0)])


def test_future_estimate_reads_total_from_list_endpoint():
    from datetime import datetime, timezone
    s = {"state": "ACTIVE", "end_date": "2027-02-15T00:00:00Z", "items_as_list": [{"product": "A", "total": 2}]}
    views, _ = a.future_estimate([{"id": 1, "name": "Acme"}], {1: [s]}, {"perushinnasto": {"A": 10.0}}, [], datetime(2026, 12, 1, tzinfo=timezone.utc))
    assert views["year"] == [("2027", 1, 20.0)]


def forecast_client(monkeypatch, tmp_path, pricing, fail=False, products=("A",)):
    monkeypatch.setattr(a, "SETTINGS_FILE", str(tmp_path / "settings.json"))
    monkeypatch.setattr(a, "SETTINGS", {"pricing": pricing})
    calls = []

    class R:
        ok, status_code, text = True, 200, ""
        def __init__(self, body): self.body = body
        def raise_for_status(self):
            if not self.ok:
                raise a.requests.HTTPError(self.status_code)
        def json(self): return self.body
    def call(m, p, params=None, **kw):
        calls.append(p)
        if fail:
            raise a.requests.ConnectionError("down")
        if p == "/customers":
            return R([{"id": 7, "name": "Acme"}] if (params or {}).get("page") == 0 else [])
        if p == "/pricelist/pl1":
            return R({"name": "Base", "currency": "EUR", "term_items": [{"term": "ONE_YEAR", "items_as_list": [{"product": "A", "price": "10"}]}]})
        assert p == "/customers/7/servicesubscriptions"
        return R([{"state": "ACTIVE", "autorenew": True, "end_date": "2099-02-15T00:00:00Z",
                   "items_as_list": [{"product": p, "current_total": 3} for p in products]}])
    monkeypatch.setattr(a.spp, "call", call)
    c = a.app.test_client()
    with c.session_transaction() as s:
        s["user"], s["csrf"] = "u", "t"
        s["login_at"] = int(time.time())
    return c, calls


BASE = {"own_account": "Mintly Oy", "base": "pl1", "reseller": "", "special": []}


def test_dashboard_future_estimate_card(monkeypatch, tmp_path):
    c, calls = forecast_client(monkeypatch, tmp_path, BASE)
    page = c.get("/dashboard").get_data(as_text=True)
    assert "Future income estimate" in page and "Load estimate" in page and 'id="fv-month"' not in page and not calls
    page = c.get("/dashboard?forecast=1").get_data(as_text=True)
    assert "<td>2099-02</td>" in page and "<td>2099 Q1</td>" in page and "30,00" in page and "<td>EUR</td>" in page
    assert 'id="fv-year" value="year" checked' in page and "Load estimate" not in page
    assert page.index('id="fv-year"') < page.index('id="fv-month"')
    menu = ['<div class="group">Customer management</div>', 'href="/customers"', 'href="/bulk/subscriptions"',
            'href="/bulk/inventory"', '<div class="group">Reports</div>', 'href="/issuance"']
    assert [page.index(m) for m in menu] == sorted(page.index(m) for m in menu)
    assert "Perushinnasto" not in page and "Jälleenmyyjä" not in page  # reseller list unset: its warning is hidden
    c, _ = forecast_client(monkeypatch, tmp_path / "nobase", {**BASE, "base": ""})
    page = c.get("/dashboard?forecast=1").get_data(as_text=True)
    assert "No price list is chosen for &#39;Perushinnasto&#39;" in page and "Jälleenmyyjä" not in page
    assert "1 product had no price and adds 0" in page
    c, _ = forecast_client(monkeypatch, tmp_path / "two", {**BASE, "base": ""}, products=("A", "B"))
    assert "2 products had no price and add 0" in c.get("/dashboard?forecast=1").get_data(as_text=True)


def test_dashboard_future_estimate_survives_spp_failure(monkeypatch, tmp_path):
    c, calls = forecast_client(monkeypatch, tmp_path, BASE, fail=True)
    r = c.get("/dashboard?forecast=1")
    assert r.status_code == 200 and "could not be loaded from SPP" in r.get_data(as_text=True) and calls
    assert not (tmp_path / "forecast.json").exists()  # errors are never saved
    r = c.post("/dashboard/forecast", data={"csrf": "t"})
    assert r.location.endswith("/dashboard?forecast=1&failed=1") and not (tmp_path / "forecast.json").exists()


def test_dashboard_future_estimate_keeps_saved_copy_when_one_customer_fails(monkeypatch, tmp_path):
    c, calls = forecast_client(monkeypatch, tmp_path, BASE)
    f = tmp_path / "forecast.json"
    old = (a.datetime.now(a.timezone.utc) - a.timedelta(hours=25)).isoformat(timespec="seconds")
    f.write_text(json.dumps({"updated": old, "views": {"month": [["2098-01", 9, 1.0]], "quarter": [], "year": []},
                             "missing": 0, "cur": "EUR", "warn": []}))
    saved, call = f.read_text(), a.spp.call

    def many(m, p, params=None, **kw):  # 8 customers; customer 5's subscriptions fail
        if p == "/customers":
            r = call(m, p, params)
            r.body = [{"id": i, "name": f"C{i}"} for i in range(1, 9)] if r.body else []
            return r
        r = call(m, "/customers/7/servicesubscriptions")
        if p == "/customers/5/servicesubscriptions":
            r.raise_for_status = lambda: (_ for _ in ()).throw(a.requests.HTTPError("500"))
        return r
    monkeypatch.setattr(a.spp, "call", many)
    page = c.get("/dashboard?forecast=1").get_data(as_text=True)
    assert "could not be loaded from SPP" in page and "<td>2098-01</td>" in page and f.read_text() == saved


def test_spp_token_fetched_once_across_threads(monkeypatch):
    import threading, time
    posts, go = [], threading.Event()

    def post(*args, **kw):
        posts.append(1)
        time.sleep(0.05)  # let the other threads reach token() while this fetch runs
        return type("R", (), {"raise_for_status": lambda s: None, "json": lambda s: {"access_token": "tok", "expires_in": 300}})()
    monkeypatch.setattr(a.requests, "post", post)
    s = a.SPP({"client_id": "id", "client_secret": "sec", "token_url": "https://t"})
    out = []
    ts = [threading.Thread(target=lambda: (go.wait(), out.append(s.token()))) for _ in range(8)]
    for t in ts:
        t.start()
    go.set()
    for t in ts:
        t.join()
    assert out == ["tok"] * 8 and len(posts) == 1


def test_dashboard_future_estimate_is_cached(monkeypatch, tmp_path):
    c, calls = forecast_client(monkeypatch, tmp_path, BASE)
    first = c.get("/dashboard?forecast=1").get_data(as_text=True)
    saved = json.loads((tmp_path / "forecast.json").read_text(encoding="utf-8"))
    assert set(saved) == {"updated", "views", "missing", "cur", "warn"} and saved["views"]["month"] == [["2099-02", 1, 30.0]]
    calls.clear()
    page = c.get("/dashboard?forecast=1").get_data(as_text=True)
    assert not calls and "Updated " + saved["updated"][:10] in page and " UTC" in page and "<td>2099-02</td>" in page
    assert first.split('class="card fc"')[1] == page.split('class="card fc"')[1]  # cached and fresh render the same
    assert 'action="/dashboard/forecast"' in page and "Refresh" in page


def test_dashboard_future_estimate_expires_after_24h(monkeypatch, tmp_path):
    c, calls = forecast_client(monkeypatch, tmp_path, BASE)
    f = tmp_path / "forecast.json"
    for hours, reload in ((1, False), (25, True)):
        old = (a.datetime.now(a.timezone.utc) - a.timedelta(hours=hours)).isoformat(timespec="seconds")
        f.write_text(json.dumps({"updated": old, "views": {"month": [], "quarter": [], "year": []}, "missing": 0, "cur": "EUR", "warn": []}))
        calls.clear()
        c.get("/dashboard?forecast=1")
        assert bool(calls) == reload and (json.loads(f.read_text())["updated"] > old) == reload
    f.write_text(json.dumps({"updated": "2099-01-01T00:00:00", "views": {}, "missing": 0, "cur": "EUR", "warn": []}))
    calls.clear()
    assert c.get("/dashboard?forecast=1").status_code == 200 and calls  # no timezone: treated as no cache, not a crash


def test_dashboard_future_estimate_shown_on_plain_visit(monkeypatch, tmp_path):
    c, calls = forecast_client(monkeypatch, tmp_path, BASE)
    f = tmp_path / "forecast.json"
    old = (a.datetime.now(a.timezone.utc) - a.timedelta(hours=25)).isoformat(timespec="seconds")
    f.write_text(json.dumps({"updated": old, "views": {"month": [["2098-01", 9, 1.0]], "quarter": [], "year": []},
                             "missing": 0, "cur": "EUR", "warn": []}))
    saved = f.read_text()
    page = c.get("/dashboard").get_data(as_text=True)
    assert not calls and "<td>2098-01</td>" in page and "Updated " + old[:10] in page and " UTC" in page
    assert 'action="/dashboard/forecast"' in page and "Load estimate" not in page and f.read_text() == saved
    f.write_text(json.dumps({"updated": "2099-01-01T00:00:00", "views": {}, "missing": 0, "cur": "EUR", "warn": []}))
    r = c.get("/dashboard")
    assert r.status_code == 200 and "Load estimate" in r.get_data(as_text=True) and not calls  # no timezone: no copy


def test_dashboard_future_estimate_refresh(monkeypatch, tmp_path):
    c, calls = forecast_client(monkeypatch, tmp_path, BASE)
    f = tmp_path / "forecast.json"
    old = a.datetime.now(a.timezone.utc).isoformat(timespec="seconds")
    f.write_text(json.dumps({"updated": old, "views": {"month": [["2098-01", 9, 1.0]], "quarter": [], "year": []},
                             "missing": 0, "cur": "EUR", "warn": []}))
    r = c.post("/dashboard/forecast", data={"csrf": "t"})
    assert calls and r.status_code == 302 and r.location.endswith("/dashboard?forecast=1")
    assert json.loads(f.read_text())["views"]["month"] == [["2099-02", 1, 30.0]]
    # SPP down: the saved tables stay, with the error above them, and the redirect target makes no second load
    monkeypatch.setattr(a, "load_forecast", lambda: calls.append("load") or {"error": a.LOAD_ERROR})
    calls.clear()
    r = c.post("/dashboard/forecast", data={"csrf": "t"})
    assert r.location.endswith("/dashboard?forecast=1&failed=1") and calls == ["load"]
    page = c.get(r.location).get_data(as_text=True)
    assert calls == ["load"] and "could not be loaded from SPP" in page and "<td>2099-02</td>" in page
    assert json.loads(f.read_text())["views"]["month"] == [["2099-02", 1, 30.0]]


def test_pricing_save_clears_forecast(monkeypatch, tmp_path):
    c, _ = forecast_client(monkeypatch, tmp_path, BASE)
    f = tmp_path / "forecast.json"
    f.write_text("{}")
    form = {"csrf": "t", "own_account": "Mintly Oy", "base": "pl1", "reseller": ""}
    assert "pricing=invalid" in c.post("/settings/pricing", data={**form, "base": "../x"}).location and f.exists()
    assert "pricing=saved" in c.post("/settings/pricing", data=form).location and not f.exists()


def test_report_filters_issue_date_range():
    from datetime import date, datetime as D
    rows = [{"status": "Issued", "issued": D(2026, 1, 1, 9)}, {"status": "Issued", "issued": D(2026, 1, 15, 23, 59)},
            {"status": "Revoked", "issued": date(2026, 1, 31)}, {"status": "Issued", "issued": None}, {"status": "Issued", "issued": "x"}]
    f = lambda **kw: a.report_filters(rows, {"status": "", **kw})
    assert f(**{"from": "2026-01-15", "to": "2026-01-31"}) == rows[1:3]      # both boundary days included
    assert f(**{"from": "2026-01-15"}) == rows[1:3] and f(to="2026-01-15") == rows[:2]
    assert f(**{"from": "2026-02-01", "to": "2026-01-01"}) == []            # From after To: nothing, no swap
    assert f() == rows and f(**{"from": "garbage"}) == rows and f(to="2026-13-01") == rows  # invalid date: no bound
    assert a.report_filters(rows, {"from": "2026-01-01", "to": "2026-01-31"}) == rows[:2]   # default status Issued
    assert a.report_filters(rows, {"status": "Revoked", "to": "2026-01-31"}) == [rows[2]]
    assert f(**{"from": "15/01/2026", "to": "31/01/2026"}) == rows[1:3]      # DD/MM/YYYY works like ISO


def test_report_filters_customer_search():
    rows = [{"status": "Issued", "customer_name": "ACME Oy", "reseller_name": "R1"},
            {"status": "Revoked", "customer_name": "Big Acme", "reseller_name": "R2"},
            {"status": "Issued", "customer_name": "Other", "reseller_name": "R1"},
            {"status": "Issued", "customer_name": None}, {"status": "Issued"}]
    f = lambda **kw: a.report_filters(rows, {"status": "", **kw})
    assert f(q="  acme ") == rows[:2] and f(q="BIG") == [rows[1]]   # case-insensitive contains, trimmed
    assert f(q="") == rows and f(q="   ") == rows and f() == rows   # empty: no filter
    assert f(q="acme", reseller="R1") == [rows[0]] and a.report_filters(rows, {"q": "acme"}) == [rows[0]]
    assert f(q="acme", customer="Big Acme") == [rows[1]] and f(q="other", customer="ACME Oy") == []


def test_iso_day_formats():
    from datetime import date
    assert a.iso_day("25/11/2026") == a.iso_day(" 2026-11-25 ") == date(2026, 11, 25)
    assert a.iso_day("15/01/2026") == a.iso_day("2026-01-15") == date(2026, 1, 15)
    assert a.iso_day("") is None and a.iso_day("garbage") is None and a.iso_day("31/02/2026") is None


def year_rows():
    from datetime import datetime as D
    issued = [("Acme", (2022, 9)), ("Acme", (2022, 10)), ("Bee", (2023, 6)), ("Acme", (2024, 2)), ("Acme", (2024, 2)),
              ("Bee", (2024, 11)), ("Acme", (2025, 1)), ("Bee", (2025, 3))] + [("Bee", (2025, 6))] * 3 + \
             [("Acme", (2026, 1)), ("Bee", (2026, 3)), ("Bee", (2026, 3)), ("Bee", (2026, 6))]
    return [{"customer_name": n, "issued": D(y, m, 5)} for n, (y, m) in issued]


def test_yearly_issued_averages_and_compare_years():
    rows = year_rows()
    yr = a.yearly_issued(rows, "", ["2026", "2025", "2022"])
    assert yr["2026"] == [1, 0, 2, 0, 0, 1] + [None] * 6                     # after the latest data month: None
    assert yr["2025"] == [1, 0, 1, 0, 0, 3, 0, 0, 0, 0, 0, 0]
    assert yr["2022"] == [None] * 8 + [1, 1, 0, 0]                           # data starts Sep 2022: earlier months None
    assert a.avg(yr["2026"]) == 0.7 and a.avg(yr["2025"]) == 0.4 and a.avg(yr["2022"]) == 0.5  # 4/6, 5/12, 2/4
    assert a.yearly_issued(rows, "Bee", ["2025"])["2025"][:6] == [0, 0, 1, 0, 0, 3]
    assert a.avg([c for _, c in a.monthly_issued(rows)]) == 0.3              # Jul 2025 - Jun 2026: 4 / 12
    comparable = ["2025", "2024", "2023", "2022"]
    assert a.compare_years(["2025", "2024", "2025", "abc", "1999", "2023", "2022", "2026"], comparable) == ["2025"]
    assert a.compare_years(["abc", "2026", "2024", "2023"], comparable) == ["2024"]
    assert a.compare_years(["", "20250", "2026"], comparable) == []


def test_dashboard_compares_years(monkeypatch):
    monkeypatch.setattr(a, "issuance_data", lambda: {"name": "issued.xlsx", "rows": year_rows()})
    monkeypatch.setattr(a, "forecast_cached", lambda: None)
    c = a.app.test_client()
    with c.session_transaction() as s:
        s["user"] = "u"
        s["login_at"] = int(time.time())
    page = c.get("/dashboard").get_data(as_text=True)
    assert "4 in the last 12 months" in page and "Jul 2025 0" in page and "Jun 2026 1" in page and "Avg 0.3" in page
    assert '<select name="cy" style="font-size:14px"><option value="">No comparison</option>' in page and 'type="checkbox"' not in page
    assert all(f'<option value="{y}">{y}</option>' in page for y in ("2025", "2024", "2023", "2022")) and 'value="2026"' not in page
    assert 'aria-label="Customer"' in page and ">Customer<input" not in page
    assert "<th>Average</th>" in page and 'class="mlegend"' not in page
    page = c.get("/dashboard?cy=2025").get_data(as_text=True)
    assert page.count('class="mgrp"') == 12 and page.count('class="mbar" tabindex="0"') == 6 + 12
    assert '<option value="2025" selected>2025</option>' in page and "<span><i" in page
    assert "Jun 2026 1" in page and "Jun 2025 3" in page and "Jul 2026" not in page and "2026 average 0.7" in page
    assert '<th style="text-align:right">2026</th><th style="text-align:right">2025</th>' in page
    assert "<td>Jul</td><td style=\"text-align:right\">–</td>" in page and "<th>Average</th>" in page
    assert "4 in the last 12 months" in page                                 # subtitle stays on the last 12 months
    r = c.get("/dashboard?cy=2025&cy=2024&cy=2023&cy=2022&cy=abc&cy=1999")
    page = r.get_data(as_text=True)
    assert r.status_code == 200 and page.count('<th style="text-align:right">20') == 2  # 2026 + 2025 only
    assert "Jun 2025 3" in page and "Feb 2024 2" not in page and "2024 average" not in page and "abc" not in page
    page = c.get("/dashboard?ic=Bee&cy=2025").get_data(as_text=True)
    assert "Jun 2026 1" in page and "Jan 2026 0" in page and "Jun 2025 3" in page and "Jan 2025 0" in page
    assert 'href="/dashboard?cy=2025">All customers' in page
    page = c.get("/dashboard?cy=2022").get_data(as_text=True)                # data starts Sep 2022: no Jan-Aug entries
    assert "Sep 2022 1, Oct 2022 1, Nov 2022 0, Dec 2022 0, 2022 average 0.5" in page and "Jan 2022" not in page
    assert "2022 · avg 0.5" in page and "2026 · avg 0.7" in page                # averages in the legend
