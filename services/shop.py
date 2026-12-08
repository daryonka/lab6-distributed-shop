"""Магазин (порт 8080): публічний API + координатор 2PC.

MODE=simple  — рівень 1 (послідовні виклики Складу і Банку)
MODE=2pc     — рівень 2 (двофазне підтвердження, за замовчуванням)
DECISION_DELAY — затримка (с) між голосуванням і записом рішення (імітація збою)
"""
import json
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import requests
from flask import Flask, jsonify, request

import common as c

os.environ.setdefault("DB_NAME", "shop")
log = c.log
app = Flask(__name__)

WH = os.getenv("WAREHOUSE_URL", "http://127.0.0.1:8081").rstrip("/")
BANK = os.getenv("BANK_URL", "http://127.0.0.1:8082").rstrip("/")
TIMEOUT = float(os.getenv("HTTP_TIMEOUT", "5"))
MODE = os.getenv("MODE", "2pc")
BUCKET = os.getenv("S3_BUCKET")
CATALOG = {"p1": 1000}   # product -> ціна, грн

DDL = [
    """CREATE TABLE IF NOT EXISTS orders (
         order_id VARCHAR(64) PRIMARY KEY,
         buyer VARCHAR(32) NOT NULL,
         product VARCHAR(32) NOT NULL,
         qty INT NOT NULL,
         status VARCHAR(16) NOT NULL,
         created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
       ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    # журнал координатора: STARTED -> COMMIT | ABORT; ack_* — підтвердження учасників
    """CREATE TABLE IF NOT EXISTS tx_log (
         tx_id VARCHAR(64) PRIMARY KEY,
         order_id VARCHAR(64) NOT NULL,
         state VARCHAR(16) NOT NULL,
         ack_wh TINYINT NOT NULL DEFAULT 0,
         ack_bank TINYINT NOT NULL DEFAULT 0,
         receipt_ok TINYINT NOT NULL DEFAULT 0,
         updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
       ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
]

PENDING_SQL = ("SELECT tx_id FROM tx_log WHERE state IN ('COMMIT','ABORT') "
               "AND NOT (ack_wh=1 AND ack_bank=1 AND receipt_ok=1)")


# ------------------------------------------------------------------ допоміжне
def run(sql, args=(), one=False, many=False):
    conn = c.connect()
    try:
        cur = conn.cursor()
        cur.execute(sql, args)
        res = cur.fetchone() if one else cur.fetchall() if many else cur.rowcount
        conn.commit()
        return res
    finally:
        conn.close()


def post(url, body=None):
    return requests.post(url, json=body or {}, timeout=TIMEOUT)


def put_receipt(order_id):
    """Чек підтвердженого замовлення -> s3://<bucket>/receipts/<order_id>.json (ідемпотентно)."""
    if not BUCKET:
        return
    import boto3
    o = run("SELECT * FROM orders WHERE order_id=%s", (order_id,), one=True)
    body = {"order_id": order_id, "user": o["buyer"], "product": o["product"], "qty": o["qty"],
            "amount": o["qty"] * CATALOG[o["product"]], "status": "CONFIRMED",
            "created_at": str(o["created_at"])}
    boto3.client("s3").put_object(Bucket=BUCKET, Key=f"receipts/{order_id}.json",
                                  Body=json.dumps(body, ensure_ascii=False).encode(),
                                  ContentType="application/json")


# ------------------------------------------------------------------ рівень 1
def order_simple(order_id, user, product, qty):
    run("INSERT INTO orders(order_id,buyer,product,qty,status) VALUES(%s,%s,%s,%s,'PENDING')",
        (order_id, user, product, qty))

    def fail(code, err, release=False):
        if release:
            try:
                post(f"{WH}/release", {"product": product, "qty": qty})
            except requests.RequestException:
                log.error("order %s: не вдалося повернути товар на склад", order_id)
        run("UPDATE orders SET status='FAILED' WHERE order_id=%s", (order_id,))
        return {"error": err}, code

    try:
        r = post(f"{WH}/reserve", {"product": product, "qty": qty})
    except requests.RequestException:
        return fail(503, "service_unavailable")
    if r.status_code == 409:
        return fail(409, "out_of_stock")
    if r.status_code != 200:
        return fail(503, "service_unavailable")

    try:
        r = post(f"{BANK}/debit", {"user": user, "amount": qty * CATALOG[product]})
    except requests.RequestException:
        return fail(503, "service_unavailable", release=True)
    if r.status_code == 402:
        return fail(402, "insufficient_funds", release=True)
    if r.status_code != 200:
        return fail(503, "service_unavailable", release=True)

    run("UPDATE orders SET status='CONFIRMED' WHERE order_id=%s", (order_id,))
    try:
        put_receipt(order_id)
    except Exception:
        log.exception("order %s: не вдалося записати чек у S3", order_id)
    return {"order_id": order_id, "status": "CONFIRMED"}, 201


# ------------------------------------------------------------------ рівень 2: координатор 2PC
def _vote(url, body):
    try:
        r = post(url, body)
        return r.json() if r.status_code == 200 else None
    except (requests.RequestException, ValueError):
        return None


def prepare_all(tx_id, user, product, qty):
    """Фаза 1: prepare обом учасникам паралельно. None = помилка/тайм-аут."""
    with ThreadPoolExecutor(2) as ex:
        f1 = ex.submit(_vote, f"{WH}/tx/{tx_id}/prepare", {"product": product, "qty": qty})
        f2 = ex.submit(_vote, f"{BANK}/tx/{tx_id}/prepare",
                       {"user": user, "amount": qty * CATALOG[product]})
        return f1.result(), f2.result()


def write_decision(tx_id, order_id, decision):
    """Рішення спершу фіксується в журналі (разом зі статусом замовлення) — одна транзакція БД."""
    conn = c.connect()
    try:
        cur = conn.cursor()
        cur.execute("UPDATE tx_log SET state=%s, receipt_ok=%s WHERE tx_id=%s AND state='STARTED'",
                    (decision, 0 if decision == "COMMIT" else 1, tx_id))
        cur.execute("UPDATE orders SET status=%s WHERE order_id=%s",
                    ("CONFIRMED" if decision == "COMMIT" else "FAILED", order_id))
        conn.commit()
    finally:
        conn.close()


def deliver(tx_id):
    """Фаза 2: надсилає рішення тим учасникам, які ще не підтвердили. Ідемпотентно."""
    row = run("SELECT * FROM tx_log WHERE tx_id=%s", (tx_id,), one=True)
    if not row or row["state"] not in ("COMMIT", "ABORT"):
        return
    action = row["state"].lower()
    for col, name, url in (("ack_wh", "warehouse", WH), ("ack_bank", "bank", BANK)):
        if row[col]:
            continue
        try:
            r = post(f"{url}/tx/{tx_id}/{action}")
            if r.status_code == 200:
                run(f"UPDATE tx_log SET {col}=1 WHERE tx_id=%s", (tx_id,))
                log.info("tx %s: %s підтвердив %s (%s)", tx_id, name, action, r.json().get("state"))
            else:
                log.warning("tx %s: %s відповів %s на %s", tx_id, name, r.status_code, action)
        except requests.RequestException as e:
            log.warning("tx %s: %s недоступний (%s) — повторю", tx_id, name, type(e).__name__)
    if row["state"] == "COMMIT" and not row["receipt_ok"]:
        try:
            put_receipt(row["order_id"])
            run("UPDATE tx_log SET receipt_ok=1 WHERE tx_id=%s", (tx_id,))
        except Exception:
            log.exception("tx %s: чек у S3 не записано — повторю", tx_id)


def order_2pc(order_id, user, product, qty):
    tx_id = order_id
    run("INSERT INTO orders(order_id,buyer,product,qty,status) VALUES(%s,%s,%s,%s,'PENDING')",
        (order_id, user, product, qty))
    run("INSERT INTO tx_log(tx_id,order_id,state) VALUES(%s,%s,'STARTED')", (tx_id, order_id))
    log.info("tx %s: STARTED (user=%s product=%s qty=%s)", tx_id, user, product, qty)

    wh_vote, bank_vote = prepare_all(tx_id, user, product, qty)          # фаза 1
    log.info("tx %s: голоси warehouse=%s bank=%s", tx_id, wh_vote, bank_vote)

    time.sleep(int(os.getenv("DECISION_DELAY", "0")))                    # вікно для імітації збою

    all_yes = all(v is not None and v.get("vote") == "YES" for v in (wh_vote, bank_vote))
    decision = "COMMIT" if all_yes else "ABORT"
    write_decision(tx_id, order_id, decision)                            # рішення записано в tx_log
    log.info("tx %s: РІШЕННЯ %s записано в tx_log", tx_id, decision)

    try:
        deliver(tx_id)                                                   # фаза 2
    except Exception:
        log.exception("tx %s: збій при доставці рішення (повторить фоновий потік)", tx_id)

    if decision == "COMMIT":
        return {"order_id": order_id, "status": "CONFIRMED"}, 201
    if wh_vote is None or bank_vote is None:
        return {"error": "service_unavailable"}, 503
    if wh_vote.get("vote") == "NO":
        return {"error": "out_of_stock"}, 409
    return {"error": "insufficient_funds"}, 402


def recover():
    """Відновлення після перезапуску: STARTED -> ABORT; COMMIT/ABORT без підтверджень -> надіслати знову."""
    try:
        for r in run("SELECT tx_id,order_id FROM tx_log WHERE state='STARTED'", many=True):
            log.warning("ВІДНОВЛЕННЯ: tx %s у стані STARTED без рішення -> ABORT", r["tx_id"])
            write_decision(r["tx_id"], r["order_id"], "ABORT")
        for r in run(PENDING_SQL, many=True):
            log.warning("ВІДНОВЛЕННЯ: повторна доставка рішення tx %s", r["tx_id"])
            deliver(r["tx_id"])
    except Exception:
        log.exception("помилка відновлення")


def delivery_loop():
    """Кожні 5 с повторює доставку рішень, які учасники ще не підтвердили."""
    while True:
        time.sleep(5)
        try:
            for r in run(PENDING_SQL + " AND updated_at < NOW() - INTERVAL 5 SECOND", many=True):
                deliver(r["tx_id"])
        except Exception:
            log.exception("помилка фонової доставки")


# ------------------------------------------------------------------ API
@app.post("/orders")
def create_order():
    d = request.get_json(silent=True) or {}
    user, product, qty = d.get("user"), d.get("product"), d.get("qty", 1)
    if (not isinstance(user, str) or product not in CATALOG
            or not isinstance(qty, int) or isinstance(qty, bool) or qty < 1):
        return jsonify(error="bad_request"), 400
    order_id = str(uuid.uuid4())
    try:
        fn = order_2pc if MODE == "2pc" else order_simple
        body, code = fn(order_id, user, product, qty)
    except Exception:
        log.exception("order %s: внутрішня помилка", order_id)
        return jsonify(error="service_unavailable"), 503
    return jsonify(body), code


@app.get("/orders/<order_id>")
def get_order(order_id):
    o = run("SELECT * FROM orders WHERE order_id=%s", (order_id,), one=True)
    if not o:
        return jsonify(error="not_found"), 404
    return jsonify(order_id=o["order_id"], user=o["buyer"], product=o["product"],
                   qty=o["qty"], status=o["status"])


@app.get("/state")
def state():
    try:
        w = requests.get(f"{WH}/state", timeout=TIMEOUT).json()
        b = requests.get(f"{BANK}/state", timeout=TIMEOUT).json()
    except (requests.RequestException, ValueError):
        return jsonify(error="service_unavailable"), 503
    orders = {"CONFIRMED": 0, "FAILED": 0, "PENDING": 0}
    for r in run("SELECT status,COUNT(*) AS n FROM orders GROUP BY status", many=True):
        orders[r["status"]] = r["n"]
    return jsonify(stock=w["stock"], balances=b["balances"], orders=orders,
                   prepared_tx={"warehouse": w["prepared"], "bank": b["prepared"]})


@app.post("/admin/reset")
def reset():
    try:
        requests.post(f"{WH}/reset", timeout=TIMEOUT).raise_for_status()
        requests.post(f"{BANK}/reset", timeout=TIMEOUT).raise_for_status()
    except requests.RequestException:
        return jsonify(error="service_unavailable"), 503
    run("DELETE FROM tx_log")
    run("DELETE FROM orders")
    return jsonify(status="ok")


@app.get("/health")
def health():
    return jsonify(status="ok", mode=MODE)


if __name__ == "__main__":
    c.init_db(DDL)
    threading.Thread(target=recover, daemon=True).start()
    threading.Thread(target=delivery_loop, daemon=True).start()
    log.info("Магазин запущено, MODE=%s", MODE)
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "8080")), threaded=True)
