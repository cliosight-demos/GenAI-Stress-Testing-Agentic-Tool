#!/usr/bin/env bash
# Install a local-only mail server (Postfix) for Cliosight automation on a
# Debian or Ubuntu VM. Run it once, as root:
#
#     sudo bash deploy/install_mail_server.sh
#
# What it sets up:
#   * Postfix listening on 127.0.0.1 only, so it is not reachable from the network.
#   * Delivery of local mail into the Maildir of the Cliosight service user.
#   * "+" address tags: cliosight+reports@localhost reaches the same mailbox,
#     so each workflow trigger can have its own address.
#
# Mail to outside addresses is NOT relayed. To send mail outside the VM, an
# administrator must configure a relay host in Postfix and list the permitted
# recipient domains in CLIOSIGHT_MAIL_ALLOWED_DOMAINS.
set -euo pipefail

SERVICE_USER="${CLIOSIGHT_USER:-cliosight}"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Run this script as root, for example: sudo bash $0" >&2
  exit 1
fi
if ! command -v apt-get >/dev/null 2>&1; then
  echo "This script supports Debian and Ubuntu only." >&2
  exit 1
fi
if ! [[ "$SERVICE_USER" =~ ^[a-z_][a-z0-9_-]{0,31}$ ]]; then
  echo "CLIOSIGHT_USER must be a simple Linux user name." >&2
  exit 1
fi

# The worker must run as this user so that it can read the mailbox.
if ! id "$SERVICE_USER" >/dev/null 2>&1; then
  useradd --create-home --shell /usr/sbin/nologin "$SERVICE_USER"
fi
HOME_DIR="$(getent passwd "$SERVICE_USER" | cut -d: -f6)"
MAILDIR="$HOME_DIR/Maildir"

echo "postfix postfix/main_mailer_type select Local only" | debconf-set-selections
echo "postfix postfix/mailname string localhost" | debconf-set-selections
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y postfix

postconf -e "inet_interfaces = loopback-only"
postconf -e "mynetworks = 127.0.0.0/8 [::1]/128"
postconf -e "mydestination = localhost, localhost.localdomain, \$myhostname"
postconf -e "home_mailbox = Maildir/"
postconf -e "mailbox_command ="
postconf -e "recipient_delimiter = +"
postconf -e "default_transport = error:mail to outside addresses is disabled on this VM"
postconf -e "relay_transport = error:mail to outside addresses is disabled on this VM"

install -d -o "$SERVICE_USER" -g "$SERVICE_USER" -m 700 \
  "$MAILDIR" "$MAILDIR/new" "$MAILDIR/cur" "$MAILDIR/tmp"

postfix check
systemctl enable postfix
systemctl restart postfix

cat <<SETTINGS

The local mail server is ready. Give these settings to the Cliosight web app
and worker (for example in their systemd unit or environment file):

  CLIOSIGHT_MAILDIR=$MAILDIR
  CLIOSIGHT_SMTP_HOST=127.0.0.1
  CLIOSIGHT_SMTP_PORT=25
  CLIOSIGHT_MAIL_FROM=$SERVICE_USER@localhost
  CLIOSIGHT_MAIL_ALLOWED_DOMAINS=localhost

To test delivery, send a message and look for a new file in $MAILDIR/new:

  printf 'Subject: send report\n\nHello\n' | sendmail $SERVICE_USER+reports@localhost
SETTINGS
