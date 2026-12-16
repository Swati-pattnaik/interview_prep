#!/bin/zsh
# One-time: store Gmail App Password in the macOS Keychain and save the address in app settings.
# Create an App Password at https://myaccount.google.com/apppasswords (needs 2-Step Verification).
set -euo pipefail
cd "$(dirname "$0")/.."
read "EMAIL?Gmail address: "
read -s "PW?Gmail App Password (16 chars, input hidden): "; echo
PW="${PW// /}"
/usr/bin/security add-generic-password -U -s interview-prep-gmail -a "$EMAIL" -w "$PW" -T /usr/bin/security
.venv/bin/python - "$EMAIL" <<'PY'
import sys
from app import db
db.init_db()
db.set_setting("email_from", sys.argv[1])
if not db.get_setting("email_to"):
    db.set_setting("email_to", sys.argv[1])
print("Saved. Use Settings → 'Send test email' to verify.")
PY
