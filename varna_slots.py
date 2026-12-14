#!/usr/bin/env python3
"""
Монитор свободных слотов электронной очереди Паспортного сервиса в Варне
(Закордонний паспорт та/або ID-картка) с уведомлением в Telegram.

Только проверяет и уведомляет — ничего не бронирует.

Запуск разовой проверки:      python3 varna_slots.py
Тест отправки в Telegram:     python3 varna_slots.py --test
"""
import html
import json
import os
import random
import re
import sys
import time
from datetime import datetime
from pathlib import Path

# ---------------- НАСТРОЙКИ ----------------
TG_TOKEN = os.environ.get("TG_TOKEN", "ВСТАВЬТЕ_ТОКЕН_БОТА")
TG_CHAT_ID = os.environ.get("TG_CHAT_ID", "")

URL = "https://varna.pasport.org.ua/solutions/e-queue"
SERVICE_ID = "4"          # Закордонний паспорт та (або) ID-картка
ALERT_EVERY_MIN = 15      # пока слоты висят — напоминать не чаще, чем раз в N минут
ERRORS_BEFORE_ALERT = 10  # сколько ошибок подряд до сообщения «монитор не может достучаться»
# -------------------------------------------

STATE = Path(__file__).with_name(".varna_state.json")
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

try:  # curl_cffi повторяет TLS-отпечаток Chrome — надёжнее за Cloudflare
    from curl_cffi import requests as http
    SESSION_KW = {"impersonate": "chrome"}
except ImportError:
    import requests as http
    SESSION_KW = {}


def log(msg):
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def load_state():
    try:
        return json.loads(STATE.read_text())
    except Exception:
        return {"last_sig": "", "last_alert": 0, "errors": 0, "err_alerted": False}


def save_state(s):
    STATE.write_text(json.dumps(s, ensure_ascii=False))


def tg(text):
    r = http.post(
        f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
        data={"chat_id": TG_CHAT_ID, "text": text, "parse_mode": "HTML",
              "disable_web_page_preview": "true"},
        timeout=20,
    )
    if r.status_code != 200:
        log(f"Telegram error {r.status_code}: {r.text[:200]}")
    return r.status_code == 200


def fetch_config(s):
    r = s.get(URL, headers={"User-Agent": UA}, timeout=30, **SESSION_KW)
    r.raise_for_status()
    m = re.search(r"qlogickFormPonyo\((\{.*?\})\)", r.text)
    if not m:
        raise RuntimeError("не нашёл конфиг формы (сайт изменился или отдал проверку Cloudflare)")
    return json.loads(html.unescape(m.group(1)))


def post(s, cfg, data):
    data = {**data, "ServiceCenterId": cfg["center"], "ServiceId": SERVICE_ID, cfg["csrf"]: "1"}
    r = s.post(URL, data=data, timeout=30, headers={
        "User-Agent": UA, "X-Requested-With": "XMLHttpRequest",
        "Origin": "https://varna.pasport.org.ua", "Referer": URL,
    }, **SESSION_KW)
    r.raise_for_status()
    return r.json()


def check():
    """Возвращает список (дата, [время, ...]) с доступными слотами."""
    s = http.Session()
    cfg = fetch_config(s)
    days = [d for d in post(s, cfg, {"form": "days"}).get("days", []) if d.get("isAllowed")]
    result = []
    for d in days:
        times = []
        try:
            ts = post(s, cfg, {"form": "times", "Date": d["date"]}).get("timeSlots", [])
            times = [t["startTime"] for t in ts if t.get("isAllowed")]
        except Exception as e:
            log(f"не удалось получить время на {d.get('date')}: {e}")
        result.append((d.get("datePart") or d.get("date"), times, d.get("allowedJobCount")))
    return result


def main():
    if "--test" in sys.argv:
        ok = tg("✅ Монитор очереди в Варне подключён. Сообщу, когда появятся слоты на ID-карту/паспорт.")
        print("Отправлено" if ok else "Ошибка — проверьте токен и что вы нажали /start у бота")
        return

    st = load_state()
    try:
        slots = check()
    except Exception as e:
        st["errors"] = st.get("errors", 0) + 1
        log(f"ошибка #{st['errors']}: {e}")
        if "--report" in sys.argv:
            tg(f"⚠️ Ручной запуск: сайт не ответил.\n<code>{html.escape(str(e))[:300]}</code>")
        if st["errors"] >= ERRORS_BEFORE_ALERT and not st.get("err_alerted"):
            tg(f"⚠️ Монитор очереди Варна: {st['errors']} ошибок подряд.\n<code>{html.escape(str(e))[:300]}</code>")
            st["err_alerted"] = True
        save_state(st)
        return

    if st.get("err_alerted"):
        tg("✅ Монитор очереди Варна снова работает.")
    st["errors"], st["err_alerted"] = 0, False

    if "--report" in sys.argv:
        tg("ℹ️ Ручной запуск: сайт ответил, " + (f"слотов найдено: {len(slots)}" if slots else "свободных слотов сейчас нет") + ". Дальше проверяю каждые 5 минут, напишу, когда появятся.")
    if not slots:
        log("слотов нет")
        if st.get("last_sig"):
            tg("Слоты в Варне закончились.")
        st["last_sig"] = ""
        save_state(st)
        return

    sig = json.dumps(slots, ensure_ascii=False)
    now = time.time()
    if sig != st.get("last_sig") or now - st.get("last_alert", 0) > ALERT_EVERY_MIN * 60:
        lines = []
        for date, times, cnt in slots:
            t = ", ".join(times[:12]) + (" …" if len(times) > 12 else "") if times else "время не получено"
            lines.append(f"• <b>{html.escape(str(date))}</b>: {t}")
        tg("🟢 <b>Появились слоты в Паспортном сервисе Варна!</b>\n"
           "Закордонний паспорт / ID-картка\n\n" + "\n".join(lines) +
           f"\n\n👉 {URL}\nЗапись — через Дія / BankID / ID.GOV.UA")
        st["last_alert"] = now
    log(f"СЛОТЫ: {sig}")
    st["last_sig"] = sig
    save_state(st)


if __name__ == "__main__":
    if "--loop" in sys.argv:  # режим без launchd: крутится сам, раз в ~2 мин
        while True:
            main()
            time.sleep(random.randint(100, 150))
    else:
        main()
