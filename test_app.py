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
    assert len(jobs) == 1 and jobs[0]["json"] == {"service_request": {"term": "TWO_YEARS", "autorenew": False, "plan": "ENTERPRISE_NO_CLM"}}
    assert [n for n, _ in errs] == [3, 4, 5]


def test_inventory_groups_and_encodes():
    jobs, errs = a.parse_inv([
        {"customer_id": "7", "subscription_id": "s/1", "product": "A", "quantity": "5", "term": "ONE_YEAR"},
        {"customer_id": "7", "subscription_id": "s/1", "product": "B", "quantity": "2", "term": "ONE_YEAR"},
    ])
    assert not errs and len(jobs) == 1
    assert jobs[0]["json"]["items_as_list"] == [{"product": "A", "quantity": 5}, {"product": "B", "quantity": 2}]
    assert "s%2F1" in jobs[0]["path"]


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
