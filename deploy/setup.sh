#!/usr/bin/env bash
# One-time setup of a fresh Ubuntu 24.04 server (Hetzner, 4 vCPU / 8 GB).
#
# Run as root, from inside the project folder at /srv/newsapp:
#   DOMAIN=example.xyz ANTHROPIC_API_KEY=sk-ant-... CERTBOT_EMAIL=you@mail.com \
#     bash deploy/setup.sh
#
# The domain's A records (example.xyz and www.example.xyz) must already point
# at this server, or the HTTPS step at the end fails (re-run it then).
# Safe to re-run: existing .env and installed parts are kept.
set -euo pipefail

: "${DOMAIN:?Set DOMAIN, e.g. DOMAIN=example.xyz}"
APP_DIR=/srv/newsapp
APP_USER=newsapp
TORCH_VERSION=2.12.1   # same as the local dev environment

if [ "$(pwd)" != "$APP_DIR" ]; then
    echo "Run this from $APP_DIR (the cloned project)." >&2
    exit 1
fi

echo "==> System packages"
apt-get update
apt-get install -y software-properties-common curl unzip git nginx \
    certbot python3-certbot-nginx ffmpeg ufw
# Ubuntu 24.04 ships Python 3.12; the project is developed and tested on 3.11.
add-apt-repository -y ppa:deadsnakes/ppa
apt-get update
apt-get install -y python3.11 python3.11-venv python3.11-dev

echo "==> Swap (safety margin while models load)"
if ! swapon --show | grep -q /swapfile; then
    fallocate -l 4G /swapfile
    chmod 600 /swapfile
    mkswap /swapfile
    swapon /swapfile
    echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

echo "==> Deno (yt-dlp needs a JavaScript runtime for YouTube links)"
if ! command -v deno >/dev/null; then
    curl -fsSL -o /tmp/deno.zip \
        https://github.com/denoland/deno/releases/latest/download/deno-x86_64-unknown-linux-gnu.zip
    unzip -o /tmp/deno.zip -d /usr/local/bin
    chmod +x /usr/local/bin/deno
    rm /tmp/deno.zip
fi

echo "==> App user"
id "$APP_USER" >/dev/null 2>&1 || useradd --system --create-home --shell /usr/sbin/nologin "$APP_USER"
mkdir -p /var/log/newsapp
chown -R "$APP_USER:$APP_USER" "$APP_DIR" /var/log/newsapp

echo "==> Python environment"
sudo -u "$APP_USER" python3.11 -m venv "$APP_DIR/venv"
PIP="sudo -u $APP_USER $APP_DIR/venv/bin/pip"
$PIP install --upgrade pip
# CPU-only torch first; the default Linux wheel pulls ~3-4 GB of unused GPU code.
$PIP install "torch==$TORCH_VERSION" --index-url https://download.pytorch.org/whl/cpu
$PIP install -r requirements.txt gunicorn

echo "==> .env"
if [ ! -f "$APP_DIR/.env" ]; then
    SECRET=$(python3.11 -c "import secrets,string; a=string.ascii_letters+string.digits; print(''.join(secrets.choice(a) for _ in range(64)))")
    cat > "$APP_DIR/.env" <<EOF
DJANGO_DEBUG=0
DJANGO_SECRET_KEY=$SECRET
DJANGO_ALLOWED_HOSTS=$DOMAIN,www.$DOMAIN
DJANGO_CSRF_TRUSTED_ORIGINS=https://$DOMAIN,https://www.$DOMAIN
DJANGO_HTTPS=1
TRUST_X_FORWARDED_FOR=1
ANTHROPIC_API_KEY=${ANTHROPIC_API_KEY:-}
DJANGO_LOG_DIR=/var/log/newsapp
LOG_RETENTION_DAYS=30
PRIVACY_CONTACT_EMAIL=
DJANGO_ADMIN_EMAILS=
ENABLE_VIDEO_INGEST=0
PRELOAD_ASR_MODEL=1
EOF
    chown "$APP_USER:$APP_USER" "$APP_DIR/.env"
    chmod 600 "$APP_DIR/.env"
fi
if ! grep -q '^ANTHROPIC_API_KEY=.\+' "$APP_DIR/.env"; then
    echo "!! ANTHROPIC_API_KEY is empty in $APP_DIR/.env -- summaries will fail until you add it."
fi

echo "==> Database, static files, speech model download"
run_manage() {
    sudo -u "$APP_USER" bash -c "set -a; . $APP_DIR/.env; set +a; cd $APP_DIR; PRELOAD_ASR_MODEL=0 venv/bin/python manage.py $*"
}
run_manage migrate --noinput
run_manage collectstatic --noinput
# Download Whisper now (~1 GB) so problems show up here, not on the first visit.
sudo -u "$APP_USER" "$APP_DIR/venv/bin/python" -c \
    "from huggingface_hub import snapshot_download; snapshot_download('Lingalingeswaran/whisper-small-sinhala_v3')"

echo "==> gunicorn service"
cp "$APP_DIR/deploy/newsapp.service" /etc/systemd/system/newsapp.service
systemctl daemon-reload
systemctl enable newsapp
systemctl restart newsapp

echo "==> nginx"
sed "s/__DOMAIN__/$DOMAIN/g" "$APP_DIR/deploy/nginx.conf" > /etc/nginx/sites-available/newsapp
ln -sf /etc/nginx/sites-available/newsapp /etc/nginx/sites-enabled/newsapp
rm -f /etc/nginx/sites-enabled/default
nginx -t
systemctl reload nginx

echo "==> Firewall"
ufw allow OpenSSH
ufw allow 'Nginx Full'
ufw --force enable

echo "==> HTTPS certificate"
if [ -n "${CERTBOT_EMAIL:-}" ]; then
    EMAIL_ARGS=(--email "$CERTBOT_EMAIL")
else
    EMAIL_ARGS=(--register-unsafely-without-email)
fi
certbot --nginx --non-interactive --agree-tos --redirect "${EMAIL_ARGS[@]}" \
    -d "$DOMAIN" -d "www.$DOMAIN"

echo
echo "Done. Open https://$DOMAIN  (health check: https://$DOMAIN/healthz)"
echo "The speech model takes ~1 minute to load after each restart."
