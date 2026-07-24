"""
Outlook (Microsoft Graph) veri kaynagi.

Outlook'taki "IBM QRadar" klasorundeki SOC olay bildirim e-postalarini okur ve
her birini yapilandirilmis bir "olay" kaydina ayristirir. QRadar REST API'ye
gerek yoktur; veriyi dogrudan mail kutusundan alir.

Kimlik dogrulama: Azure AD uygulama kaydi (client credentials).
Gerekli izin: Mail.Read (Application) — hedef posta kutusu icin.

Ortam degiskenleri (.env):
    MS_TENANT_ID, MS_CLIENT_ID, MS_CLIENT_SECRET
    MS_MAILBOX          (or: secops@olka.com.tr — formlarin dustugu kutu)
    OUTLOOK_FOLDER      (varsayilan: "IBM QRadar")
"""

from __future__ import annotations

import os
import re
import json
import html
import logging
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

log = logging.getLogger("qradar.outlook")
GRAPH = "https://graph.microsoft.com/v1.0"


# ------------------------------------------------------------- kimlik / graph
def get_token() -> str:
    tenant = os.environ["MS_TENANT_ID"]
    data = urllib.parse.urlencode({
        "client_id": os.environ["MS_CLIENT_ID"],
        "client_secret": os.environ["MS_CLIENT_SECRET"],
        "scope": "https://graph.microsoft.com/.default",
        "grant_type": "client_credentials",
    }).encode()
    url = f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"
    with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=30) as r:
        return json.loads(r.read().decode())["access_token"]


def _graph(url: str, token: str, text_body: bool = False) -> dict:
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    if text_body:
        headers["Prefer"] = 'outlook.body-content-type="text"'
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as r:
        return json.loads(r.read().decode())


def find_folder_id(token: str, mailbox: str, folder_name: str) -> str:
    """Klasoru ada gore bulur (ust duzey klasorlerde arar)."""
    url = f"{GRAPH}/users/{mailbox}/mailFolders?$top=100&$select=id,displayName"
    while url:
        data = _graph(url, token)
        for f in data.get("value", []):
            if f.get("displayName", "").strip().lower() == folder_name.strip().lower():
                return f["id"]
        url = data.get("@odata.nextLink")
    raise RuntimeError(f"Klasor bulunamadi: {folder_name}")


def fetch_day_messages(token: str, mailbox: str, folder_id: str, day: datetime) -> list[dict]:
    """Verilen gunun mesajlarini (text govde ile) dondurur."""
    start = day.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    flt = (f"receivedDateTime ge {start:%Y-%m-%dT%H:%M:%SZ} and "
           f"receivedDateTime lt {end:%Y-%m-%dT%H:%M:%SZ}")
    url = (f"{GRAPH}/users/{mailbox}/mailFolders/{folder_id}/messages?"
           + urllib.parse.urlencode({
               "$filter": flt, "$top": "100", "$orderby": "receivedDateTime desc",
               "$select": "subject,receivedDateTime,bodyPreview,body"}))
    out: list[dict] = []
    while url:
        data = _graph(url, token, text_body=True)
        out.extend(data.get("value", []))
        url = data.get("@odata.nextLink")
    return out


# ------------------------------------------------------------- ayristirma
def _strip_html(s: str) -> str:
    s = re.sub(r"(?is)<(script|style).*?</\1>", " ", s)
    s = re.sub(r"(?is)<br\s*/?>", "\n", s)
    s = re.sub(r"(?is)</(p|tr|td|div|h\d|table)>", "\n", s)
    s = re.sub(r"(?is)<[^>]+>", " ", s)
    return html.unescape(s)


# Turkce + Ingilizce etiketler -> normal alan adlari
LABELS = {
    "olay kayit no": "incident_id", "incident id": "incident_id",
    "siem alarm no": "offense_id", "siem alert id": "offense_id",
    "olay adi": "name", "incident name": "name",
    "olay tipi": "otype", "incident type": "otype",
    "kritiklik derecesi": "criticality", "severity": "criticality",
    "olay tespit kaynagi": "detector",
    "olay tarih ve saati": "occurred", "incident date": "occurred",
    "analist": "analyst", "analyst": "analyst",
    "kaynak kullanici adi": "username", "source user": "username",
    "kaynak ip": "src_ip", "source ip": "src_ip",
    "hedef ip": "dst_ip", "destination ip": "dst_ip",
    "olay aciklamasi": "soc_desc", "incident description": "soc_desc",
}


# Deger olmayip yalnizca sinir gorevi goren ek etiketler (bos alanlari korumak icin)
BOUNDARY = set(LABELS) | {
    "kurum/kurulus adi", "siem adresi", "olay bildirim formu",
    "incident closed: resolved", "siem address",
}


def _norm(s: str) -> str:
    trmap = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosucgiosu")
    return s.strip().rstrip(":").translate(trmap).lower()


def parse_message(subject: str, body_text: str, received_iso: str) -> dict:
    """Bir SOC formu e-postasini olay kaydina cevirir."""
    text = _strip_html(body_text) if "<" in body_text and ">" in body_text else body_text
    lines = [ln.strip() for ln in re.split(r"[\r\n]+", text) if ln.strip()]

    # etiket satirlarinin konumlari (deger, iki etiket ARASINDAKI metindir)
    label_idx = [i for i, ln in enumerate(lines) if _norm(ln) in BOUNDARY]
    fields: dict[str, str] = {}
    for pos, i in enumerate(label_idx):
        key = LABELS.get(_norm(lines[i]))
        if not key or key in fields:
            continue
        nxt = label_idx[pos + 1] if pos + 1 < len(label_idx) else len(lines)
        value = " ".join(lines[i + 1:nxt]).strip()
        if value:
            fields[key] = value

    # durum: acildi / kapandi
    blob = (subject + " " + text).lower()
    if any(k in blob for k in ("kapatildi", "closed", "resolved")):
        status = "CLOSED"
    else:
        status = "OPEN"

    # tarih
    start_ms = None
    occ = fields.get("occurred", "").strip()
    for fmt in ("%d %b %y %H:%M", "%d %b %Y %H:%M", "%d.%m.%Y %H:%M"):
        try:
            start_ms = int(datetime.strptime(occ, fmt).timestamp() * 1000)
            break
        except (ValueError, TypeError):
            continue
    if start_ms is None:
        try:
            start_ms = int(datetime.fromisoformat(received_iso.replace("Z", "+00:00")).timestamp() * 1000)
        except Exception:
            start_ms = int(datetime.now().timestamp() * 1000)

    oid = fields.get("offense_id") or fields.get("incident_id") or "0"
    try:
        oid_val: object = int(re.sub(r"\D", "", oid) or 0)
    except ValueError:
        oid_val = oid

    src = fields.get("src_ip", "").strip()
    return {
        "id": oid_val,
        "incident_id": fields.get("incident_id", ""),
        "description": fields.get("name", subject).strip(),
        "offense_type_name": (fields.get("otype") or "Diger").strip(),
        "status": status,
        "start_time": start_ms,
        "source_ips": [src] if src and src.lower() != "yok" else [],
        "dst_ip": fields.get("dst_ip", "").strip(),
        "username": fields.get("username", "").strip(),
        "analyst": fields.get("analyst", "").strip(),
        "criticality": fields.get("criticality", "").strip(),
        "soc_description": fields.get("soc_desc", "").strip(),
    }


# ------------------------------------------------------------- toplama
def collect(day: datetime) -> list[dict]:
    """Verilen gun icin Outlook klasorundeki olaylari (analizsiz) dondurur.

    Ayni offense birden fazla mail uretebilir (acildi + kapandi); en guncel
    durum korunur (kapandi > acildi).
    """
    mailbox = os.environ.get("MS_MAILBOX") or os.environ["MS_MAILBOX"]
    folder = os.getenv("OUTLOOK_FOLDER", "IBM QRadar")
    token = get_token()
    fid = find_folder_id(token, mailbox, folder)
    msgs = fetch_day_messages(token, mailbox, fid, day)
    log.info("%d e-posta bulundu (%s)", len(msgs), day.strftime("%Y-%m-%d"))

    by_id: dict = {}
    for m in msgs:
        body = (m.get("body") or {}).get("content") or m.get("bodyPreview", "")
        rec = parse_message(m.get("subject", ""), body, m.get("receivedDateTime", ""))
        key = rec["incident_id"] or str(rec["id"])
        # ayni olayin birden fazla maili: CLOSED daima OPEN'i ezsin
        if key not in by_id or rec["status"] == "CLOSED":
            by_id[key] = rec
    return list(by_id.values())
