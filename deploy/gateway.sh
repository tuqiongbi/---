#!/bin/sh
set -eu
key=$(cat /run/secrets/gateway_key)
case "$key" in ''|*[!a-f0-9]*) exit 1;; esac
test "${#key}" -ge 48
umask 077
printf 'proxy_set_header X-Gateway-Key "%s";\n' "$key" > /tmp/gateway-key.conf
exec nginx -g 'daemon off;'
