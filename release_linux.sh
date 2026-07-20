#!/bin/bash
# release_linux.sh — builda o .deb e publica no Dropbox (link fixo, sem trocar a cada release)
set -e

echo "==========================================================="
echo "   DJ Mix Player - Release Linux (Dropbox)"
echo "==========================================================="

# -----------------------------------------------------------
#  CONFIGURACAO - preencha UMA VEZ e nunca mais mexa
#
#  LINUX_URL = link de compartilhamento do Dropbox para
#              "DJMixPlayer_latest_amd64.deb" (termine em dl=1)
#              Deixe vazio se ainda não tiver criado o link.
# -----------------------------------------------------------
DROPBOX_DIR="$HOME/Dropbox/APLICATIVOS UTEIS"
LINUX_URL="https://www.dropbox.com/scl/fi/zlm0rn3mag8oks5i0j8wr/DJMixPlayer_latest_amd64.deb?rlkey=b278vt5mkqfw42nk9kuu0ysct&dl=1"
# -----------------------------------------------------------

if [ ! -d "$DROPBOX_DIR" ]; then
    echo
    echo "ERRO: pasta do Dropbox não encontrada:"
    echo "$DROPBOX_DIR"
    echo
    exit 1
fi

APP_VERSION=$(python3 -c "from version import APP_VERSION; print(APP_VERSION)")
echo
echo "Versão: $APP_VERSION"

echo
read -rp "Changelog (Enter para 'Correções e melhorias gerais'): " CHANGELOG
CHANGELOG="${CHANGELOG:-Correções e melhorias gerais}"

echo
echo "[1/3] Empacotando .deb..."
bash build_deb.sh

if [ ! -f "dist/DJMixPlayer_latest_amd64.deb" ]; then
    echo "ERRO: .deb não foi gerado."
    exit 1
fi

echo
echo "[2/3] Copiando .deb para o Dropbox..."
cp "dist/DJMixPlayer_latest_amd64.deb" "$DROPBOX_DIR/DJMixPlayer_latest_amd64.deb"

if [ -z "$LINUX_URL" ]; then
    echo
    echo "==========================================================="
    echo "  .deb copiado para o Dropbox:"
    echo "  $DROPBOX_DIR/DJMixPlayer_latest_amd64.deb"
    echo
    echo "  LINUX_URL ainda não configurado — version.json NÃO foi"
    echo "  atualizado. Pegue o link de compartilhamento (?dl=1) desse"
    echo "  arquivo no Dropbox, cole em LINUX_URL no topo deste script"
    echo "  e rode de novo para publicar o version.json."
    echo "==========================================================="
    exit 0
fi

echo
echo "[3/3] Gerando e publicando version.json (mescla com a entrada Windows já publicada)..."
python3 packaging/make_manifest.py "" "$LINUX_URL" "$DROPBOX_DIR/build_updates/version.json"
python3 -c "
import json, sys
p = 'dist/version.json'
d = json.load(open(p, encoding='utf-8'))
d['changelog'] = sys.argv[1]
json.dump(d, open(p, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
" "$CHANGELOG"

mkdir -p "$DROPBOX_DIR/build_updates"
cp "dist/version.json" "$DROPBOX_DIR/build_updates/version.json"

echo
echo "==========================================================="
echo "  Release v$APP_VERSION enviada para o Dropbox!"
echo "  Aguarde o check verde (sincronização) antes de avisar os usuários."
echo "==========================================================="
