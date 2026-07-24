#!/usr/bin/env python3
"""
QRadar Offense Daily Brief - TEK DOSYA / KURULUMSUZ surum.

Hicbir paket kurmadan calisir (yalnizca Python 3.9+ standart kutuphanesi).
Ayni klasorde templates/dashboard.html ve static/chart.min.js olmalidir.

Calistirma:
    python qradar_brief.py

  -> tarayici otomatik acilir, http://localhost:8050
  -> QRadar bilgisi girilmemisse ORNEK veriyle acilir (deneme modu)
  -> .env doldurulmussa her gun 09:00'da gercek offense'leri toplar

Elle bir kez toplamak:  python qradar_brief.py --once
Ornek veri uretmek:     python qradar_brief.py --demo
"""

from __future__ import annotations

import os
import ssl
import json
import time
import sqlite3
import random
import logging
import threading
import webbrowser
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("qradar")


# ------------------------------------------------------------------ config
def load_env() -> None:
    """Ayni klasordeki .env dosyasini (varsa) ortama yukler."""
    path = os.path.join(BASE_DIR, ".env")
    if not os.path.exists(path):
        return
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


load_env()
DB_PATH = os.getenv("DB_PATH", os.path.join(BASE_DIR, "reports.db"))
PORT = int(os.getenv("PORT", "8050"))
RUN_HOUR = int(os.getenv("RUN_HOUR", "9"))
RUN_MINUTE = int(os.getenv("RUN_MINUTE", "0"))
QRADAR_HOST = os.getenv("QRADAR_HOST", "")
QRADAR_TOKEN = os.getenv("QRADAR_TOKEN", "")
API_VERSION = os.getenv("QRADAR_API_VERSION", "20.0")
VERIFY_SSL = os.getenv("QRADAR_VERIFY_SSL", "true").lower() == "true"
ANTHROPIC_KEY = os.getenv("ANTHROPIC_API_KEY", "")
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5")
# Veri kaynagi: "outlook" (IBM QRadar mail klasoru) | "api" (QRadar REST) | "demo"
SOURCE = os.getenv("SOURCE", "demo").lower()
SEV_TO_MAG = {"critical": 9, "high": 7, "medium": 5, "low": 3}


# ------------------------------------------------------------------ db
def init_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS reports "
        "(report_date TEXT PRIMARY KEY, generated_at TEXT, payload TEXT)"
    )
    conn.commit()
    return conn


def save_report(report_date: str, payload: dict) -> None:
    conn = init_db()
    conn.execute(
        "INSERT OR REPLACE INTO reports VALUES (?,?,?)",
        (report_date, datetime.now().isoformat(timespec="seconds"),
         json.dumps(payload, ensure_ascii=False)),
    )
    conn.commit()
    conn.close()
    log.info("Rapor kaydedildi: %s (%d offense)", report_date, len(payload.get("offenses", [])))


def has_any_report() -> bool:
    conn = init_db()
    n = conn.execute("SELECT COUNT(*) FROM reports").fetchone()[0]
    conn.close()
    return n > 0


# ------------------------------------------------------------------ QRadar (urllib)
def _ssl_ctx() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if not VERIFY_SSL:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _qradar_get(path: str, params: dict | None = None) -> object:
    url = f"https://{QRADAR_HOST}/api{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={
        "SEC": QRADAR_TOKEN, "Version": API_VERSION, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=90, context=_ssl_ctx()) as r:
        return json.loads(r.read().decode())


def _qradar_post(path: str, params: dict) -> object:
    url = f"https://{QRADAR_HOST}/api{path}?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, method="POST", headers={
        "SEC": QRADAR_TOKEN, "Version": API_VERSION, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=90, context=_ssl_ctx()) as r:
        return json.loads(r.read().decode())


def run_aql(query: str, max_wait: int = 180) -> list:
    search = _qradar_post("/ariel/searches", {"query_expression": query})
    sid = search["search_id"]
    waited = 0
    while waited < max_wait:
        st = _qradar_get(f"/ariel/searches/{sid}")
        if st.get("status") == "COMPLETED":
            break
        if st.get("status") in ("ERROR", "CANCELED"):
            return []
        time.sleep(2)
        waited += 2
    res = _qradar_get(f"/ariel/searches/{sid}/results")
    return res.get("events") or res.get("flows") or []


def fetch_offenses(day: datetime) -> list:
    start = day.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    s, e = int(start.timestamp() * 1000), int(end.timestamp() * 1000)
    flt = (f"(start_time >= {s} and start_time < {e}) or "
           f"(last_updated_time >= {s} and last_updated_time < {e})")
    fields = ("id,description,offense_type,magnitude,severity,credibility,relevance,"
              "status,event_count,source_address_ids,start_time,last_updated_time,assigned_to")
    return _qradar_get("/siem/offenses", {"filter": flt, "fields": fields})


def source_ips(ids: list) -> list:
    ips = []
    for aid in (ids or [])[:20]:
        try:
            ips.append(_qradar_get(f"/siem/source_addresses/{aid}").get("source_ip", str(aid)))
        except Exception:
            pass
    return ips


def events_for(offense_id: int) -> list:
    q = ("SELECT QIDNAME(qid) AS event_name, sourceip, destinationip, "
         "CATEGORYNAME(category) AS category_name, magnitude "
         f"FROM events WHERE INOFFENSE({offense_id}) ORDER BY starttime DESC LIMIT 40 LAST 24 HOURS")
    try:
        return run_aql(q)
    except Exception as ex:
        log.warning("Event cekilemedi (offense %s): %s", offense_id, ex)
        return []


# ------------------------------------------------------------------ analiz
SYS_PROMPT = (
    "Sen kidemli bir SOC analistisin. Sana bir QRadar offense ve event ozeti verilecek. "
    "SADECE gecerli JSON dondur: {\"summary\":\"...\",\"root_cause\":\"...\","
    "\"severity_label\":\"critical|high|medium|low\","
    "\"false_positive_likelihood\":\"high|medium|low\","
    "\"remediation\":[\"...\"],\"investigation_queries\":[\"...\"]}")


def sev_label(m: float) -> str:
    return "critical" if m >= 8 else "high" if m >= 6 else "medium" if m >= 4 else "low"


_CRIT_MAP = {"critical": "critical", "kritik": "critical", "yuksek": "high", "high": "high",
             "orta": "medium", "medium": "medium", "dusuk": "low", "low": "low"}


def rule_based(off: dict) -> dict:
    m = off.get("magnitude", 0) or 0
    crit = (off.get("criticality") or "").strip().lower()
    label = _CRIT_MAP.get(crit) or (sev_label(m) if m else "medium")
    desc = off.get("description", "?")
    soc = off.get("soc_description") or ""
    summary = (soc[:200] if soc else f"'{desc}' olayi tetiklendi.")
    return {
        "summary": summary,
        "root_cause": "Otomatik LLM analizi kapali (API anahtari yok). Olayi manuel dogrula.",
        "severity_label": label,
        "false_positive_likelihood": "medium",
        "remediation": [
            f"Kaynak IP ({', '.join(off.get('source_ips', [])) or '—'}) ve kullanici "
            f"({off.get('username') or '—'}) aktivitesini dogrula.",
            "Olay adina karsilik gelen QRadar offense'ini (SIEM Alarm No) konsolda ac.",
            "Mesru degilse hesabi/oturumu kisitla ve varlik sahibiyle teyit et.",
        ],
        "investigation_queries": ["Ayni kaynak IP/kullanicinin son 7 gundeki diger olaylari"],
    }


def analyze(off: dict, events: list) -> dict:
    if not ANTHROPIC_KEY:
        return rule_based(off)
    try:
        ctx = {"olay": {k: off.get(k) for k in
               ("id", "incident_id", "description", "offense_type_name", "status",
                "criticality", "username", "source_ips", "dst_ip", "soc_description",
                "magnitude", "event_count") if off.get(k) not in (None, "", [])},
               "sample_events": events[:12]}
        body = json.dumps({
            "model": ANTHROPIC_MODEL, "max_tokens": 1024, "system": SYS_PROMPT,
            "messages": [{"role": "user", "content": json.dumps(ctx, ensure_ascii=False)}],
        }).encode()
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages", data=body, method="POST",
            headers={"x-api-key": ANTHROPIC_KEY, "anthropic-version": "2023-06-01",
                     "content-type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            data = json.loads(r.read().decode())
        text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        text = text.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        return json.loads(text)
    except Exception as ex:
        log.warning("LLM analizi basarisiz (%s), kural tabanliya donuluyor", ex)
        return rule_based(off)


# ------------------------------------------------------------------ metrik
def build_metrics(offenses: list) -> dict:
    mags = [o.get("magnitude", 0) or 0 for o in offenses]
    mag_hist = {str(i): 0 for i in range(1, 11)}
    for m in mags:
        mag_hist[str(max(1, min(10, round(m))))] += 1
    by_type: dict = {}
    for o in offenses:
        t = (o.get("offense_type_name") or o.get("description") or "Diger")[:40]
        by_type[t] = by_type.get(t, 0) + 1
    hourly = {str(h): 0 for h in range(24)}
    for o in offenses:
        if o.get("start_time"):
            hourly[str(datetime.fromtimestamp(o["start_time"] / 1000).hour)] += 1
    ipc: dict = {}
    for o in offenses:
        for ip in o.get("source_ips", []):
            ipc[ip] = ipc.get(ip, 0) + 1
    top = dict(sorted(ipc.items(), key=lambda kv: kv[1], reverse=True)[:8])
    open_ = sum(1 for o in offenses if str(o.get("status", "OPEN")).upper() == "OPEN")
    n = len(offenses)
    return {"total": n, "high_severity": sum(1 for m in mags if m >= 6),
            "total_events": sum(o.get("event_count", 0) or 0 for o in offenses),
            "open": open_, "closed": n - open_,
            "avg_magnitude": round(sum(mags) / n, 1) if n else 0,
            "magnitude_hist": mag_hist, "by_type": by_type, "hourly": hourly,
            "top_source_ips": top}


# ------------------------------------------------------------------ toplama
def run_once(day: datetime | None = None) -> dict:
    day = day or (datetime.now() - timedelta(days=1))

    if SOURCE == "outlook":
        return run_outlook(day)
    if SOURCE == "api" and QRADAR_HOST and QRADAR_TOKEN:
        return run_api(day)
    log.warning("SOURCE=%s icin yeterli ayar yok; demo verisi uretiliyor.", SOURCE)
    return run_demo()


def run_outlook(day: datetime) -> dict:
    """Outlook 'IBM QRadar' klasorundeki SOC formlarindan olaylari toplar."""
    import outlook_source
    incidents = outlook_source.collect(day)
    for inc in incidents:
        inc["analysis"] = analyze(inc, [])
        # panelin onem grafikleri icin severity -> magnitude turet
        inc["magnitude"] = SEV_TO_MAG.get(inc["analysis"].get("severity_label", "medium"), 5)
    payload = {"report_date": day.strftime("%Y-%m-%d"), "source": "outlook",
               "metrics": build_metrics(incidents), "offenses": incidents}
    save_report(payload["report_date"], payload)
    return payload


def run_api(day: datetime) -> dict:
    enriched = []
    for off in fetch_offenses(day):
        off["source_ips"] = source_ips(off.get("source_address_ids"))
        ev = events_for(off["id"])
        off["analysis"] = analyze(off, ev)
        off["sample_events"] = ev[:10]
        enriched.append(off)
    payload = {"report_date": day.strftime("%Y-%m-%d"), "source": "api",
               "metrics": build_metrics(enriched), "offenses": enriched}
    save_report(payload["report_date"], payload)
    return payload


def run_demo() -> dict:
    rules = [("Multiple Failed Logins -> Success", "Authentication"),
             ("Data Exfiltration - Large Outbound", "Exfiltration"),
             ("Outbound Connection to Known C2", "Command & Control"),
             ("Brute Force Attempt", "Authentication"),
             ("Malware Beaconing Behaviour", "Malware"),
             ("Privilege Escalation on DC", "Privilege"),
             ("Impossible Travel - Anomalous Login", "Authentication"),
             ("Internal Port Scan Detected", "Recon")]
    day = datetime.now() - timedelta(days=1)
    offs = []
    for i in range(1, 14):
        desc, typ = random.choice(rules)
        m = random.choice([2, 3, 4, 5, 6, 7, 8, 9, 10])
        ev = random.randint(3, 4200)
        dt = day.replace(hour=random.randint(0, 23), minute=random.randint(0, 59))
        o = {"id": 4400 + i, "description": desc, "offense_type_name": typ, "magnitude": m,
             "severity": min(10, m), "status": random.choice(["OPEN", "OPEN", "OPEN", "CLOSED"]),
             "event_count": ev, "start_time": int(dt.timestamp() * 1000),
             "source_ips": [f"10.20.{random.randint(1,30)}.{random.randint(2,254)}"
                            for _ in range(random.randint(1, 3))]}
        o["analysis"] = analyze(o, [])
        offs.append(o)
    payload = {"report_date": day.strftime("%Y-%m-%d"),
               "metrics": build_metrics(offs), "offenses": offs}
    save_report(payload["report_date"], payload)
    return payload


# ------------------------------------------------------------------ zamanlayici
def scheduler_loop() -> None:
    while True:
        now = datetime.now()
        target = now.replace(hour=RUN_HOUR, minute=RUN_MINUTE, second=0, microsecond=0)
        if target <= now:
            target += timedelta(days=1)
        wait = (target - now).total_seconds()
        log.info("Sonraki otomatik toplama: %s", target.strftime("%Y-%m-%d %H:%M"))
        time.sleep(wait)
        try:
            run_once()
        except Exception as ex:
            log.error("Otomatik toplama hatasi: %s", ex)


# ------------------------------------------------------------------ web
def read_latest(report_date: str | None):
    conn = init_db()
    if report_date:
        row = conn.execute("SELECT payload, generated_at FROM reports WHERE report_date=?",
                           (report_date,)).fetchone()
    else:
        row = conn.execute("SELECT payload, generated_at FROM reports "
                           "ORDER BY report_date DESC LIMIT 1").fetchone()
    conn.close()
    if not row:
        return None
    d = json.loads(row[0])
    d["generated_at"] = row[1]
    return d


def list_dates() -> list:
    conn = init_db()
    rows = conn.execute("SELECT report_date FROM reports ORDER BY report_date DESC").fetchall()
    conn.close()
    return [r[0] for r in rows]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # sessiz
        pass

    def _send(self, code, body, ctype="application/json"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False)
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _file(self, rel, ctype):
        p = os.path.join(BASE_DIR, rel)
        if not os.path.exists(p):
            self._send(404, {"error": f"{rel} bulunamadi"})
            return
        with open(p, "rb") as f:
            self._send(200, f.read(), ctype)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path in ("/", "/index.html"):
            self._file("templates/dashboard.html", "text/html; charset=utf-8")
        elif path == "/static/chart.min.js":
            self._file("static/chart.min.js", "application/javascript")
        elif path == "/api/dates":
            self._send(200, list_dates())
        elif path.startswith("/api/summary"):
            parts = path.split("/api/summary")
            date = parts[1].strip("/") or None
            data = read_latest(date)
            self._send(200 if data else 404,
                       data or {"error": "Rapor yok. Once --once ya da --demo calistirin."})
        else:
            self._send(404, {"error": "not found"})


# ------------------------------------------------------------------ main
def serve() -> None:
    if not has_any_report():
        log.info("Ilk acilis: gosterilecek veri yok, ornek veri uretiliyor...")
        run_demo()
    real = (SOURCE == "outlook") or (SOURCE == "api" and QRADAR_HOST and QRADAR_TOKEN)
    if real:
        threading.Thread(target=scheduler_loop, daemon=True).start()
        log.info("Gercek veri modu (SOURCE=%s): her gun %02d:%02d otomatik toplama aktif.",
                 SOURCE, RUN_HOUR, RUN_MINUTE)
    else:
        log.info("DEMO modu: .env icinde SOURCE=outlook (ya da api) ayarlayinca gercek veriye gecer.")
    url = f"http://localhost:{PORT}"
    log.info("Web sitesi hazir -> %s", url)
    try:
        webbrowser.open(url)
    except Exception:
        pass
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    import sys
    if "--once" in sys.argv:
        run_once()
    elif "--demo" in sys.argv:
        run_demo()
        print("Ornek veri olusturuldu.")
    else:
        serve()
