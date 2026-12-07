#!/bin/bash
echo "Instalando dependencias DJ Mix Player..."

# Cria o ambiente virtual se ainda não existir
if [ ! -d ".venv" ]; then
    python3 -m venv .venv
fi

.venv/bin/pip install -r requirements.txt

# Entrada virtual "DJMIX VIRTUAL CABLE" (PipeWire): recebe o som da saída
# master do app para usar no OBS e outros programas, como se fosse um microfone.
if command -v pw-cli >/dev/null 2>&1; then
    echo "Criando DJMIX VIRTUAL CABLE..."
    CONF_DIR="$HOME/.config/pipewire/pipewire.conf.d"
    mkdir -p "$CONF_DIR"
    cat > "$CONF_DIR/djmix-virtual-cable.conf" <<'CONF'
# Criado pelo DJ Mix Player — entrada virtual com o som da saída master.
context.objects = [
    { factory = adapter
        args = {
            factory.name     = support.null-audio-sink
            node.name        = "djmix_virtual_cable"
            node.description = "DJMIX VIRTUAL CABLE"
            media.class      = Audio/Source/Virtual
            audio.position   = [ FL FR ]
            monitor.channel-volumes = true
        }
    }
    { factory = adapter
        args = {
            factory.name     = support.null-audio-sink
            node.name        = "djmix_sem_saida"
            node.description = "DJMIX Sem saída"
            media.class      = Audio/Sink
            audio.position   = [ FL FR ]
            priority.session = 0
            priority.driver  = 0
        }
    }
]
CONF
    # Cria já agora (sem precisar reiniciar o PipeWire), se ainda não existir
    if ! pw-link -i 2>/dev/null | grep -q '^djmix_virtual_cable:'; then
        pw-cli create-node adapter '{ factory.name=support.null-audio-sink node.name=djmix_virtual_cable node.description="DJMIX VIRTUAL CABLE" media.class=Audio/Source/Virtual audio.position=[FL FR] monitor.channel-volumes=true object.linger=true }' >/dev/null
    fi
    # Saída muda usada pela opção "Nenhuma" em Saída principal / Pré-escuta
    if ! pw-link -i 2>/dev/null | grep -q '^djmix_sem_saida:'; then
        pw-cli create-node adapter '{ factory.name=support.null-audio-sink node.name=djmix_sem_saida node.description="DJMIX Sem saída" media.class=Audio/Sink audio.position=[FL FR] priority.session=0 priority.driver=0 object.linger=true }' >/dev/null
    fi
else
    echo "AVISO: PipeWire (pw-cli) não encontrado — DJMIX VIRTUAL CABLE não foi criado."
fi

echo ""
echo "Pronto! Para rodar: ./rodar.sh"
