#!/usr/bin/env bash
# Run once on a fresh Oracle Cloud Ubuntu server:
#   bash deploy/server-setup.sh
# Installs Docker and opens ports 80 and 443 in the server's own firewall.
# (The Oracle Cloud network also needs those two ports opened: see deploy/README.md.)
set -euo pipefail

if ! command -v docker >/dev/null; then
  curl -fsSL https://get.docker.com | sudo sh
  sudo usermod -aG docker "$USER"
fi

# Oracle's Ubuntu images ship with iptables rules that reject everything except SSH.
for port in 80 443; do
  if ! sudo iptables -C INPUT -p tcp --dport "$port" -j ACCEPT 2>/dev/null; then
    sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport "$port" -j ACCEPT
  fi
done
sudo netfilter-persistent save 2>/dev/null || sudo sh -c 'iptables-save > /etc/iptables/rules.v4'

echo "Done. Log out and back in so Docker works without sudo."
