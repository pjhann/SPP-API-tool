import os
os.environ.update(SECRET_KEY="x", APP_USER="u", APP_PASSWORD="p", SPP_ACCOUNT_ID="123",
                  SPP_CLIENT_ID="i", SPP_CLIENT_SECRET="s", COOKIE_SECURE="0")
import io
import app as a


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
    jobs, errs = a.parse_inv([
        {"customer_id": "7", "subscription_id": "s/1", "product": "PUB_SSL_DV_SDC", "quantity": "5", "term": "ONE_YEAR"},
        {"customer_id": "7", "subscription_id": "s/1", "product": "pub_ssl_ev_mdc", "quantity": "2", "term": "ONE_YEAR",
         "start_date": "2027-01-01"},
        {"customer_id": "7", "subscription_id": "s/1", "product": "NOPE", "quantity": "1"},
        {"customer_id": "7", "subscription_id": "s/1", "product": "PRIV_SSL", "quantity": "0"},
        {"customer_id": "7", "subscription_id": "s/1", "product": "PRIV_SSL", "quantity": "1", "colour": "x"},
    ])
    assert [n for n, _ in errs] == [4, 5, 6] and len(jobs) == 2
    assert jobs[0]["json"] == {"items_as_list": [{"product": "PUB_SSL_DV_SDC", "current_total": 5}], "term": "ONE_YEAR"}
    assert jobs[1]["json"]["start_date"] == "2027-01-01T00:00:00Z"
    assert "s%2F1" in jobs[0]["path"]


def test_eula_goes_into_service_request():
    jobs, _ = a.parse_subs([{"customer_id": "7", "eula_recipient_email": "x@y.z", "start_date": "2027-01-01"}])
    assert jobs[0]["json"] == {"service_request": {"service_type": "SCM_ENTERPRISE", "eula_recipient_email": "x@y.z"},
                               "start_date": "2027-01-01T00:00:00Z"}


def test_report(monkeypatch):
    customers = [{"id": "c1", "name": "Acme", "services": [{"service_id": "s1", "scm_uri": "https://cert-manager.com/customer/acme"}]},
                 {"id": "c2", "name": "Other", "services": [{"service_id": "s2", "scm_uri": "https://cert-manager.com/customer/other"}]}]
    usages = [{"service": {"id": "s1"}, "items": {"children": [{"product": "PUB_SSL", "children": [
        {"product": "PUB_SSL_DV_SDC", "used": 3, "capacity": 10, "overage": 0}]}]}}]
    subs = [{"id": "sub1", "service_id": "s1", "state": "ACTIVE", "current_plan": {"plan": "ENTERPRISE_NO_CLM"},
             "items_as_list": [{"product": "PUB_SSL_DV_SDC", "current_total": 10}]}]
    pages = {"/customers": customers, "/usages": usages}
    monkeypatch.setattr(a, "all_pages", lambda path: pages[path])

    class R:
        ok, status_code = True, 200
        def raise_for_status(self): pass
        def json(self): return subs
    called = []
    monkeypatch.setattr(a.spp, "call", lambda m, p, **kw: called.append(p) or R())
    rows, missing = a.build_report(["ACME", "https://cert-manager.com/customer/nobody/"])
    assert missing == ["https://cert-manager.com/customer/nobody/"] and called == ["/customers/c1/servicesubscriptions"]
    assert len(rows) == 1 and rows[0]["purchased"] == 10 and rows[0]["used"] == 3 and rows[0]["plan"] == "ENTERPRISE_NO_CLM"


class FakeResp:
    status_code, text = 201, "{}"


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
    r = c.post("/bulk/subscriptions/preview", data={"csrf": "t", "file": (io.BytesIO(b"customer_id,term\n7,ONE_YEAR\n"), "a.csv")})
    token = r.get_data(as_text=True).split('name="token" value="')[1].split('"')[0]
    assert not calls  # preview sends nothing
    assert c.post("/bulk/run", data={"csrf": "t", "token": token}).status_code == 200
    assert c.post("/bulk/run", data={"csrf": "t", "token": token}).status_code == 400  # no double run
    assert calls == [("POST", "/customers/7/servicesubscriptions")]
    assert c.post("/bulk/run", data={"token": token}).status_code == 400  # csrf enforced
    r = c.post("/bulk/inventory/preview", data={"csrf": "t", "customer_id": "7", "subscription_id": "9",
                                                "qty_PUB_SSL_OV_WC": "3", "qty_PRIV_SSL": ""})
    assert "PUB_SSL_OV_WC" in r.get_data(as_text=True) and "Send 1 request" in r.get_data(as_text=True)
    assert c.get("/dashboard").status_code == 200


def test_settings(monkeypatch, tmp_path):
    monkeypatch.setattr(a, "SETTINGS_FILE", str(tmp_path / "d" / "settings.json"))
    monkeypatch.setattr(a, "SETTINGS", {})
    used = []

    class R:
        ok, status_code, text = True, 200, "[]"
    monkeypatch.setattr(a.SPP, "call", lambda self, m, p, **kw: used.append((self.c("account_id"), self.c("client_secret"))) or R())
    c = a.app.test_client()
    with c.session_transaction() as s:
        s["user"], s["csrf"] = "u", "t"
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
