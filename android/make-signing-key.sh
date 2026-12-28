#!/usr/bin/env bash
# Makes the private key that signs the Modem app, on your own computer. Run it once, keep the folder it makes
# somewhere safe (a password manager), and never put it in this repository. Needs only openssl; on Windows use
# Git Bash.
#
#   ./make-signing-key.sh [folder]      default: ~/modem-signing-key
set -euo pipefail
umask 077
out="${1:-$HOME/modem-signing-key}"
[[ -e "$out" ]] && { echo "$out already exists. A second key can't update apps signed with the first." >&2; exit 1; }
mkdir -p "$out"

openssl rand -hex 24 | tr -d '\r\n' > "$out/password.txt"
printf '[req]\nprompt = no\ndistinguished_name = dn\n[dn]\nCN = Modem\nO = NERGAA\n' > "$out/req.cnf"
openssl req -x509 -newkey rsa:4096 -sha256 -days 10950 -nodes -config "$out/req.cnf" \
  -keyout "$out/key.pem" -out "$out/cert.pem" 2>/dev/null
openssl pkcs12 -export -name modem -inkey "$out/key.pem" -in "$out/cert.pem" \
  -out "$out/modem.p12" -passout "file:$out/password.txt"
openssl base64 -A -in "$out/modem.p12" -out "$out/keystore-base64.txt"
rm "$out/key.pem" "$out/cert.pem" "$out/req.cnf"

cat <<TEXT
Made $out

On GitHub: the repository's Settings → Secrets and variables → Actions → New repository secret. Add two:
  MODEM_KEYSTORE_BASE64      everything in keystore-base64.txt
  MODEM_KEYSTORE_PASSWORD    everything in password.txt
TEXT
