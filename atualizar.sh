#!/bin/bash
# Atualiza o DJ Mix Player no Linux — remove versão anterior e instala a nova
set -e

echo "=== Atualizando DJ Mix Player ==="

# Fecha o app se estiver rodando
if pgrep -x "djmixplayer" > /dev/null 2>&1; then
    echo "Fechando DJ Mix Player..."
    pkill -x "djmixplayer" || true
    sleep 1
fi

# Remove versão anterior instalada via .deb
if dpkg -l djmixplayer 2>/dev/null | grep -q "^ii"; then
    echo "Removendo versão anterior..."
    sudo dpkg -r djmixplayer
fi

# Procura o .deb mais recente no diretório atual
DEB_FILE=$(ls -t djmixplayer_*_amd64.deb 2>/dev/null | head -1)

if [ -z "$DEB_FILE" ]; then
    echo ""
    echo "ERRO: Nenhum arquivo djmixplayer_*_amd64.deb encontrado neste diretório."
    echo "Baixe o .deb mais recente da pasta compartilhada do Dropbox e coloque-o aqui."
    exit 1
fi

echo "Instalando $DEB_FILE..."
sudo dpkg -i "$DEB_FILE"
sudo apt-get install -f -y 2>/dev/null || true

echo ""
echo "=== Atualização concluída! ==="
echo "Abra o DJ Mix Player pelo menu de aplicativos."
