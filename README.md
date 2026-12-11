# ЛР6. Інтернет-магазин: Магазин + Склад + Банк (AWS, 2PC)

Три сервіси (Python/Flask) на трьох EC2, одна RDS MySQL (бази `shop`, `warehouse`, `bank`), один S3-бакет
(`receipts/`, `backups/`). Рівень 2: Магазин — координатор 2PC, Склад і Банк — учасники (запис-резерв у БД).

```
services/  shop.py (8080, координатор) · warehouse.py (8081) · bank.py (8082) · common.py
terraform/ інфраструктура (EC2, RDS, S3, security groups) + user_data для systemd
tools/     lab.py (навантаження і перевірки) · tx_state.sh · backup.sh
up.sh / down.sh
```

## Підняти систему в новій сесії Learner Lab
1. Оновіть облікові дані AWS (`~/.aws/credentials` або змінні середовища) з Learner Lab.
2. `cp terraform/terraform.tfvars.example terraform/terraform.tfvars` і заповніть (`db_password`, `repo_url`, `my_ip_cidr`). S3-бакет створювати вручну не потрібно: Terraform створює його сам через AWS CLI (`local-exec`, бо ресурс `aws_s3_bucket` у Learner Lab заблоковано політикою організації). Потрібен встановлений `aws` (`aws --version`). Назва `lab6-shop-<випадковий суфікс>` — у виводі `s3_bucket`.
   Файл `terraform.tfvars` у `.gitignore`.
3. `./up.sh` — створює все (≈10–15 хв, RDS найдовше). У виводі — `shop_url`.
4. Перевірка: `curl <shop_url>/health`, `SHOP_URL=<shop_url> python3 tools/lab.py reset`.
5. `./down.sh` — видаляє все, включно з S3-бакетом і його вмістом (`aws s3 rb --force` у destroy-провізіонері).

Для SSH: `ssh -i labsuser.pem ec2-user@<shop_public_ip>` (ключ `vockey`).
Рівень 1: у `terraform.tfvars` додайте `mode = "simple"` (або на Магазині в `/etc/shop.env` — `MODE=simple`).

## Сценарії (на машині з Python: `export SHOP_URL=http://<IP>:8080`)
| Сценарій | Команди |
|---|---|
| 1.1 / 2.1 (YES) | `curl -X POST $SHOP_URL/admin/reset`; `curl -X POST $SHOP_URL/orders -H "Content-Type: application/json" -d '{"user":"u1","product":"p1","qty":1}'`; `curl $SHOP_URL/state`; файл у S3: `receipts/<order_id>.json` |
| 1.2 наївна | на Складі: `echo NAIVE=1 \| sudo tee /etc/warehouse.env && sudo systemctl restart warehouse`; `python3 tools/lab.py sale` (очікуємо FAIL). Потім `echo "" \| sudo tee /etc/warehouse.env`, restart, ще раз `sale` |
| 1.3 | `python3 tools/lab.py double` |
| 2.1 (NO) | другий `buy u1` -> 402; на Магазині `tools/tx_state.sh` і `tools/tx_state.sh <tx_id>` |
| 2.2 | на Банку `sudo systemctl stop bank`; `lab.py buy u2` -> 503; `sudo systemctl start bank` |
| 2.3 | на Магазині `echo DECISION_DELAY=30 \| sudo tee /etc/shop.env && sudo systemctl restart shop`; `lab.py buy u1 &`; за ~10 с `tools/tx_state.sh <tx_id>` (PREPARED/PREPARED); `sudo systemctl kill -s SIGKILL shop`; після рестарту — знову `tx_state.sh`; `journalctl -u shop -n 50` |
| 2.4 | `DECISION_DELAY=30`; `buy`; під час затримки `sudo systemctl stop bank` (на Банку); після рішення COMMIT — стан tx; через ~1 хв `sudo systemctl start bank` — стан tx |
| 2.5 | `DECISION_DELAY=60`; `python3 tools/lab.py block`; паралельно на Магазині `tools/tx_state.sh <tx_id>` (tx_id див. `tx_state.sh` без аргументів) |
| 2.6 | `DECISION_DELAY=0` (`echo DECISION_DELAY=0 \| sudo tee /etc/shop.env && sudo systemctl restart shop`); `python3 tools/lab.py sale` |
| Backup | на Магазині `sudo bash /opt/app/tools/backup.sh` -> `s3://<bucket>/backups/` |

`journalctl -u shop -f` (і `-u bank`, `-u warehouse`) — журнали координатора й учасників для звіту.