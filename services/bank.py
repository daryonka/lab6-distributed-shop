"""Банк (порт 8082): рахунки покупців. Рівень 1 (/debit) і рівень 2 (контракт учасника 2PC)."""
import os

from flask import Flask, jsonify, request

import common as c

os.environ.setdefault("DB_NAME", "bank")
app = Flask(__name__)

DDL = [
    """CREATE TABLE IF NOT EXISTS balances (
         buyer VARCHAR(32) PRIMARY KEY,
         balance INT NOT NULL
       ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    c.TX_DDL,
]


def seed(cur):
    for i in range(1, 21):
        cur.execute("INSERT IGNORE INTO balances(buyer,balance) VALUES(%s,1500)", (f"u{i}",))


# ----------------------------------------------------------- ресурс для 2PC
def bank_reserve(cur, p):
    # атомарно: перевірка достатності коштів + списання (утримання)
    cur.execute("UPDATE balances SET balance=balance-%s WHERE buyer=%s AND balance>=%s",
                (p["amount"], p["user"], p["amount"]))
    return cur.rowcount == 1, "insufficient_funds"


def bank_release(cur, p):
    cur.execute("UPDATE balances SET balance=balance+%s WHERE buyer=%s", (p["amount"], p["user"]))


c.register_2pc(app, bank_reserve, bank_release)


# ----------------------------------------------------------- рівень 1
@app.post("/debit")
def debit():
    d = request.get_json(force=True)
    conn = c.connect()
    try:
        cur = conn.cursor()
        cur.execute("UPDATE balances SET balance=balance-%s WHERE buyer=%s AND balance>=%s",
                    (int(d["amount"]), d["user"], int(d["amount"])))
        if cur.rowcount == 0:
            conn.rollback()
            return jsonify(error="insufficient_funds"), 402
        conn.commit()
        return jsonify(status="debited")
    finally:
        conn.close()


@app.get("/state")
def state():
    conn = c.connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT buyer,balance FROM balances")
        bal = {r["buyer"]: r["balance"] for r in cur.fetchall()}
        conn.commit()
    finally:
        conn.close()
    return jsonify(balances=bal, prepared=c.count_prepared())


@app.post("/reset")
def reset():
    conn = c.connect()
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM tx")
        cur.execute("DELETE FROM balances")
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
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "8082")), threaded=True)
