#!/bin/bash
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  printf '%s\n' 'Run as root on the dedicated Debian VM.' >&2
  exit 1
fi

. /etc/os-release
if [[ $ID != debian ]]; then
  printf '%s\n' 'This setup requires Debian.' >&2
  exit 1
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y ca-certificates curl debian-archive-keyring debian-keyring gnupg jq openssl

install -m 0755 -d /etc/apt/keyrings
curl --proto '=https' --fail --silent --show-error \
  https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc

cat > /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/debian
Suites: ${VERSION_CODENAME:?Debian release codename is missing}
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF

curl --proto '=https' --fail --silent --show-error --location \
  https://dl.cloudsmith.io/public/caddy/stable/gpg.key |
  gpg --batch --yes --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl --proto '=https' --fail --silent --show-error --location \
  https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt -o /etc/apt/sources.list.d/caddy-stable.list
chmod a+r /usr/share/keyrings/caddy-stable-archive-keyring.gpg /etc/apt/sources.list.d/caddy-stable.list

apt-get update
apt-get install -y -o Dpkg::Options::=--force-confold caddy
apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
systemctl enable --now docker
docker compose version
