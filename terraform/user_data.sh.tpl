#!/bin/bash
set -x
dnf install -y git python3-pip mariadb105
git clone ${repo_url} /opt/app
pip3 install -r /opt/app/requirements.txt

# Секрети та адреси — зі змінних середовища (не з коду)
cat > /etc/${service}.base.env <<'ENVEOF'
${env}
ENVEOF
chmod 600 /etc/${service}.base.env
# Файл для швидких змін (напр. DECISION_DELAY=60); "-" у unit-файлі = файл необов'язковий
echo "# overrides" > /etc/${service}.env

cat > /etc/systemd/system/${service}.service <<'UNITEOF'
[Unit]
Description=Lab6 ${service}
After=network-online.target
Wants=network-online.target

[Service]
EnvironmentFile=/etc/${service}.base.env
EnvironmentFile=-/etc/${service}.env
WorkingDirectory=/opt/app/services
ExecStart=/usr/bin/python3 -u ${service}.py
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
UNITEOF

systemctl daemon-reload
systemctl enable --now ${service}
