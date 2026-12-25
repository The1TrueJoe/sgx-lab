#!/bin/sh
# install.sh: run on the lab VM as a sudoer, from a checkout at /srv/sgx-lab/app (owned by sgxlab).
set -eu
sudo apt-get install -y -qq age python3-yaml sqlite3 iputils-ping >/dev/null
# unprivileged ICMP for the service (NoNewPrivileges ignores ping's file capability)
echo "net.ipv4.ping_group_range = $(id -g sgxlab) $(id -g sgxlab)" | sudo tee /etc/sysctl.d/60-sgx-lab-ping.conf >/dev/null
sudo sysctl -q -p /etc/sysctl.d/60-sgx-lab-ping.conf
sudo install -d -o sgxlab -g sgxlab -m 750 /srv/sgx-lab /srv/sgx-lab/jobs /srv/sgx-lab/cache /srv/sgx-lab/state
sudo install -d -o sgxlab -g sgxlab -m 700 /srv/sgx-lab/secrets /home/sgxlab/.config/sgx-lab
sudo install -d -o root -g sgxlab -m 750 /etc/sgx-lab /etc/sgx-lab/inventory /etc/sgx-lab/plugins
# the service user may restart its own unit (deploy/push.sh), nothing else
echo 'sgxlab ALL=(root) NOPASSWD: /usr/bin/systemctl restart sgx-lab, /usr/bin/systemctl start sgx-lab, /usr/bin/systemctl stop sgx-lab' |
  sudo tee /etc/sudoers.d/sgx-lab >/dev/null
sudo chmod 440 /etc/sudoers.d/sgx-lab
sudo visudo -cq
sudo -u sgxlab /srv/sgx-lab/app/bin/sgx-lab secret init
sudo install -m 644 /srv/sgx-lab/app/deploy/sgx-lab.service /etc/systemd/system/sgx-lab.service
sudo install -m 644 /srv/sgx-lab/app/deploy/sgx-lab-gc.service /etc/systemd/system/sgx-lab-gc.service
sudo install -m 644 /srv/sgx-lab/app/deploy/sgx-lab-gc.timer /etc/systemd/system/sgx-lab-gc.timer
sudo systemctl daemon-reload
sudo systemctl enable --now sgx-lab.service sgx-lab-gc.timer
systemctl --no-pager status sgx-lab.service | head -5
