#!/usr/bin/env python3
"""Скрипт навантаження і перевірок (розділ 8).
Використання:  SHOP_URL=http://<IP>:8080 python3 tools/lab.py <команда>
  reset        POST /admin/reset
  buy U        одна покупка від імені U (напр. u1)
  sale         сценарій 1.2 / 2.6: reset + 20 покупців одночасно + перевірки
  double       сценарій 1.3: u1 надсилає два замовлення одночасно + перевірки
  block        сценарій 2.5 (потрібен DECISION_DELAY=60 на Магазині)
  check        перевірки з розділу 8 для поточного стану
"""
import json
import os
import sys
import threading
import time

import requests

BASE = os.getenv("SHOP_URL", "http://localhost:8080").rstrip("/")
PRICE, TOTAL, START = 1000, 10, 1500


def api(method, path, **kw):
    return requests.request(method, BASE + path, timeout=kw.pop("timeout", 180), **kw)


def buy(user, out, i, barrier=None):
    if barrier:
        barrier.wait()
    t = time.time()
    try:
        r = api("POST", "/orders", json={"user": user, "product": "p1", "qty": 1})
        out[i] = (user, r.status_code, r.json(), time.time() - t)
    except Exception as e:
        out[i] = (user, 0, {"error": str(e)}, time.time() - t)


def parallel(users):
    out = [None] * len(users)
    barrier = threading.Barrier(len(users))
    ths = [threading.Thread(target=buy, args=(u, out, i, barrier)) for i, u in enumerate(users)]
    t0 = time.time()
    [t.start() for t in ths]
    [t.join() for t in ths]
    return out, time.time() - t0


def summarize(out, total_time):
    codes = {}
    for _, code, _, _ in out:
        codes[code] = codes.get(code, 0) + 1
    avg = sum(o[3] for o in out) / len(out)
    print(f"Відповіді: {dict(sorted(codes.items()))}")
    print(f"Середній час одного замовлення: {avg:.3f} с; загальний час: {total_time:.3f} с")


def evaluate(s):
    conf = s["orders"].get("CONFIRMED", 0)
    stock = sum(s["stock"].values())
    bal = s["balances"]
    debited = START * len(bal) - sum(bal.values())
    prep = s.get("prepared_tx", {})
    return [
        ("залишок на складі не від'ємний", stock >= 0, f"stock={stock}"),
        ("продано + залишок = 10", conf + stock == TOTAL, f"CONFIRMED={conf}, stock={stock}"),
        ("баланси не від'ємні", all(b >= 0 for b in bal.values()), f"min={min(bal.values())}"),
        ("списано = CONFIRMED × 1000", debited == conf * PRICE, f"списано={debited}, очікувано={conf * PRICE}"),
        ("немає PENDING-замовлень", s["orders"].get("PENDING", 0) == 0, f"PENDING={s['orders'].get('PENDING', 0)}"),
        ("немає транзакцій у PREPARED", all(v == 0 for v in prep.values()), f"{prep}"),
    ]


def check(wait=20):
    deadline = time.time() + wait
    while True:
        s = api("GET", "/state").json()
        res = evaluate(s)
        if all(ok for _, ok, _ in res) or time.time() > deadline:
            break
        time.sleep(2)   # чекаємо доставки рішень учасникам
    print("GET /state:", json.dumps(s, ensure_ascii=False))
    for name, ok, detail in res:
        print(f"  [{'OK' if ok else 'FAIL'}] {name}  ({detail})")
    return all(ok for _, ok, _ in res)


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "reset":
        print(api("POST", "/admin/reset").text)
    elif cmd == "buy":
        r = api("POST", "/orders", json={"user": sys.argv[2], "product": "p1", "qty": 1})
        print(r.status_code, r.text)
    elif cmd == "sale":
        api("POST", "/admin/reset")
        out, t = parallel([f"u{i}" for i in range(1, 21)])
        summarize(out, t)
        sys.exit(0 if check() else 1)
    elif cmd == "double":
        api("POST", "/admin/reset")
        out, t = parallel(["u1", "u1"])
        for o in out:
            print(o[0], o[1], o[2])
        sys.exit(0 if check() else 1)
    elif cmd == "block":
        api("POST", "/admin/reset")
        out, _ = parallel([f"u{i}" for i in range(1, 10)])
        print("9 покупок:", [o[1] for o in out])
        res = [None]
        th = threading.Thread(target=buy, args=("u10", res, 0))
        th.start()
        print("u10 надіслано (зависне на DECISION_DELAY). ЗАРАЗ у SSH-терміналі Магазину: tools/tx_state.sh")
        time.sleep(5)
        r = api("POST", "/orders", json={"user": "u11", "product": "p1", "qty": 1})
        print("u11 ->", r.status_code, r.text, "(очікується 409)")
        th.join()
        print("u10 ->", res[0][1], res[0][2], "(очікується 201)")
        sys.exit(0 if check() else 1)
    elif cmd == "check":
        sys.exit(0 if check() else 1)
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
