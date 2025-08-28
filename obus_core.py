# -*- coding: utf-8 -*-
"""
Shared OBUS helpers: env load, session management with TTL/auto-renew, HTTP utils.
"""
import os, json, socket, time, datetime as dt, requests
from dotenv import load_dotenv

SESSION_PATH = ".session.json"
SESSION_TTL_SECONDS = 30 * 60  # 30 minutes

def guess_ip():
    try:
        import socket
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"

def load_env():
    load_dotenv()
    cfg = {}
    cfg["BASE_URL"] = (os.getenv("OBUS_BASE_URL", "").strip() or "").rstrip("/")
    cfg["AUTH_WEB"] = os.getenv("OBUS_AUTH_BASIC_WEB", "").strip()
    cfg["AUTH_CLI"] = os.getenv("OBUS_AUTH_BASIC", "").strip()
    cfg["AUTH_WEB_ALT"] = os.getenv("OBUS_AUTH_BASIC_WEB_ALT", "").strip()
    cfg["PARTNER"] = os.getenv("OBUS_PARTNER_CODE", "").strip()
    cfg["TOKEN"] = os.getenv("OBUS_WEB_TOKEN", "").strip()
    cfg["LANG"] = (os.getenv("OBUS_LANGUAGE", "tr-TR").strip() or "tr-TR")
    cfg["FORCE_WEB"] = os.getenv("FORCE_WEB_AUTH", "false").lower() in ("1","true","yes")
    cfg["BRANCH_ID"] = os.getenv("BRANCH_ID", "").strip()
    cfg["USER_ID"] = os.getenv("USER_ID", "").strip()

    if not cfg["BASE_URL"] or not cfg["BASE_URL"].startswith("http"):
        raise SystemExit("HATA: OBUS_BASE_URL eksik/yanlış. Örn: https://api-coreprod-cluster6.obus.com.tr/api/")

    cfg["AUTH_RUNTIME"] = cfg["AUTH_WEB"] or cfg["AUTH_CLI"]
    if not cfg["AUTH_RUNTIME"]:
        raise SystemExit("HATA: OBUS_AUTH_BASIC_WEB veya OBUS_AUTH_BASIC tanımlı değil.")

    return cfg

def read_session():
    try:
        with open(SESSION_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None

def write_session(sid, did, used_auth, used_partner):
    with open(SESSION_PATH, "w", encoding="utf-8") as f:
        json.dump({
            "session-id": sid,
            "device-id": did,
            "auth": used_auth,
            "partner": used_partner,
            "created_at": time.time()
        }, f, ensure_ascii=False, indent=2)

def session_fresh():
    j = read_session()
    if not j: return False
    t = j.get("created_at") or 0
    return (time.time() - t) < SESSION_TTL_SECONDS

def build_headers(auth, partner_code=None, lang=None):
    h = {
        "Content-Type": "application/json",
        "Authorization": auth,
        "Accept": "application/json",
    }
    if partner_code:
        h["PartnerCode"] = partner_code
    if lang:
        h["Accept-Language"] = lang
    return h

def call(url, headers, payload):
    print("==> İstek:", url)
    safe_headers = {k: ("***" if k.lower()=="authorization" else v) for k,v in headers.items()}
    print("==> Headers:", safe_headers)
    import json as _json
    print("==> Body:", _json.dumps(payload, ensure_ascii=False))
    r = requests.post(url, headers=headers, json=payload, timeout=60)
    print("==> Status:", r.status_code)
    try:
        j = r.json()
        print(_json.dumps(j, ensure_ascii=False, indent=2))
    except Exception:
        print(r.text)
        j = {"_raw": r.text}
    return r.status_code, j

def ztime(date_obj: dt.date, start=True):
    if start:
        t = dt.datetime(date_obj.year, date_obj.month, date_obj.day, 0, 0, 1, tzinfo=dt.timezone.utc)
    else:
        t = dt.datetime(date_obj.year, date_obj.month, date_obj.day, 23, 59, 59, tzinfo=dt.timezone.utc)
    return t.strftime("%Y-%m-%dT%H:%M:%S.00Z")

def ensure_session(cfg, prefer_auth=None):
    # 1) use fresh if available
    if session_fresh():
        return read_session()

    # 2) new session
    auth = prefer_auth or (cfg["AUTH_WEB"] if (cfg.get("FORCE_WEB") and cfg.get("AUTH_WEB")) else cfg["AUTH_RUNTIME"])
    headers = build_headers(auth, partner_code=cfg["PARTNER"], lang=cfg["LANG"])
    payload = {"type":1, "connection":{"ip-address": guess_ip(), "port":"5117"}, "browser":{"name":"Chrome"}}
    status, j = call(cfg["BASE_URL"] + "/client/getsession", headers, payload)
    data = (j or {}).get("data") or {}
    sid, did = data.get("session-id"), data.get("device-id")
    if not (sid and did):
        raise SystemExit("GetSession alınamadı")
    write_session(sid, did, used_auth=auth, used_partner=cfg["PARTNER"])
    return read_session()

def post_with_session(cfg, path, data_obj, token=None, retry_alt_auth=False):
    # 1) ensure session
    sess = ensure_session(cfg)
    sid, did, session_auth, session_partner = sess["session-id"], sess["device-id"], sess["auth"], sess.get("partner","")
    headers = build_headers(session_auth, partner_code=(cfg["PARTNER"] or session_partner), lang=cfg["LANG"])
    payload = {
        "data": data_obj,
        "device-session": {"session-id": sid, "device-id": did},
        "token": (token or None),
        "date": "2016-03-11T11:33:00",
        "language": cfg["LANG"]
    }
    status, j = call(cfg["BASE_URL"] + path, headers, payload)

    # 2) DeviceSessionError => one retry (same auth, new session)
    if isinstance(j, dict) and j.get("status-code") == 9:
        sess = ensure_session(cfg, prefer_auth=session_auth)
        sid, did = sess["session-id"], sess["device-id"]
        payload["device-session"] = {"session-id": sid, "device-id": did}
        status, j = call(cfg["BASE_URL"] + path, headers, payload)

        # 3) Still 9 and alt auth available => one more retry
        if isinstance(j, dict) and j.get("status-code") == 9 and retry_alt_auth and cfg.get("AUTH_WEB_ALT"):
            sess = ensure_session(cfg, prefer_auth=cfg["AUTH_WEB_ALT"])
            sid, did = sess["session-id"], sess["device-id"]
            headers = build_headers(cfg["AUTH_WEB_ALT"], partner_code=(cfg["PARTNER"] or session_partner), lang=cfg["LANG"])
            payload["device-session"] = {"session-id": sid, "device-id": did}
            status, j = call(cfg["BASE_URL"] + path, headers, payload)

    return status, j
