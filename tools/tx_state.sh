#!/usr/bin/env bash
# Запускати на інстансі Магазину.
#   tools/tx_state.sh            -> вміст tx_log
#   tools/tx_state.sh <tx_id>    -> стан транзакції в обох учасників (GET /tx/{tx_id})
set -a; source /etc/shop.base.env; set +a
if [ -z "${1:-}" ]; then
  mysql -h "$DB_HOST" -u "$DB_USER" -p"$DB_PASSWORD" shop -e "SELECT tx_id,state,ack_wh,ack_bank,receipt_ok,updated_at FROM tx_log ORDER BY updated_at DESC LIMIT 20"
else
  echo -n "warehouse: "; curl -s "$WAREHOUSE_URL/tx/$1"; echo
  echo -n "bank:      "; curl -s "$BANK_URL/tx/$1"; echo
fi
