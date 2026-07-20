#!/bin/bash
# update_manifest_linux.sh — atualiza só o version.json (entrada "linux") no Dropbox,
# sem rebuildar o .deb. Útil pra publicar a entrada Linux depois de configurar o
# LINUX_URL, ou pra corrigir changelog/versão sem passar pelo build_deb.sh de novo.
set -e

# -----------------------------------------------------------
#  CONFIGURACAO - mesmo valor usado em release_linux.sh
# -----------------------------------------------------------
DROPBOX_DIR="$HOME/Dropbox/APLICATIVOS UTEIS"
LINUX_URL="https://www.dropbox.com/scl/fi/zlm0rn3mag8oks5i0j8wr/DJMixPlayer_latest_amd64.deb?rlkey=b278vt5mkqfw42nk9kuu0ysct&dl=1"
# -----------------------------------------------------------

DEB_FILE="$DROPBOX_DIR/DJMixPlayer_latest_amd64.deb"
MANIFEST="$DROPBOX_DIR/build_updates/version.json"

if [ -z "$LINUX_URL" ]; then
    echo "ERRO: preencha LINUX_URL no topo deste script com o link"
    echo "de compartilhamento do Dropbox para DJMixPlayer_latest_amd64.deb (?dl=1)."
    exit 1
fi

if [ ! -f "$DEB_FILE" ]; then
    echo "ERRO: $DEB_FILE não encontrado."
    echo "Rode bash release_linux.sh (ou build_deb.sh + cp) antes."
    exit 1
fi

APP_VERSION=$(python3 -c "from version import APP_VERSION; print(APP_VERSION)")
echo "Versão: $APP_VERSION"

read -rp "Changelog (Enter para 'Correções e melhorias gerais'): " CHANGELOG
CHANGELOG="${CHANGELOG:-Correções e melhorias gerais}"

python3 -c "
import hashlib, json, sys
from pathlib import Path

deb_path, manifest_path, version, changelog, linux_url = sys.argv[1:6]

def sha256_of(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()

manifest_path = Path(manifest_path)
manifest = json.loads(manifest_path.read_text(encoding='utf-8')) if manifest_path.exists() else {}
manifest['version'] = version
manifest['changelog'] = changelog
manifest['linux'] = {'url': linux_url, 'sha256': sha256_of(deb_path)}
manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
print('Atualizado:', manifest_path)
print(json.dumps(manifest, ensure_ascii=False, indent=2))
" "$DEB_FILE" "$MANIFEST" "$APP_VERSION" "$CHANGELOG" "$LINUX_URL"

echo
echo "Entrada Windows preservada — só 'version', 'changelog' e 'linux' foram tocados."
