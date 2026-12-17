#!/usr/bin/env bash
# Put the read-only dashboard on the internet behind nginx, Let's Encrypt and a login (ADR-0027).
# Run as root on the server, after the close, with the dashboard container already running
# (docs/dashboard.md) and the domain pointing at the server's Elastic IP:
#
#   sudo deploy/nginx/install.sh DOMAIN [--new-password]
#
# 1. installs nginx, certbot, fail2ban and apache2-utils (htpasswd) from Ubuntu;
# 2. serves port 80 for the Let's Encrypt HTTP challenge only, gets the certificate
#    (no e-mail address is sent; certbot's own timer renews it and reloads nginx);
# 3. creates the login (user "raj", a random 24-character password, bcrypt) unless one exists
#    or --new-password is given, stores the password root-only in
#    $ALGOT_HOST_DIR/dashboard-web-password and sends it once to Raj's Telegram chat (never
#    to the journal or the process list; save it, then delete the message);
# 4. enables HTTPS (GET and HEAD only, rate limit, security headers) and the fail2ban jails;
# 5. checks that the page answers 401 without the login.
#
# Opening ports 80 and 443 in the EC2 security group is done in the AWS console (Raj).
# Undo: rm /etc/nginx/sites-enabled/algot-dashboard*; systemctl reload nginx; close the ports.
set -euo pipefail
umask 077

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
host_dir="${ALGOT_HOST_DIR:-/srv/algot}"
domain="${1:-}"
new_password=0
[[ "${2:-}" == --new-password ]] && new_password=1

if [[ ! "$domain" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$ ]]; then
  echo "usage: $0 DOMAIN [--new-password]   (for example algot-raj.duckdns.org)" >&2
  exit 64
fi
[[ "$(id -u)" == 0 ]] || { echo "run as root (sudo)" >&2; exit 1; }

sites=/etc/nginx/sites-available
enabled=/etc/nginx/sites-enabled
htpasswd_file=/etc/nginx/algot-dashboard.htpasswd
# send_password TEXT: one Telegram message, with the bot token, chat id and text all in curl's
# config on stdin, so none of them is in the process list; unlike deploy/notify.sh nothing goes
# to the journal. Returns non-zero when Telegram is not configured or refuses.
send_password() {
  local env_file="${ALGOT_TELEGRAM_ENV:-$host_dir/telegram.env}" token chat text
  token="$(grep -E '^ALGOT_TELEGRAM_BOT_TOKEN=' "$env_file" 2>/dev/null | tail -1 | cut -d= -f2- | tr -d "\"'")"
  chat="$(grep -E '^ALGOT_TELEGRAM_CHAT_ID=' "$env_file" 2>/dev/null | tail -1 | cut -d= -f2- | tr -d "\"'")"
  [[ -n "$token" && -n "$chat" ]] || return 3
  text="${1//\\/\\\\}"; text="${text//\"/\\\"}"
  printf 'url = "%s/bot%s/sendMessage"\ndata-urlencode = "chat_id=%s"\ndata-urlencode = "text=%s"\n' \
    "${ALGOT_TELEGRAM_API:-https://api.telegram.org}" "$token" "$chat" "$text" |
    curl -sS --fail --max-time 15 --retry 3 --retry-delay 5 -K - -o /dev/null 2>/dev/null
}
render() { sed -e "s#@DOMAIN@#$domain#g" "$here/$1" >"$sites/$1"; chmod 0644 "$sites/$1"; ln -sfn "$sites/$1" "$enabled/$1"; }

echo "== packages"
DEBIAN_FRONTEND=noninteractive apt-get install -y -q nginx certbot fail2ban apache2-utils >/dev/null

echo "== the dashboard answers on 127.0.0.1:8080"
curl -fsS -o /dev/null --max-time 10 http://127.0.0.1:8080/ ||
  echo "warning: nothing on 127.0.0.1:8080 yet; start the dashboard container (docs/dashboard.md)" >&2

echo "== port 80: challenge and redirect only"
install -d -m 0755 /var/www/letsencrypt
rm -f "$enabled/default"
render algot-dashboard-http.conf
nginx -t -q
systemctl enable --now nginx >/dev/null
systemctl reload nginx

echo "== certificate for $domain"
if [[ ! -s "/etc/letsencrypt/live/$domain/fullchain.pem" ]]; then
  certbot certonly --webroot -w /var/www/letsencrypt -d "$domain" \
    --non-interactive --agree-tos --register-unsafely-without-email \
    --deploy-hook "systemctl reload nginx"
fi

echo "== login"
if [[ ! -s "$htpasswd_file" || "$new_password" == 1 ]]; then
  password="$(openssl rand -base64 32 | tr -dc 'A-Za-z0-9' | head -c 24)"
  printf '%s\n' "$password" | htpasswd -B -i -c "$htpasswd_file" raj >/dev/null 2>&1
  chown root:www-data "$htpasswd_file"
  chmod 0640 "$htpasswd_file"
  install -d -m 0700 "$host_dir"
  printf '%s\n' "$password" >"$host_dir/dashboard-web-password"
  chmod 0600 "$host_dir/dashboard-web-password"
  if send_password "Dashboard login for https://$domain/ : user raj, password $password . Save it in your password manager, then delete this message."; then
    echo "login created; the password was sent to Raj's Telegram chat"
  else
    echo "login created; Telegram not reachable: the password is in $host_dir/dashboard-web-password (root only)"
  fi
  unset password
else
  echo "login exists (use --new-password to replace it)"
fi

echo "== HTTPS"
render algot-dashboard-https.conf
nginx -t -q
systemctl reload nginx

echo "== fail2ban"
install -m 0644 "$here/fail2ban-algot.conf" /etc/fail2ban/jail.d/algot-dashboard.conf
systemctl enable --now fail2ban >/dev/null
systemctl restart fail2ban

echo "== check"
code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 --resolve "$domain:443:127.0.0.1" "https://$domain/" || true)"
if [[ "$code" == 401 ]]; then
  echo "OK: https://$domain/ asks for the login (401 without it)"
else
  echo "check: https://$domain/ answered $code, expected 401" >&2
  exit 1
fi
