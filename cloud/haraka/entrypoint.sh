#!/bin/sh
set -eu

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
HARAKA_DIR="${HARAKA_DIR:-$SCRIPT_DIR}"
CONFIG_DIR="${HARAKA_DIR}/config"
QUEUE_DIR="${HARAKA_QUEUE_DIR:-${HARAKA_DIR}/queue}"
SINK_DIR="${HARAKA_SINK_DIR:-${QUEUE_DIR}/sink}"
HOST="${HARAKA_HOST:-0.0.0.0}"
PORT="${HARAKA_PORT:-2525}"
HOSTNAME="${HARAKA_HOSTNAME:-mail.smart-campus.local}"
LOGLEVEL="${HARAKA_LOGLEVEL:-INFO}"
DELIVERY_MODE="${HARAKA_DELIVERY_MODE:-outbound}"

mkdir -p "$CONFIG_DIR" "$QUEUE_DIR" "$SINK_DIR"

# Core Haraka server identity and logging
printf "%s\n" "$HOSTNAME" > "$CONFIG_DIR/me"
printf "%s\n" "$LOGLEVEL" > "$CONFIG_DIR/loglevel"

cat > "$CONFIG_DIR/smtp.ini" <<EOF
[main]
listen=${HOST}:${PORT}
nodes=1
daemonize=false
inactivity_timeout=60
EOF

cat > "$CONFIG_DIR/outbound.ini" <<EOF
disabled=false
enable_tls=true
maxTempFailures=13
concurrency_max=100
queue_dir=${QUEUE_DIR}
EOF

# Build active plugin list dynamically based on environment configuration
PLUGINS_FILE="$CONFIG_DIR/plugins"
: > "$PLUGINS_FILE"

if [ -n "${HARAKA_AUTH_USER:-}" ] && [ -n "${HARAKA_AUTH_PASS:-}" ]; then
    cat > "$CONFIG_DIR/auth_flat_file.ini" <<EOF
[core]
methods=PLAIN,LOGIN
constrain_sender=false

[users]
${HARAKA_AUTH_USER}=${HARAKA_AUTH_PASS}
EOF
    printf "auth/flat_file\n" >> "$PLUGINS_FILE"
fi

printf "smart_campus_relay\n" >> "$PLUGINS_FILE"

if [ "$DELIVERY_MODE" = "forward" ] && [ -n "${HARAKA_UPSTREAM_HOST:-}" ]; then
    UPSTREAM_PORT="${HARAKA_UPSTREAM_PORT:-587}"
    UPSTREAM_TLS="${HARAKA_UPSTREAM_TLS:-true}"
    cat > "$CONFIG_DIR/smtp_forward.ini" <<EOF
[main]
host=${HARAKA_UPSTREAM_HOST}
port=${UPSTREAM_PORT}
enable_tls=${UPSTREAM_TLS}
EOF
    if [ -n "${HARAKA_UPSTREAM_USER:-}" ] && [ -n "${HARAKA_UPSTREAM_PASS:-}" ]; then
        cat >> "$CONFIG_DIR/smtp_forward.ini" <<EOF
auth_type=plain
auth_user=${HARAKA_UPSTREAM_USER}
auth_pass=${HARAKA_UPSTREAM_PASS}
EOF
    fi
    printf "queue/smtp_forward\n" >> "$PLUGINS_FILE"
fi

exec "${HARAKA_DIR}/node_modules/.bin/haraka" -c "${HARAKA_DIR}"
