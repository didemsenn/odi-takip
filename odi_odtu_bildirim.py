#!/usr/bin/env python3
"""
Odi -> ODTÜ askıda yemek bildirimi

getodi.com/student sayfasını senin hesabınla belli aralıklarla açar.
ODTÜ'deki bir menüde "Askıdan al" düğmesi aktif olunca telefonuna
ntfy ile bildirim gönderir.

  python odi_odtu_bildirim.py --test-notify   # telefona deneme bildirimi
  python odi_odtu_bildirim.py --dump          # ODTÜ menülerini ve durumlarını listele
  python odi_odtu_bildirim.py                 # sürekli çalış
"""
import argparse
import html
import json
import random
import re
import shlex
import sys
import time
from pathlib import Path

import requests

BASE = Path(__file__).resolve().parent
CONFIG_FILE = BASE / "config.json"
CURL_FILE = BASE / "curl.txt"
STATE_FILE = BASE / "state.json"

DEFAULTS = {
    "ntfy_topic": "",
    "ntfy_server": "https://ntfy.sh",
    "interval_seconds": 300,
    "keywords": ["odtü", "odtu", "metu"],
}


def load_config():
    cfg = dict(DEFAULTS)
    if CONFIG_FILE.exists():
        cfg.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig")))
    if not CURL_FILE.exists() or not CURL_FILE.read_text(encoding="utf-8-sig").strip():
        sys.exit("curl.txt bulunamadı ya da boş.")
    cfg["request"] = parse_curl(CURL_FILE.read_text(encoding="utf-8-sig"))
    return cfg


def parse_curl(text):
    text = text.replace("\\\r\n", " ").replace("\\\n", " ").strip()
    if text.startswith("curl ^") or ' ^"' in text:
        sys.exit("cURL'ü 'Copy as cURL (bash)' ile kopyala, (cmd) olanı değil.")
    tokens = shlex.split(text)
    url, headers = None, {}
    i = 1 if tokens and tokens[0] == "curl" else 0
    while i < len(tokens):
        t = tokens[i]
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        if t in ("-H", "--header"):
            k, _, v = nxt.partition(":")
            headers[k.strip()] = v.strip()
            i += 2
        elif t in ("-b", "--cookie"):
            headers["Cookie"] = nxt
            i += 2
        elif t in ("-A", "--user-agent"):
            headers["User-Agent"] = nxt
            i += 2
        elif t in ("-X", "--request", "-d", "--data", "--data-raw", "--data-binary"):
            i += 2
        elif t.startswith("-"):
            i += 1
        else:
            url = url or t
            i += 1
    if not url:
        sys.exit("curl.txt içinde adres bulunamadı.")
    headers.pop("Accept-Encoding", None)
    headers.pop("accept-encoding", None)
    return {"url": url, "headers": headers}


class AuthError(Exception):
    pass


def fetch_page(cfg):
    r = cfg["request"]
    resp = requests.get(r["url"], headers=r["headers"], timeout=30)
    resp.raise_for_status()
    if 'class="menu-list"' not in resp.text:
        raise AuthError("Odi sayfası menü listesi göstermedi (oturum düşmüş olabilir)")
    return resp.text


def clean(s):
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s).replace("\u2060", "").replace("\u00a0", " ")
    return re.sub(r"\s+", " ", s).strip()


def parse_menus(page):
    """Ana menü listesindeki her menü: id, ad, mekan, konum, askıda mı."""
    main = page.split('class="menu-list"', 1)[1]
    menus = {}
    for box in main.split('<div class="menu-box"')[1:]:
        m_id = re.search(r"menu-info/\?id=(\d+)", box)
        if not m_id:
            continue
        name = re.search(r'class="menu-restaurant"[^>]*>(.*?)</div>', box, re.S)
        place = re.search(r'class="menu-title">(.*?)</div>', box, re.S)
        details = re.search(r'class="menu-details">(.*?)</div>', box, re.S)
        # "Askıdan al" düğmesi: aktifken class="menu-btn-take", tükenince "menu-btn-take disabled"
        take = re.search(r'<div class="(menu-btn-take[^"]*)"[^>]*>\s*<p>\s*Askıdan al\s*</p>', box)
        menus[m_id.group(1)] = {
            "name": clean(name.group(1)) if name else "?",
            "place": clean(place.group(1)) if place else "?",
            "details": clean(details.group(1)) if details else "",
            "available": bool(take) and "disabled" not in take.group(1),
        }
    return menus


def is_odtu(menu, cfg):
    text = (menu["place"] + " " + menu["details"]).lower()
    return any(k in text for k in cfg["keywords"])


def notify(cfg, title, body, priority="high"):
    print(f"[BİLDİRİM] {title}: {body}")
    if not cfg["ntfy_topic"] or "BURAYA" in cfg["ntfy_topic"]:
        print("  (config.json'da ntfy_topic ayarlı değil, telefona gönderilmedi)")
        return
    requests.post(
        f"{cfg['ntfy_server'].rstrip('/')}/{cfg['ntfy_topic']}",
        data=body.encode("utf-8"),
        headers={"Title": title.encode("utf-8"), "Priority": priority,
                 "Tags": "fork_and_knife", "Click": "https://getodi.com/student/"},
        timeout=15,
    )


def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {"available": None, "auth_warned": False}


def check(cfg, state):
    try:
        page = fetch_page(cfg)
    except AuthError as e:
        if not state.get("auth_warned"):
            notify(cfg, "Odi oturumu düştü", "curl.txt'yi yenilemen gerekiyor.", "default")
            state["auth_warned"] = True
        print("Oturum hatası:", e)
        return
    state["auth_warned"] = False
    odtu = {k: v for k, v in parse_menus(page).items() if is_odtu(v, cfg)}
    now = sorted(k for k, v in odtu.items() if v["available"])
    prev = state.get("available")
    stamp = time.strftime("%H:%M")
    if prev is None:
        print(f"{stamp} Başladı: ODTÜ'de {len(odtu)} menü takip ediliyor, {len(now)} tanesi şu an askıda.")
    else:
        new = [k for k in now if k not in prev]
        if new:
            lines = [f"{odtu[k]['place']}: {odtu[k]['name']}" for k in new]
            notify(cfg, "ODTÜ'de askıda yemek var! 🍽️", "\n".join(lines))
        else:
            print(f"{stamp} Yeni askıda yemek yok ({len(now)} menü askıda).")
    state["available"] = now


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--dump", action="store_true")
    ap.add_argument("--test-notify", action="store_true")
    args = ap.parse_args()
    cfg = load_config()

    if args.test_notify:
        notify(cfg, "Odi ODTÜ bildirimi", "Deneme bildirimi: kurulum çalışıyor ✅")
        return
    if args.dump:
        menus = parse_menus(fetch_page(cfg))
        odtu = {k: v for k, v in menus.items() if is_odtu(v, cfg)}
        print(f"Sayfada {len(menus)} menü var, {len(odtu)} tanesi ODTÜ'de:")
        for v in odtu.values():
            print(f"  {'✅ ASKIDA' if v['available'] else '—  yok   '}  {v['place']}: {v['name']}")
        return

    print("Odi ODTÜ takibi çalışıyor. Bu pencereyi kapatma.\n")
    state = load_state()
    while True:
        try:
            check(cfg, state)
            STATE_FILE.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        except Exception as e:
            print("Hata:", e)
        if args.once:
            break
        time.sleep(max(300, cfg["interval_seconds"]) + random.randint(0, 30))


if __name__ == "__main__":
    main()
