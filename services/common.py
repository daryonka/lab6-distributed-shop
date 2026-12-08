"""Спільний код: підключення до MySQL (RDS) та учасник 2PC (запис-резерв)."""
import functools
import json
import logging
import os
import time

import pymysql
from flask import jsonify
from pymysql.cursors import DictCursor

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("svc")


def _connect(db=None):
    return pymysql.connect(
        host=os.getenv("DB_HOST", "127.0.0.1"),
        port=int(os.getenv("DB_PORT", "3306")),
        user=os.getenv("DB_USER", "admin"),
        password=os.getenv("DB_PASSWORD", ""),
        database=db,
        charset="utf8mb4",
        cursorclass=DictCursor,
        autocommit=False,
        connect_timeout=10,
    )


def connect():
    """Нове з'єднання з власною базою сервісу (DB_NAME)."""
    return _connect(os.environ["DB_NAME"])


def init_db(ddl):
    """Створює базу і таблиці (CREATE ... IF NOT EXISTS). Чекає, поки RDS буде доступний."""
    name = os.environ["DB_NAME"]
    while True:
        try:
            conn = _connect()
            conn.cursor().execute(f"CREATE DATABASE IF NOT EXISTS `{name}` CHARACTER SET utf8mb4")
            conn.commit()
            conn.close()
            break
        except Exception as e:  # RDS ще піднімається
            log.warning("БД недоступна, чекаю: %s", e)
            time.sleep(5)
    conn = connect()
    cur = conn.cursor()
    for stmt in ddl:
        cur.execute(stmt)
    conn.commit()
    conn.close()


def retry_deadlock(fn):
    """Повторює транзакцію при deadlock / lock wait timeout."""
    @functools.wraps(fn)
    def wrapper(*a, **k):
        for i in range(5):
            try:
                return fn(*a, **k)
            except pymysql.err.OperationalError as e:
                if e.args and e.args[0] in (1205, 1213) and i < 4:
                    time.sleep(0.05 * (i + 1))
                    continue
                raise
    return wrapper


# ---------------------------------------------------------------- 2PC: учасник
TX_DDL = """CREATE TABLE IF NOT EXISTS tx (
  tx_id VARCHAR(64) PRIMARY KEY,
  payload TEXT NOT NULL,
  state VARCHAR(16) NOT NULL,
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""


@retry_deadlock
def do_prepare(tx_id, payload, reserve):
    """Фаза 1. Атомарно: рядок транзакції PREPARED + утримання ресурсу (в одній транзакції БД)."""
    conn = connect()
    try:
        cur = conn.cursor()
        try:
            cur.execute("INSERT INTO tx(tx_id,payload,state) VALUES(%s,%s,'PREPARED')",
                        (tx_id, json.dumps(payload)))
        except pymysql.err.IntegrityError:
            # повторний prepare (ідемпотентність): відповідаємо за збереженим станом
            conn.rollback()
            cur.execute("SELECT state FROM tx WHERE tx_id=%s", (tx_id,))
            st = cur.fetchone()["state"]
            conn.commit()
            if st in ("PREPARED", "COMMITTED"):
                return {"vote": "YES"}
            return {"vote": "NO", "reason": "aborted"}
        ok, reason = reserve(cur, payload)   # атомарний UPDATE ... WHERE ресурс >= потрібного
        if ok:
            conn.commit()
            return {"vote": "YES"}
        cur.execute("UPDATE tx SET state='ABORTED' WHERE tx_id=%s", (tx_id,))
        conn.commit()
        return {"vote": "NO", "reason": reason}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@retry_deadlock
def do_finish(tx_id, action, release):
    """Фаза 2. Ідемпотентні commit/abort. Повертає поточний стан або None (невідома транзакція)."""
    conn = connect()
    try:
        cur = conn.cursor()
        if action == "abort":
            # «надгробок»: запізнілий prepare для скасованої транзакції буде відхилено
            cur.execute("INSERT IGNORE INTO tx(tx_id,payload,state) VALUES(%s,'{}','ABORTED')", (tx_id,))
        cur.execute("SELECT state,payload FROM tx WHERE tx_id=%s FOR UPDATE", (tx_id,))
        row = cur.fetchone()
        if not row:
            conn.commit()
            return None
        if row["state"] == "PREPARED":
            if action == "commit":
                new = "COMMITTED"
            else:
                release(cur, json.loads(row["payload"]))   # повертаємо утриманий ресурс
                new = "ABORTED"
            cur.execute("UPDATE tx SET state=%s WHERE tx_id=%s", (new, tx_id))
            row["state"] = new
        conn.commit()
        return row["state"]
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_tx_state(tx_id):
    conn = connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT state FROM tx WHERE tx_id=%s", (tx_id,))
        row = cur.fetchone()
        conn.commit()
        return row["state"] if row else None
    finally:
        conn.close()


def count_prepared():
    conn = connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) AS n FROM tx WHERE state='PREPARED'")
        n = cur.fetchone()["n"]
        conn.commit()
        return n
    finally:
        conn.close()


def register_2pc(app, reserve, release):
    """Додає до Flask-застосунку контракт учасника: prepare / commit / abort / GET tx."""
    from flask import request

    @app.post("/tx/<tx_id>/prepare")
    def prepare(tx_id):
        payload = request.get_json(force=True)
        res = do_prepare(tx_id, payload, reserve)
        log.info("tx %s PREPARE %s -> %s", tx_id, payload, res)
        return jsonify(res)

    @app.post("/tx/<tx_id>/commit")
    def commit(tx_id):
        st = do_finish(tx_id, "commit", release)
        log.info("tx %s COMMIT -> %s", tx_id, st)
        if st is None:
            return jsonify(error="unknown_tx"), 404
        return jsonify(state=st)

    @app.post("/tx/<tx_id>/abort")
    def abort(tx_id):
        st = do_finish(tx_id, "abort", release)
        log.info("tx %s ABORT -> %s", tx_id, st)
        return jsonify(state=st)

    @app.get("/tx/<tx_id>")
    def tx_state(tx_id):
        st = get_tx_state(tx_id)
        if st is None:
            return jsonify(error="unknown_tx"), 404
        return jsonify(state=st)
