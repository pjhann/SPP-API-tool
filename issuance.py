"""Issuance report: the 'Formulated data' logic of Issuance_report_template.xlsx, in Python.

Each function names the Excel column it replaces. Excel text comparisons (=, MATCH, XLOOKUP, SEARCH)
ignore case, FIND does not; that is kept here, so results match the workbook row for row.
"""
import datetime as dt
import re
from collections import defaultdict

# Raw data headers from the Sectigo export -> our field names. Columns are found by header, so their order
# in the file does not matter (Sectigo's export has Id / Customer Id in C/D, the template moved them to A/B).
RAW_COLS = {
    "id": "Id", "customer_id": "Customer Id", "customer_name": "SPP Customer Name",
    "reseller_name": "Partner Account Name", "customer_uri": "Customer Uri", "status": "Status",
    "common_name": "Common Name", "subject_alt_names": "Subject Alt Names", "ser_num": "Ser Num",
    "issued": "Issued", "expires": "Expires", "revoked": "Revoked", "license_key_prefix": "License Key Prefix",
    "type_name": "Type Name", "free_sans_count": "Free Sans Count", "comments": "Comments", "type_id": "Type Id",
    "req_type": "Req Type", "custom_fields": "Custom Fields",
}
REQUIRED = ["customer_name", "reseller_name", "status", "subject_alt_names", "issued", "license_key_prefix"]

# 'Product map' sheet: license key prefix -> (product name, SPP product code).
PRODUCT_MAP = {
    "scm.customer.certificate.ssl.dv.sectigo.flex": ("DV Flex: Single Domain, Multi-Domain, or Wildcard Certificate", "PUB_SSL_DV_FLEX"),
    "scm.customer.certificate.ssl.ov.sectigo.flex": ("OV Flex: Single Domain, Multi-Domain, or Wildcard Certificate", "PUB_SSL_OV_FLEX"),
    "scm.customer.certificate.ssl.ev.sectigo.flex": ("EV Flex: Single Domain or Multi-Domain Certificate", "PUB_SSL_EV_FLEX"),
    "scm.customer.certificate.ssl.ovev.sectigo.flex": ("OV-EV Flex: OV Flex and EV Flex", "PUB_SSL_OVEV_FLEX"),
    "scm.customer.certificate.ssl.dvovev.sectigo.flex": ("SSL Flex: DV Flex and OV Flex and EV Flex", "PUB_SSL_ALL_FLEX"),
    "scm.customer.certificate.ssl.dv.sectigo.single": ("DV Single Domain Certificate", "PUB_SSL_DV_SDC"),
    "scm.customer.certificate.ssl.dv.sectigo.multy": ("DV Multi-Domain Certificate", "PUB_SSL_DV_MDC"),
    "scm.customer.certificate.ssl.dv.sectigo.wildcard": ("DV Wildcard Certificate", "PUB_SSL_DV_WC"),
    "scm.customer.certificate.ssl.ov.sectigo.single": ("OV Single Domain Certificate", "PUB_SSL_OV_SDC"),
    "scm.customer.certificate.ssl.ov.sectigo.multy.2": ("OV Multi-Domain Certificate: 2 Domains", "PUB_SSL_OV_MDC2"),
    "scm.customer.certificate.ssl.ov.sectigo.multy": ("OV Multi-Domain Certificate: 3 Domains", "PUB_SSL_OV_MDC"),
    "scm.customer.certificate.ssl.ov.sectigo.multy.4": ("OV Multi-Domain Certificate: 4 Domains", "PUB_SSL_OV_MDC4"),
    "scm.customer.certificate.ssl.ov.sectigo.wildcard": ("OV Wildcard Certificate", "PUB_SSL_OV_WC"),
    "scm.customer.certificate.ssl.ev.sectigo.single": ("EV Single Domain Certificate", "PUB_SSL_EV_SDC"),
    "scm.customer.certificate.ssl.ev.sectigo.multy": ("EV Multi-Domain Certificate", "PUB_SSL_EV_MDC"),
    "scm.customer.certificate.ssl.dvovev.sectigo.multy.flex": ("Additional Domain Flex: Single Domain or Wildcard", "PUB_DOMAIN_FLEX"),
    "scm.customer.certificate.ssl.dv.sectigo.multy.sans": ("DV Additional Domains: Single Domain or Wildcard", "PUB_DOMAIN_DV"),
    "scm.customer.certificate.ssl.ov.sectigo.multy.sans": ("OV Additional Domains: Single Domain or Wildcard", "PUB_DOMAIN_OV"),
    "scm.customer.certificate.ssl.ev.sectigo.multy.sans": ("EV Additional Domains: Single Domain", "PUB_DOMAIN_EV"),
    "scm.customer.certificate.client.emailov.sectigo.flex": ("MV or OV S/MIME Certificate with Sectigo Key Vault", "PUB_SMIME_MV_OV"),
    "scm.customer.certificate.cs.ov.sectigo": ("OV or EV Code Signing Certificate with or without Token", "PUB_CS_OV_EV"),
    "scm.customer.certificate.cs.ovev.sectigo.flex": ("OV or EV Code Signing Certificate with or without Token", "PUB_CS_OV_EV"),
    "scm.customer.certificate.mark.common.sectigo": ("Common Mark Certificate (CMC)", "PUB_MC_CMC"),
    "scm.customer.certificate.mark.verified.sectigo": ("Verified Mark Certificate (VMC)", "PUB_MC_VMC"),
    "scm.customer.certificate.mark.common.sectigo.sans": ("CMC Additional Domains", "PUB_CMC_AD"),
    "scm.customer.certificate.mark.verified.sectigo.sans": ("VMC Additional Domains", "PUB_VMC_AD"),
    "scm.customer.certificate.any.private.sectigo.flex": ("Private Flex: SSL, Client, Device, or Code Signing", "PRIV_CERT_FLEX"),
    "scm.customer.certificate.clientdevice.private.sectigo.flex": ("Private Flex: Client or Device", "PRIV_CLIENT_DEVICE_FLEX"),
    "scm.customer.certificate.ssl.private.sectigo.flex": ("Private SSL Certificate", "PRIV_SSL"),
    "scm.customer.certificate.client.private.privateca": ("Private Client Certificate", "PRIV_CLIENT"),
    "scm.customer.certificate.cs.private.privateca": ("Private Code Signing Certificate", "PRIV_CS"),
    "scm.customer.certificate.device.private.privateca": ("Private Device Certificate", "PRIV_DEVICE"),
    "scm.customer.ca.private.sectigo": ("Private CA", "PRIV_CAS"),
    "scm.customer.ca.private.trial.sectigo": ("Trial Private CA", "PRIV_TRIAL_CAS"),
    "scm.customer.ca.private.pqctrial.sectigo": ("Trial PQC Private CA", "PRIV_PQC_CAS"),
    "scm.customer.certificate.clm.flex": ("Usage name:\xa0", "CLM_ENTERPRISE"),  # as in the template's Product map
}
# 'Product mapping' sheet: SAN-based profile key -> (product name, SPP product code).
PROFILE_MAP = {
    "dv.sd": ("DV Single Domain Certificate", "PUB_SSL_DV_SDC"), "dv.md": ("DV Multi-Domain Certificate", "PUB_SSL_DV_MDC"),
    "dv.wc": ("DV Wildcard Certificate", "PUB_SSL_DV_WC"),
    "ov.sd": ("OV Single Domain Certificate", "PUB_SSL_OV_SDC"),
    "ov.md2": ("OV Multi-Domain Certificate: 2 Domains", "PUB_SSL_OV_MDC2"),
    "ov.md3": ("OV Multi-Domain Certificate: 3 Domains", "PUB_SSL_OV_MDC"),
    "ov.md4": ("OV Multi-Domain Certificate: 4 Domains", "PUB_SSL_OV_MDC4"),
    "ov.wc": ("OV Wildcard Certificate", "PUB_SSL_OV_WC"),
    "ev.sd": ("EV Single Domain Certificate", "PUB_SSL_EV_SDC"), "ev.md": ("EV Multi-Domain Certificate", "PUB_SSL_EV_MDC"),
    "dv.add": ("DV Additional Domains: Single Domain or Wildcard", "PUB_DOMAIN_DV"),
    "ov.add": ("OV Additional Domains: Single Domain or Wildcard", "PUB_DOMAIN_OV"),
    "ev.add": ("EV Additional Domains: Single Domain", "PUB_DOMAIN_EV"),
}
PROFILE_BY_NAME = {name.lower(): code for name, code in PROFILE_MAP.values()}
NO_PRICE = "No pricelist available"
BASE_GROUP, RESELLER_GROUP = "Perushinnasto", "Jälleenmyyjä"


def _s(v):
    return "" if v is None else str(v).strip()


def _dns(name):
    p = _s(name).lower()
    return p[8:].strip() if p.startswith("dnsname=") else p


def san_count(sans, common_name=""):
    """Column W: SANs that are billed. www.x is free when x is also listed; a name under a listed *.domain is free.
    When the common name is listed, it and www.<common name> are free (the product's domains don't count them).
    No SANs counts as 1 (the common name), as the template does (an empty cell reads as 0 there, counted once);
    otherwise at least 1, so a certificate whose only SAN is its common name keeps its SAN-based product."""
    if not _s(sans):
        return 1
    b = [_dns(p) for p in str(sans).split(",")]
    names, cn = set(b), _dns(common_name)
    free = {cn, "www." + cn} if cn and cn in names else set()
    return max(1, sum(1 for x in b if x and x not in free and not (x.startswith("www.") and x[4:] in names)
                      and "*." + x not in names))


def price_group(customer, reseller, special, own_account):
    """Which price list applies: a special customer, then a special reseller, then any other reseller, else base."""
    sp = {n.strip().lower(): n.strip() for n in special}
    c, r = _s(customer), _s(reseller)
    if c.lower() in sp:
        return sp[c.lower()]
    if r.lower() in sp:
        return sp[r.lower()]
    return RESELLER_GROUP if r and r.lower() != own_account.strip().lower() else BASE_GROUP


def _level(text, fmt=".{}."):
    """First of ov/dv/ev whose marker occurs in text (Excel SEARCH order in the template)."""
    t = text.lower()
    return next((lv for lv in ("ov", "dv", "ev") if fmt.format(lv) in t), "")


def compute(rows, price, special, own_account="Mintly Oy"):
    """rows: dicts keyed by RAW_COLS names. price(name, code, group) -> number or None.
    Adds the template's columns: friendly_name, licenses, wildcard_dup, san_count, extra_sans, profile_sans,
    group, price_profile, price_sans; and for pricing additional SANs on their own: extra_sans_y,
    price_profile_excl/_extra, price_sans_excl/_extra (price without them, their part). Returns the same list."""
    for r in rows:
        m = _s(r.get("license_key_prefix"))
        r["_m"], r["_h"] = m, _s(r.get("subject_alt_names"))
        r["_wc"] = "*." in r["_h"]  # FIND: case-sensitive, '*' literal
        # N: Type Name, else the product of the license key prefix
        r["friendly_name"] = _s(r.get("type_name")) or PRODUCT_MAP.get(m.lower(), ("Key not found",))[0]
        r["san_count"] = san_count(r["_h"], r.get("common_name"))  # W

    # V: among OV/DV wildcard certificates with the same customer, level, common name and SANs, per calendar year of
    # issue the Issued one issued first (then file order) is invoiced; every later one that year, of any status, is a
    # duplicate. Undated ones are duplicates of any dated invoiced one; without one, the first undated Issued is invoiced.
    cand, first = [], {}
    for i, r in enumerate(rows):
        ml = r["_m"].lower()
        r["wildcard_dup"] = 0
        if r["_wc"] and (".ov." in ml or ".dv." in ml):
            k = (_s(r.get("customer_name")).lower(), ".ov." in ml, _s(r.get("common_name")).lower(), r["_h"].lower())
            d = r.get("issued")
            g = (k, d.year if isinstance(d, dt.date) else None)
            key = (not isinstance(d, dt.date), _date_key(d), i)
            cand.append((k, g, key, r))
            if _s(r.get("status")).lower() == "issued":
                first[g] = min(first.get(g, key), key)
    dated = {k for k, y in first if y is not None}
    for k, g, key, r in cand:
        r["wildcard_dup"] = int(g[1] is None and k in dated or g in first and first[g] < key)

    for r in rows:
        m, w, dup, wc = r["_m"], r["san_count"], r["wildcard_dup"], r["_wc"]
        # O: wildcard OV/DV certificates are named by level and duplicate state, others keep N
        lvl = _level(m).upper()
        r["licenses"] = f"{lvl} Wildcard {'Duplicate Certificate' if dup == 1 else 'Certificate'}" \
            if wc and lvl in ("OV", "DV") else r["friendly_name"]
        # X: the product the certificate's SANs actually need
        o = r["licenses"].upper()
        lv = "ev" if "EV" in o else "ov" if "OV" in o else "dv" if "DV" in o else ""
        if dup and wc and lv not in ("ev", ""):
            r["profile_sans"] = f"{lv.upper()} Wildcard Duplicate Certificate"
        elif lv == "" or w == 0:
            r["profile_sans"] = ""
        else:
            key = f"{lv}.wc" if wc and lv != "ev" else f"{lv}." + ("sd" if w == 1 else f"md{min(w, 4)}" if lv == "ov" else "md")
            r["profile_sans"] = PROFILE_MAP.get(key, ("Key not found",))[0]
        g = r["group"] = price_group(r.get("customer_name"), r.get("reseller_name"), special, own_account)

        # U: price of the licensed product, plus additional SANs beyond what the product includes;
        # on a multi-domain prefix a Type Name "Multi-Domain N" sets the included count to N
        prod = PRODUCT_MAP.get(m.lower())
        lvl_u = _level(m, ".ssl.{}.sectigo.")
        ml = m.lower()
        incl = None if not lvl_u else 1 if ml.endswith((".single", ".wildcard")) else 2 if ml.endswith(".multy.2") \
            else 4 if ml.endswith(".multy.4") else 3 if ml.endswith(".multy") else None
        n = re.search(r"multi-?domain[ -]?(\d+)", _s(r.get("type_name")), re.I)
        if n and lvl_u and ml.endswith((".multy", ".multy.2", ".multy.4")):
            incl = int(n[1])
        extra = r["extra_sans"] = w - incl if incl is not None and not ml.endswith(".wildcard") and w > incl else 0
        add = PRODUCT_MAP.get(f"scm.customer.certificate.ssl.{lvl_u}.sectigo.multy.sans") if extra else None
        r["price_profile"], r["price_profile_excl"], r["price_profile_extra"] = _total(price, prod, add, extra, g, dup == 1)

        # Y: price of the SAN-based profile, plus SANs beyond 4 on a non-wildcard certificate
        dup_y = "WILDCARD" in o and "DUPLICATE" in o
        extra_y = r["extra_sans_y"] = w - 4 if w > 4 and not (wc and lv != "ev") and lv else 0
        prof = (r["profile_sans"], PROFILE_BY_NAME.get(r["profile_sans"].lower())) if r["profile_sans"] else None
        r["price_sans"], r["price_sans_excl"], r["price_sans_extra"] = \
            _total(price, prof, PROFILE_MAP.get(f"{lv}.add") if extra_y else None, extra_y, g, dup_y)
        for k in ("_m", "_h", "_wc"):
            del r[k]
    return rows


def _total(price, prod, add, extra, group, free):
    """(price with the additional SANs, price without them, their part). If either price is missing the certificate is
    unpriced in both modes (NO_PRICE, NO_PRICE, 0), so totals match whether the SANs are priced apart or not."""
    if free:
        return 0, 0, 0
    base = price(prod[0], prod[1], group) if prod else None
    add_p = 0 if not extra else (price(add[0], add[1], group) if add else None)
    if base is None or add_p is None:
        return NO_PRICE, NO_PRICE, 0
    return base + extra * add_p, base, extra * add_p


def _date_key(v):
    if isinstance(v, dt.datetime):
        return v
    if isinstance(v, dt.date):
        return dt.datetime(v.year, v.month, v.day)
    return dt.datetime.min  # blank sorts first, like a blank cell (0) in Excel


def read_xlsx(stream, max_rows=200_000):
    """Rows of the 'Raw data' sheet (or the first sheet), keyed by RAW_COLS names. Raises ValueError on bad input."""
    import openpyxl
    try:
        wb = openpyxl.load_workbook(stream, read_only=True, data_only=True)
    except Exception as e:  # not a valid xlsx
        raise ValueError(f"Could not read the file as Excel (.xlsx): {e}") from None
    ws = next((s for s in wb.worksheets if s.title.strip().lower() == "raw data"), wb.worksheets[0])
    it = ws.iter_rows(values_only=True)
    header = [_s(h).lower() for h in next(it, ())]
    idx = {f: header.index(h.lower()) for f, h in RAW_COLS.items() if h.lower() in header}
    missing = [RAW_COLS[f] for f in REQUIRED if f not in idx]
    if missing:
        raise ValueError(f"Sheet '{ws.title}' is missing column(s): {', '.join(missing)}")
    rows = []
    for vals in it:
        if not any(v is not None for v in vals):
            continue
        if len(rows) >= max_rows:
            raise ValueError(f"More than {max_rows} rows.")
        rows.append({f: vals[i] if i < len(vals) else None for f, i in idx.items()})
    wb.close()
    return rows


# Column order of the 'Formulated data' sheet, for the Excel download.
OUT_COLS = [("id", "id"), ("customer_id", "customer_id"), ("customer_name", "customer_name"),
            ("reseller_name", "reseller_name"), ("customer_uri", "customer_uri"), ("status", "status"),
            ("common_name", "common_name"), ("subject_alt_names", "subject_alt_names"), ("ser_num", "ser_num"),
            ("issued", "issued"), ("expires", "expires"), ("revoked", "revoked"),
            ("license_key_prefix", "license_key_prefix"), ("friendly_name", "friendly_name"),
            ("licenses", "Certificate licenses"), ("free_sans_count", "free_sans_count"), ("comments", "comments"),
            ("type_id", "type_id"), ("req_type", "req_type"), ("custom_fields", "custom_fields"),
            ("price_profile", "Pricegroup based on profile"), ("wildcard_dup", "Wildcard duplicates"),
            ("san_count", "SAN Count"), ("extra_sans", "Additional SANs"),
            ("profile_sans", "Profile based on SANS"),
            ("price_sans", "Price group based on SANS"), ("group", "Price group")]


def write_xlsx(rows, stream):
    import openpyxl
    from openpyxl.cell import WriteOnlyCell
    wb = openpyxl.Workbook(write_only=True)
    ws = wb.create_sheet("Formulated data")
    ws.append([h for _, h in OUT_COLS])
    for r in rows:
        cells = []
        for f, _ in OUT_COLS:
            c = WriteOnlyCell(ws, value=r.get(f))
            if isinstance(c.value, str) and c.value.startswith("="):
                c.data_type = "s"  # text from the upload must never become a live formula
            cells.append(c)
        ws.append(cells)
    wb.save(stream)


def month(v):
    return v.strftime("%Y-%m") if isinstance(v, (dt.date, dt.datetime)) else ""


def summarize(rows, basis, extra="include"):
    """Group like the template's pivot: customer -> SAN-based profile -> certificates, with totals, and the customer's
    additional SANs ("extra"). extra="exclude" prices certificates without them and totals them on their own row."""
    base = "price_profile" if basis == "profile" else "price_sans"
    sep = extra == "exclude"
    key, x_key, n_key = base + ("_excl" if sep else ""), base + "_extra", "extra_sans" if basis == "profile" else "extra_sans_y"
    out = defaultdict(lambda: defaultdict(list))
    for r in rows:
        out[_s(r.get("customer_name"))][r["profile_sans"] or r["licenses"] or "(no product)"].append(r)
    is_num = lambda v: isinstance(v, (int, float))
    total = lambda rs, k=key: sum(r[k] for r in rs if is_num(r.get(k)))
    missing = lambda rs, k=key: sum(1 for r in rs if not is_num(r.get(k)))
    res = []
    for c, profs in sorted(out.items(), key=lambda kv: kv[0].lower()):
        rs = [r for p in profs.values() for r in p]
        xr = [r for r in rs if r.get(n_key)]
        # the count includes unpriced certificates; their SANs are in no total (the certificate shows as unpriced)
        x = {"count": sum(r[n_key] for r in xr), "total": total(xr, x_key) if sep else 0}
        res.append({"customer": c, "total": total(rs) + x["total"], "count": len(rs), "missing": missing(rs),
                    "extra": x, "profiles": [{"name": p, "rows": prs, "total": total(prs), "missing": missing(prs)}
                                             for p, prs in sorted(profs.items())]})
    return res, key
