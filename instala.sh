#!/bin/bash
# Descarga la última versión y la instala. Uso: ... | sudo bash -s prueba|cable|lora
set -euo pipefail
principal() {
  [ "$(id -u)" = 0 ] || { echo "Falta sudo"; exit 1; }
  D=$(mktemp -d)
  python3 - "$D" <<'P'
import hashlib, io, json, sys, urllib.request, zipfile
b = lambda u: urllib.request.urlopen(u, timeout=30).read()
m = json.loads(b("https://raw.githubusercontent.com/dpiedraal-code/dripfresh-controlador/main/version.json"))
z = b(m["zip"])
if hashlib.sha256(z).hexdigest() != m["sha256"]:
    raise SystemExit("La descarga ha llegado dañada: vuelve a intentarlo")
zipfile.ZipFile(io.BytesIO(z)).extractall(sys.argv[1])
print("Descargada la versión", m["version"])
P
  bash "$D/nebula/instalar.sh" "${1:-prueba}" </dev/null
  rm -rf "$D"
}
principal "$@"
