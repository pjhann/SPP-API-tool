import datetime as dt
import io
import os

import tempfile
import time
os.environ.update(SECRET_KEY="x", APP_USER="u", APP_PASSWORD="p", SPP_ACCOUNT_ID="123", SPP_CLIENT_ID="i",
                  SPP_CLIENT_SECRET="s", COOKIE_SECURE="0", SETTINGS_FILE=os.path.join(tempfile.mkdtemp(), "settings.json"))
import openpyxl
import pytest
import issuance as I


@pytest.fixture(autouse=True)
def no_forced_password_change(monkeypatch):
    import app
    monkeypatch.setattr(app, "must_change", lambda name: False)  # covered in test_app.py

OV = "scm.customer.certificate.ssl.ov.sectigo."
D = dt.datetime
PRICES = {  # group -> {SPP code: price}
    "perushinnasto": {"PUB_SSL_OV_SDC": 165, "PUB_SSL_OV_MDC": 268, "PUB_SSL_OV_MDC2": 222, "PUB_SSL_OV_MDC4": 314,
                      "PUB_SSL_OV_WC": 628, "PUB_DOMAIN_OV": 43},
    "jälleenmyyjä": {"PUB_SSL_OV_SDC": 148},
    "cgi suomi oy": {"PUB_SSL_OV_SDC": 113, "PUB_SSL_OV_WC": 423},
}
price = lambda name, code, group: PRICES.get(group.lower(), {}).get(code)


def row(cust="Acme", res="MINTLY OY", sans="dNSName=a.fi", m=OV + "single", issued=D(2026, 5, 1), **kw):
    return {"customer_name": cust, "reseller_name": res, "subject_alt_names": sans, "license_key_prefix": m,
            "issued": issued, "status": "Issued", **kw}


def test_san_count():
    assert I.san_count("dNSName=a.fi, dNSName=www.a.fi") == 1           # www of a listed name is free
    assert I.san_count("dNSName=www.b.fi") == 1                          # www alone is billed
    assert I.san_count("dNSName=*.a.fi, dNSName=x.a.fi, DNSNAME=a.fi") == 2  # *.a.fi covers a.fi, not x.a.fi
    assert I.san_count("dNSName=*.a.fi, dNSName=a.fi") == 1
    assert I.san_count("") == I.san_count(None) == 1                     # no SANs: the common name


FORTI = ("dNSName=forticlient.mednet.fi, dNSName=fovpn.mednet.fi, dNSName=fpvpn.mednet.fi, dNSName=ftvpn.mednet.fi, "
         "dNSName=www.forticlient.mednet.fi")


def test_san_count_common_name():
    assert I.san_count(FORTI, "forticlient.mednet.fi") == 3           # common name and its www are free
    assert I.san_count("dNSName=A.fi, dNSName=b.fi", " a.FI ") == 1
    assert I.san_count("dNSName=a.fi, dNSName=www.a.fi, dNSName=b.fi", "c.fi") == 2   # not listed: unchanged
    assert I.san_count("", "a.fi") == I.san_count(None) == 1
    assert I.san_count("dNSName=a.fi, dNSName=www.a.fi", "a.fi") == 1  # never below 1
    for m in ("multy", "multy.4"):
        r, = I.compute([row(m=OV + m, sans=FORTI, common_name="forticlient.mednet.fi")], price, [])
        assert (r["san_count"], r["extra_sans"]) == (3, 0)
    w, = I.compute([wc()], price, [])
    assert w["san_count"] == 1 and w["profile_sans"]


def test_price_groups():
    sp = ["CGI Suomi Oy", "OP Osuuskunta"]
    assert I.price_group("op osuuskunta ", "Elisa", sp, "Mintly Oy") == "OP Osuuskunta"  # customer first
    assert I.price_group("Acme", "CGI SUOMI OY", sp, "Mintly Oy") == "CGI Suomi Oy"      # then reseller
    assert I.price_group("Acme", "Elisa Oyj", sp, "Mintly Oy") == I.RESELLER_GROUP
    assert I.price_group("Acme", "MINTLY OY", sp, "Mintly Oy") == I.BASE_GROUP           # own account, any case
    assert I.price_group("Acme", "", sp, "Mintly Oy") == I.BASE_GROUP


def test_compute_profiles_prices_and_duplicates():
    rows = I.compute([
        row(sans="dNSName=a.fi, dNSName=www.a.fi"),                                       # OV single, 1 SAN
        row(m=OV + "multy", sans=", ".join(f"dNSName=h{i}.fi" for i in range(5))),        # OV MDC incl. 3, 5 SANs
        row(m=OV + "wildcard", sans="dNSName=*.w.fi, dNSName=w.fi", issued=D(2026, 6, 1)),  # later: duplicate
        row(m=OV + "wildcard", sans="dNSName=*.W.fi, dNSName=w.fi", issued=D(2026, 1, 1)),  # earliest: charged
        row(res="CGI Suomi Oy"),                                                          # special reseller
        row(res="Elisa Oyj"),                                                             # reseller list lacks nothing
        row(m="scm.customer.certificate.unknown", type_name=""),
    ], price, ["CGI Suomi Oy"])
    single, multi, dup, first, cgi, elisa, unknown = rows
    assert single["san_count"] == 1 and single["profile_sans"] == "OV Single Domain Certificate"
    assert single["price_profile"] == single["price_sans"] == 165
    # profile basis: MDC (3 included) + 2 extra SANs; SAN basis: 4-domain product + 1 extra
    assert multi["price_profile"] == 268 + 2 * 43 and multi["profile_sans"] == "OV Multi-Domain Certificate: 4 Domains"
    assert multi["price_sans"] == 314 + 43
    assert (dup["wildcard_dup"], first["wildcard_dup"]) == (1, 0)   # by issue date, not file order
    assert dup["licenses"] == "OV Wildcard Duplicate Certificate" and dup["price_profile"] == dup["price_sans"] == 0
    assert first["licenses"] == "OV Wildcard Certificate" and first["price_profile"] == 628
    assert cgi["group"] == "CGI Suomi Oy" and cgi["price_profile"] == 113
    assert elisa["group"] == I.RESELLER_GROUP and elisa["price_profile"] == 148
    assert unknown["friendly_name"] == "Key not found" and unknown["price_profile"] == I.NO_PRICE
    assert (single["extra_sans"], multi["extra_sans"], first["extra_sans"]) == (0, 2, 0)


def test_extra_sans_multi_domain4():
    names = ["haipastg", "haipastgapi", "haipastgapi1", "haipastgapi2", "haipastgrender", "haipastgrender1",
             "haipastgrender2", "haipastgsolr", "haipastgsolr01", "haipastgsolr02", "haipastgsov", "haipastgsov1",
             "haipastgsov2", "www.haipastg"]
    md4, = I.compute([row(m=OV + "multy.4", sans=", ".join(f"dNSName={n}.example.fi" for n in names))], price, [])
    assert (md4["san_count"], md4["extra_sans"]) == (13, 9)   # 4 included, www of a listed name is free
    two = I.compute([row(m=OV + "multy.4", sans=", ".join(f"dNSName={n}.example.fi" for n in names[:6]))], price, [])
    old = {**row(), "san_count": 1, "licenses": "x", "profile_sans": "OV Multi-Domain Certificate: 4 Domains",
           "price_profile": 0}   # stored before extra_sans existed
    [cust], _ = I.summarize([md4, *two, old], "profile")
    assert cust["extra"] == {"count": 9 + 2, "total": 0} and len(cust["profiles"][0]["rows"]) == 3



def test_extra_sans_type_name_multi_domain_n():
    names = ["ehplc", *(f"h{i}" for i in range(10)), "www.ehplc"]   # common name, 10 others, www of the common name
    sans = ", ".join(f"dNSName={n}.example.fi" for n in names)
    for m in ("multy.4", "multy"):
        r, = I.compute([row(m=OV + m, sans=sans, common_name="ehplc.example.fi",
                            type_name="Sectigo Enterprise Pro - Multi-Domain4 (OV)")], price, [])
        assert (r["san_count"], r["extra_sans"], r["extra_sans_y"]) == (10, 6, 6)
    five = ", ".join(f"dNSName=h{i}.fi" for i in range(5))
    for kw in ({}, {"type_name": "OV Multi-Domain Certificate: 3 Domains"}):
        r, = I.compute([row(m=OV + "multy", sans=five, **kw)], price, [])
        assert (r["san_count"], r["extra_sans"]) == (5, 2)   # standard or no Type Name: 3 included

def test_summarize_prices_additional_sans_separately():
    rows = I.compute([row(m=OV + "multy", sans=", ".join(f"dNSName=h{i}.fi" for i in range(5))),  # 2 extra (profile), 1 (SANs)
                      row(), row(m=OV + "multy", res="Elisa Oyj", sans="dNSName=a.fi, dNSName=b.fi, dNSName=c.fi, dNSName=d.fi")],
                     price, [])
    multi, single, no_add = rows
    assert (multi["price_profile"], multi["price_profile_excl"], multi["price_profile_extra"]) == (268 + 2 * 43, 268, 86)
    assert (multi["price_sans"], multi["price_sans_excl"], multi["price_sans_extra"], multi["extra_sans_y"]) == (314 + 43, 314, 43, 1)
    assert (single["price_profile_excl"], single["price_profile_extra"]) == (165, 0)
    assert no_add["price_profile"] == no_add["price_profile_excl"] == I.NO_PRICE and no_add["price_profile_extra"] == 0
    for basis, x_total, x_count in (("profile", 86, 2), ("sans", 43, 1)):
        inc, key = I.summarize(rows[:2], basis)
        exc, key_x = I.summarize(rows[:2], basis, "exclude")
        assert (key, key_x) == (f"price_{basis}", f"price_{basis}_excl")
        assert inc[0]["extra"] == {"count": x_count, "total": 0}            # included: count only
        assert exc[0]["extra"] == {"count": x_count, "total": x_total}      # excluded: own priced row
        assert inc[0]["total"] == exc[0]["total"] == sum(p["total"] for p in exc[0]["profiles"]) + x_total
    # one price missing: the product (MDC) or the additional SANs (reseller Zed); the certificate is unpriced either way
    p = {"perushinnasto": {"PUB_DOMAIN_OV": 43}, "zed": {"PUB_SSL_OV_SDC": 165}}
    half = I.compute([row(m=OV + "multy", sans=", ".join(f"dNSName=h{i}.fi" for i in range(5))),
                      row(res="Zed", sans="dNSName=a.fi, dNSName=b.fi")], lambda n, code, g: p.get(g.lower(), {}).get(code), ["Zed"])
    assert [r["group"] for r in half] == [I.BASE_GROUP, "Zed"]
    assert [(r["price_profile"], r["price_profile_excl"], r["price_profile_extra"]) for r in half] == [(I.NO_PRICE, I.NO_PRICE, 0)] * 2
    for mode in ("include", "exclude"):
        [c], _ = I.summarize(half, "profile", mode)
        assert (c["total"], c["missing"], c["extra"]) == (0, 2, {"count": 3, "total": 0})


def wc(**kw):
    return row(**{"m": OV + "wildcard", "sans": "dNSName=*.w.fi, dNSName=w.fi", "common_name": "*.w.fi", **kw})


def dups(*rows):
    rows = I.compute(list(rows), price, [])
    return [(r["wildcard_dup"], r["price_profile"], r["price_sans"]) for r in rows], rows


def test_wildcard_dup_ignores_revoked_earlier():
    got, (revoked, first, later) = dups(wc(status="Revoked", issued=D(2026, 1, 1)), wc(issued=D(2026, 2, 1)),
                                       wc(issued=D(2026, 3, 1)))
    assert revoked["wildcard_dup"] == 0
    assert got[1:] == [(0, 628, 628), (1, 0, 0)]
    assert first["licenses"] == "OV Wildcard Certificate" and later["licenses"] == "OV Wildcard Duplicate Certificate"


@pytest.mark.parametrize("lv", ["ov", "dv"])
def test_wildcard_dup_revoked_after_invoiced_is_duplicate(lv):
    m = f"scm.customer.certificate.ssl.{lv}.sectigo.wildcard"
    got, rows = dups(wc(m=m, issued=D(2026, 1, 1)), wc(m=m, status="Revoked", issued=D(2026, 2, 1)),
                     wc(m=m, status="Revoked", issued=D(2026, 3, 1), common_name="other.w.fi"))  # no Issued twin
    assert [g[0] for g in got] == [0, 1, 0] and got[1][1:] == (0, 0)
    assert rows[1]["licenses"] == f"{lv.upper()} Wildcard Duplicate Certificate"


def test_wildcard_dup_undated_sorts_last():
    got, _ = dups(wc(issued=None), wc(issued=D(2026, 2, 1)))
    assert got == [(1, 0, 0), (0, 628, 628)]


@pytest.mark.parametrize("lv", ["ov", "dv"])
def test_wildcard_dup_restarts_each_year(lv):
    m = f"scm.customer.certificate.ssl.{lv}.sectigo.wildcard"
    rows = I.compute([wc(m=m, issued=D(2026, 3, 1)), wc(m=m, issued=D(2027, 1, 1)), wc(m=m, issued=D(2027, 6, 1))],
                     price, [])
    assert [r["wildcard_dup"] for r in rows] == [0, 0, 1]
    assert [r["licenses"] for r in rows] == [f"{lv.upper()} Wildcard Certificate"] * 2 + \
        [f"{lv.upper()} Wildcard Duplicate Certificate"]
    if lv == "ov":
        assert [r["price_profile"] for r in rows] == [628, 628, 0]


def test_wildcard_dup_undated_matches_dated_any_year():
    got, _ = dups(wc(issued=None), wc(issued=D(2025, 2, 1)))
    assert got == [(1, 0, 0), (0, 628, 628)]


def test_wildcard_dup_undated_without_dated_match():
    assert dups(wc(issued=None))[0] == [(0, 628, 628)]
    assert dups(wc(issued=None), wc(issued=None))[0] == [(0, 628, 628), (1, 0, 0)]


def test_wildcard_dup_revoked_in_year_without_issued():
    got, _ = dups(wc(status="Revoked", issued=D(2027, 1, 1)), wc(issued=D(2026, 1, 1)))
    assert got[0][0] == 0 and got[1] == (0, 628, 628)


def test_wildcard_dup_ignores_other_products():
    got, _ = dups(wc(m="scm.customer.certificate.ssl.ev.sectigo.wildcard", issued=D(2026, 1, 1)),
                  wc(m="scm.customer.certificate.ssl.dvovev.flex", issued=D(2026, 1, 2)), wc(issued=D(2026, 2, 1)))
    assert [g[0] for g in got] == [0, 0, 0] and got[2] == (0, 628, 628)


def test_wildcard_dup_needs_same_common_name():
    got, _ = dups(wc(common_name="*.w.fi", issued=D(2026, 1, 1)), wc(common_name="w.fi", issued=D(2026, 2, 1)))
    assert got == [(0, 628, 628), (0, 628, 628)]


def test_wildcard_dup_common_name_ignores_case():
    got, _ = dups(wc(common_name=" *.W.fi", issued=D(2026, 1, 1)), wc(common_name="*.w.FI", issued=D(2026, 2, 1)))
    assert got == [(0, 628, 628), (1, 0, 0)]


def xlsx(header, rows):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Raw data"
    ws.append(header)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


HEADER = ["SPP Customer Name", "Partner Account Name", "Id", "Customer Id", "Status", "Common Name",
          "Subject Alt Names", "Issued", "License Key Prefix", "Type Name"]  # Sectigo order: Id/Customer Id in C/D


def test_read_xlsx_by_header_and_missing_columns():
    rows = I.read_xlsx(xlsx(HEADER, [["Acme", "MINTLY OY", 7, 70, "Issued", "a.fi", "dNSName=a.fi", D(2026, 5, 1), OV + "single", None],
                                     [None] * 10]))
    assert len(rows) == 1 and rows[0]["id"] == 7 and rows[0]["customer_name"] == "Acme"
    try:
        I.read_xlsx(xlsx(["Id", "Status"], [[1, "Issued"]]))
        raise AssertionError("expected ValueError")
    except ValueError as e:
        assert "SPP Customer Name" in str(e)
    try:
        I.read_xlsx(io.BytesIO(b"not excel"))
        raise AssertionError("expected ValueError")
    except ValueError:
        pass


def test_write_xlsx_keeps_formula_text_as_text():
    buf = io.BytesIO()
    I.write_xlsx(I.compute([row(cust="=HYPERLINK(\"x\")", m=OV + "multy", sans=", ".join(f"dNSName=h{i}.fi" for i in range(5)))],
                           price, []), buf)
    buf.seek(0)
    ws = openpyxl.load_workbook(buf)["Formulated data"]
    assert ws["C2"].value == '=HYPERLINK("x")' and ws["C2"].data_type == "s"
    head = [c.value for c in ws[1]]
    i = head.index("SAN Count")
    assert head[i + 1] == "Additional SANs" and ws.cell(2, i + 2).value == 2


def test_issuance_routes(monkeypatch, tmp_path):
    import app as a
    monkeypatch.setattr(a, "SETTINGS_FILE", str(tmp_path / "s.json"))
    monkeypatch.setattr(a, "SETTINGS", {"pricing": {"own_account": "Mintly Oy", "base": "pl-1", "reseller": "",
                                                    "special": [{"name": "CGI Suomi Oy", "list": "pl-2"}]}})
    lists = {"/pricelist/pl-1": {"name": "Base", "currency": "EUR", "term_items": [
        {"term": "TWO_YEARS", "items_as_list": [{"product": "PUB_SSL_OV_SDC", "price": "999"}]},
        {"term": "ONE_YEAR", "items_as_list": [{"product": "PUB_SSL_OV_SDC", "price": "165.00", "enabled": True},
                                               {"product": "PUB_SSL_OV_WC", "price": "628", "enabled": False}]}]},
        "/pricelist/pl-2": {"name": "CGI", "currency": "EUR", "modifier_rate": "5",
                            "term_items": [{"term": "ONE_YEAR", "enabled": True, "items": {"children": [  # tree, as SPP returns it
                                {"friendly_name": "Public Certificates", "level": "FAMILY", "children": [
                                    {"product": "PUB_SSL_OV_SDC", "price": "113", "enabled": True, "level": "PRODUCT"}]}]}}]}}

    class R:
        def __init__(self, p): self.p = p
        def raise_for_status(self): pass
        def json(self): return lists[self.p]
    monkeypatch.setattr(a.spp, "call", lambda m, p, **kw: R(p))
    c = a.app.test_client()
    with c.session_transaction() as s:
        s["user"], s["csrf"] = "u", "t"
        s["login_at"] = int(time.time())
    up = xlsx(HEADER, [["Acme", "MINTLY OY", 1, 10, "Issued", "a.fi", "dNSName=a.fi", D(2026, 5, 1), OV + "single", None],
                       ["Bee", "CGI Suomi Oy", 2, 20, "Issued", "b.fi", "dNSName=b.fi", D(2026, 6, 1), OV + "single", None],
                       ["Cee", "MINTLY OY", 3, 30, "Issued", "*.c.fi", "dNSName=*.c.fi", D(2026, 6, 1), OV + "wildcard", None],
                       ["Old", "MINTLY OY", 4, 40, "Expired", "o.fi", "dNSName=o.fi", D(2025, 1, 1), OV + "single", None]])
    r = c.post("/issuance", data={"csrf": "t", "file": (up, "issued.xlsx")})
    assert r.status_code == 302
    page = c.get(r.location).get_data(as_text=True)
    assert page.count("<h1") == 1                                             # page name only in the top card
    assert "Acme" in page and "Bee" in page and "Old" not in page              # default filter: Issued
    assert "278,00" in page                                                     # 165 + 113; WC disabled -> unpriced
    assert "No price list is chosen for &#39;Jälleenmyyjä&#39;" in page and "modifier rate of 5" in page
    assert 'value="include" checked' in page and "additional SANs included" in page   # default
    page = c.get(r.location + "?extra=exclude").get_data(as_text=True)
    assert 'value="exclude" checked' in page and "additional SANs on their own row" in page and "278,00" in page
    for row_ in a.issuance_data()["rows"]:
        row_.pop("price_profile_excl")                                          # as stored before this option
    assert 'value="include" checked' in c.get(r.location + "?extra=exclude").get_data(as_text=True)
    page = c.get(r.location + "?status=&from=2025-01-01&to=2025-01-01").get_data(as_text=True)
    assert "Old" in page and "Acme" not in page
    page = c.get(r.location + "?status=&from=2026-06-01&to=2026-06-30").get_data(as_text=True)
    assert "Bee" in page and "Cee" in page and "Acme" not in page and "Old" not in page
    assert 'type="text" name="from" placeholder="DD/MM/YYYY" value="01/06/2026"' in page
    assert 'type="text" name="to" placeholder="DD/MM/YYYY" value="30/06/2026"' in page
    dmy = c.get(r.location + "?status=&from=01/06/2026&to=30/06/2026").get_data(as_text=True)
    assert all((n in dmy) == (n in page) for n in ("Acme", "Bee", "Cee", "Old")) and "278,00" not in dmy
    page = c.get(r.location + "?status=&from=garbage").get_data(as_text=True)
    assert 'name="from" placeholder="DD/MM/YYYY" value="garbage"' in page and "Acme" in page and "Old" in page
    assert 'name="year"' not in page and 'name="month"' not in page
    for q in ("from=2026-06-01&to=2026-06-30", "from=01/06/2026&to=30/06/2026"):
        ws = openpyxl.load_workbook(io.BytesIO(c.get("/issuance/download?status=&" + q).data))["Formulated data"]
        assert ws.max_row == 3 and {ws["C2"].value, ws["C3"].value} == {"Bee", "Cee"}
    page = c.get(r.location + "?year=2025&month=2025-03").get_data(as_text=True)  # old params are ignored
    assert "Acme" in page and "Bee" in page and "Cee" in page and "Old" not in page
    dl = c.get("/issuance/download?status=Issued&customer=Bee")
    ws = openpyxl.load_workbook(io.BytesIO(dl.data))["Formulated data"]
    assert ws.max_row == 2 and ws["C2"].value == "Bee"
    a.save_users({"u": {"hash": None, "role": "admin"}, "someone-else": {"hash": a.generate_password_hash("pw-someone-else-1"), "role": "user"}})
    with c.session_transaction() as s:
        s["user"] = "someone-else"
        s["login_at"] = int(time.time())
    assert "Bee" in c.get("/issuance").get_data(as_text=True)    # saved data is shared: other users see it too
    a.ISSUANCE.update(mtime=None, data=None)                        # as after a restart: read back from disk
    page = c.get("/dashboard").get_data(as_text=True)
    assert "Certificates issued per month" in page and "3 in the last 12 months" in page  # Jul 2025 - Jun 2026
    assert "Jul 2025 0" in page and "Jan 2025" not in page          # the 2025-01 certificate is outside the 12 months
    assert "May 2026 1" in page and "Jun 2026 2" in page            # issue month, any status
    page = c.get("/dashboard?ic=Bee").get_data(as_text=True)
    assert "1 in the last 12 months" in page and "Jun 2026 1" in page and "May 2026 0" in page
    assert c.post("/issuance/purge", data={"csrf": "t"}).status_code == 302
    page = c.get("/issuance?msg=Issuance+data+deleted.").get_data(as_text=True)
    assert "Issuance data deleted" in page and page.count("<h1") == 1
    assert "No issuance data yet" in c.get("/dashboard").get_data(as_text=True) and c.get("/issuance/download").status_code == 404
    with c.session_transaction() as s:
        s["user"] = "u"
        s["login_at"] = int(time.time())
    assert "Choose the issuance export" in c.post("/issuance", data={"csrf": "t", "file": (io.BytesIO(b"x"), "a.csv")}).get_data(as_text=True)


def test_pricing_settings_saved(monkeypatch, tmp_path):
    import app as a
    monkeypatch.setattr(a, "SETTINGS_FILE", str(tmp_path / "s.json"))
    monkeypatch.setattr(a, "SETTINGS", {})
    c = a.app.test_client()
    with c.session_transaction() as s:
        s["user"], s["csrf"] = "u", "t"
        s["login_at"] = int(time.time())
    form = {"csrf": "t", "own_account": "Mintly Oy", "base": "pl-1", "reseller": "pl-2",
            "special_name": ["Kesko Corporation", "", "OP Osuuskunta"], "special_list": ["pl-3", "pl-x", "pl-4"]}
    assert "pricing=saved" in c.post("/settings/pricing", data=form).location
    assert a.pricing()["special"] == [{"name": "Kesko Corporation", "list": "pl-3"}, {"name": "OP Osuuskunta", "list": "pl-4"}]
    assert "pricing=invalid" in c.post("/settings/pricing", data={**form, "base": "../x"}).location
