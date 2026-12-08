#!/usr/bin/env bash
# Резервна копія баз shop, warehouse, bank -> s3://<bucket>/backups/. Запускати на інстансі Магазину.
set -euo pipefail
set -a; source /etc/shop.base.env; set +a
F="/tmp/backup-$(date +%Y%m%d-%H%M%S).sql.gz"
mysqldump -h "$DB_HOST" -u "$DB_USER" -p"$DB_PASSWORD" --single-transaction --databases shop warehouse bank | gzip > "$F"
aws s3 cp "$F" "s3://$S3_BUCKET/backups/$(basename "$F")"
