"""Склад (порт 8081): облік залишків. Рівень 1 (/reserve, /release) і рівень 2 (контракт учасника 2PC)."""
import os
import time

from flask import Flask, jsonify, request

import common as c

os.environ.setdefault("DB_NAME", "warehouse")
app = Flask(__name__)

DDL = [
    """CREATE TABLE IF NOT EXISTS stock (
         product VARCHAR(32) PRIMARY KEY,
         name VARCHAR(100) NOT NULL,
         qty INT NOT NULL,
         price INT NOT NULL
       ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    c.TX_DDL,
]


def seed(cur):
    cur.execute("INSERT IGNORE INTO stock(product,name,qty,price) VALUES('p1','Зарядна станція',10,1000)")


# ----------------------------------------------------------- ресурс для 2PC
def wh_reserve(cur, p):
    # перевірка і зміна — ОДНА атомарна операція на боці БД
    cur.execute("UPDATE stock SET qty=qty-%s WHERE product=%s AND qty>=%s",
                (p["qty"], p["product"], p["qty"]))
    return cur.rowcount == 1, "out_of_stock"


def wh_release(cur, p):
    cur.execute("UPDATE stock SET qty=qty+%s WHERE product=%s", (p["qty"], p["product"]))


c.register_2pc(app, wh_reserve, wh_release)


# ----------------------------------------------------------- рівень 1
@app.post("/reserve")
def reserve():
    d = request.get_json(force=True)
    product, qty = d["product"], int(d["qty"])
    conn = c.connect()
    try:
        cur = conn.cursor()
        if os.getenv("NAIVE") == "1":
            # НАЇВНА версія (лише для демонстрації): check-then-act з паузою 0,2 с
            cur.execute("SELECT qty FROM stock WHERE product=%s", (product,))
            row = cur.fetchone()
            if not row or row["qty"] < qty:
                conn.rollback()
                return jsonify(error="out_of_stock"), 409
            time.sleep(0.2)
            cur.execute("UPDATE stock SET qty=qty-%s WHERE product=%s", (qty, product))
        else:
            cur.execute("UPDATE stock SET qty=qty-%s WHERE product=%s AND qty>=%s", (qty, product, qty))
            if cur.rowcount == 0:
                conn.rollback()
                return jsonify(error="out_of_stock"), 409
        conn.commit()
        return jsonify(status="reserved")
    finally:
        conn.close()


@app.post("/release")
def release():
    d = request.get_json(force=True)
    conn = c.connect()
    try:
        conn.cursor().execute("UPDATE stock SET qty=qty+%s WHERE product=%s", (int(d["qty"]), d["product"]))
        conn.commit()
        return jsonify(status="released")
    finally:
        conn.close()


@app.get("/state")
def state():
    conn = c.connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT product,qty FROM stock")
        stock = {r["product"]: r["qty"] for r in cur.fetchall()}
        conn.commit()
    finally:
        conn.close()
    return jsonify(stock=stock, prepared=c.count_prepared())


@app.post("/reset")
def reset():
    conn = c.connect()
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM tx")
        cur.execute("DELETE FROM stock")
        seed(cur)
        conn.commit()
    finally:
        conn.close()
    return jsonify(status="ok")


@app.get("/health")
def health():
    return jsonify(status="ok")


if __name__ == "__main__":
    c.init_db(DDL)
    conn = c.connect()
    seed(conn.cursor())
    conn.commit()
    conn.close()
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "8081")), threaded=True)
