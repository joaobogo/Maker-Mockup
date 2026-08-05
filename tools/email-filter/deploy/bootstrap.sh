#!/usr/bin/env bash
#
# Prepare a fresh Debian or Ubuntu host to verify email addresses.
#
# Two things make the difference between a host that verifies a list in hours
# and one that reports "undetermined" for everything:
#
#   1. A local recursive resolver. Public resolvers throttle a single source
#      at around 50 domains/sec no matter how much concurrency you throw at
#      them. Running unbound removes that ceiling entirely, which is the
#      single highest-leverage change available for the DNS stage.
#   2. Outbound port 25 and matching forward/reverse DNS. This script cannot
#      grant either -- your provider does -- but it checks and tells you.
#
# Idempotent: safe to run again after fixing something.
#
# Usage:
#   sudo ./bootstrap.sh --helo mail.yourdomain.com --mail-from probe@yourdomain.com

set -euo pipefail

HELO=""
MAIL_FROM=""
INSTALL_DIR="/opt/emailfilter"
SERVICE_USER="emailfilter"
WITH_UNBOUND=1
WITH_SERVICE=0

usage() {
    sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'
    cat <<'EOF'

Options:
  --helo HOSTNAME        name to announce in SMTP (must resolve to this host)
  --mail-from ADDRESS    envelope sender (a domain you control)
  --install-dir PATH     where to install (default: /opt/emailfilter)
  --no-unbound           skip installing the local resolver
  --with-service         install a systemd unit for the web interface
  -h, --help             this text
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --helo)         HELO="${2:-}"; shift 2 ;;
        --mail-from)    MAIL_FROM="${2:-}"; shift 2 ;;
        --install-dir)  INSTALL_DIR="${2:-}"; shift 2 ;;
        --no-unbound)   WITH_UNBOUND=0; shift ;;
        --with-service) WITH_SERVICE=1; shift ;;
        -h|--help)      usage; exit 0 ;;
        *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
    esac
done

if [[ -z "$HELO" || -z "$MAIL_FROM" ]]; then
    echo "error: --helo and --mail-from are both required." >&2
    echo "They have no defaults on purpose: a HELO name that does not resolve" >&2
    echo "back to this host gets refused by exactly the servers worth asking." >&2
    exit 2
fi

if [[ "$(id -u)" -ne 0 ]]; then
    echo "error: run this with sudo (it installs packages and a service)." >&2
    exit 2
fi

say()  { printf '\n\033[1m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[33m    warning: %s\033[0m\n' "$*"; }

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOURCE_DIR="$(dirname "$SCRIPT_DIR")"

# ---------------------------------------------------------------------------
say "Checking the base system"

if ! command -v python3 >/dev/null 2>&1; then
    apt-get update -qq
    apt-get install -y -qq python3
fi

PY_VERSION="$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
    echo "error: Python 3.10+ required, found $PY_VERSION" >&2
    exit 1
fi
echo "    Python $PY_VERSION"

# ---------------------------------------------------------------------------
if [[ "$WITH_UNBOUND" -eq 1 ]]; then
    say "Installing a local recursive resolver"

    if ! command -v unbound >/dev/null 2>&1; then
        apt-get update -qq
        apt-get install -y -qq unbound
    fi

    # Tuned for bulk MX lookups rather than a desktop's handful of queries.
    cat > /etc/unbound/unbound.conf.d/emailfilter.conf <<'UNBOUND'
server:
    interface: 127.0.0.1
    access-control: 127.0.0.0/8 allow
    # A large cache is the whole point: a lead list revisits the same
    # popular domains constantly.
    msg-cache-size: 128m
    rrset-cache-size: 256m
    cache-max-ttl: 86400
    # Bulk lookups need far more outstanding queries than the default.
    outgoing-range: 8192
    num-queries-per-thread: 4096
    so-rcvbuf: 8m
    # Most lead domains have no IPv6-only mail path, and failed AAAA
    # lookups cost real time at this volume.
    prefer-ip4: yes
    hide-identity: yes
    hide-version: yes
UNBOUND

    if unbound-checkconf >/dev/null 2>&1; then
        systemctl enable unbound >/dev/null 2>&1 || true
        systemctl restart unbound
        echo "    unbound listening on 127.0.0.1:53"
    else
        warn "unbound config failed validation; continuing without it"
        unbound-checkconf || true
        WITH_UNBOUND=0
    fi
fi

# ---------------------------------------------------------------------------
say "Installing emailfilter into $INSTALL_DIR"

mkdir -p "$INSTALL_DIR"
cp -r "$SOURCE_DIR/emailfilter" "$SOURCE_DIR/pyproject.toml" "$INSTALL_DIR/"
[[ -f "$SOURCE_DIR/README.md" ]] && cp "$SOURCE_DIR/README.md" "$INSTALL_DIR/"

if ! id "$SERVICE_USER" >/dev/null 2>&1; then
    useradd --system --home-dir "$INSTALL_DIR" --shell /usr/sbin/nologin "$SERVICE_USER"
fi
mkdir -p "$INSTALL_DIR/runs"
chown -R "$SERVICE_USER":"$SERVICE_USER" "$INSTALL_DIR"

# No dependencies to install, so a venv buys nothing but isolation from a
# future system-package rename. Cheap enough to take.
python3 -m venv "$INSTALL_DIR/venv" 2>/dev/null || apt-get install -y -qq python3-venv
python3 -m venv "$INSTALL_DIR/venv"
"$INSTALL_DIR/venv/bin/pip" install --quiet --upgrade pip >/dev/null 2>&1 || true
"$INSTALL_DIR/venv/bin/pip" install --quiet "$INSTALL_DIR"
ln -sf "$INSTALL_DIR/venv/bin/emailfilter" /usr/local/bin/emailfilter
echo "    emailfilter installed; 'emailfilter --version' now works"

# ---------------------------------------------------------------------------
if [[ "$WITH_SERVICE" -eq 1 ]]; then
    say "Installing the web interface as a service"

    cat > /etc/systemd/system/emailfilter.service <<SERVICE
[Unit]
Description=emailfilter web interface
After=network-online.target

[Service]
Type=simple
User=$SERVICE_USER
WorkingDirectory=$INSTALL_DIR
# Loopback only. This interface has no authentication and can read any file
# the service user can. Put a real reverse proxy with auth in front before
# exposing it, rather than changing this to 0.0.0.0.
ExecStart=$INSTALL_DIR/venv/bin/emailfilter serve --host 127.0.0.1 --port 8000 \\
    --workdir $INSTALL_DIR/runs --cache $INSTALL_DIR/domain-cache.sqlite
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ReadWritePaths=$INSTALL_DIR

[Install]
WantedBy=multi-user.target
SERVICE

    systemctl daemon-reload
    systemctl enable emailfilter >/dev/null 2>&1 || true
    systemctl restart emailfilter
    echo "    running on http://127.0.0.1:8000 (loopback only)"
    echo "    reach it with: ssh -L 8000:127.0.0.1:8000 <this-host>"
fi

# ---------------------------------------------------------------------------
say "Checking whether this host can actually verify over SMTP"

DOCTOR_ARGS=(doctor --helo "$HELO" --mail-from "$MAIL_FROM")
set +e
emailfilter "${DOCTOR_ARGS[@]}"
DOCTOR_STATUS=$?
set -e

# ---------------------------------------------------------------------------
RESOLVER_HINT=""
[[ "$WITH_UNBOUND" -eq 1 ]] && RESOLVER_HINT=" --resolvers 127.0.0.1 --concurrency 1000 --qps 5000"

if [[ "$DOCTOR_STATUS" -eq 0 ]]; then
    say "Ready"
    cat <<EOF
Both stages will work from this host.

  emailfilter filter leads.csv -o out/${RESOLVER_HINT}
  emailfilter verify out/verify.csv -o out/smtp/ \\
      --helo $HELO --mail-from $MAIL_FROM
  emailfilter export out/ -o final.csv

Start with a few thousand addresses and check the deliverable rate looks
plausible before committing the whole list.
EOF
else
    say "Not ready yet"
    cat <<EOF
The checks above list what is wrong and how to fix it. Until they pass,
stage one still works and is worth running on its own:

  emailfilter filter leads.csv -o out/${RESOLVER_HINT}
  emailfilter export out/ -o final.csv

That alone removes what is provably undeliverable. Re-run this script, or
just 'emailfilter doctor', once the remaining items are sorted.
EOF
fi

exit "$DOCTOR_STATUS"
