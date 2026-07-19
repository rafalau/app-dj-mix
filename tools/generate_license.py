#!/usr/bin/env python3
"""
Gera um arquivo license.lic para uma máquina autorizada.

Uso:
    python tools/generate_license.py <machine_id> <nome_usuario> [validade_YYYY-MM-DD]

Exemplo:
    python tools/generate_license.py A1B2C3D4E5F60718 "João Silva"
    python tools/generate_license.py A1B2C3D4E5F60718 "João Silva" 2027-12-31

O arquivo gerado deve ser enviado ao usuário para colocar em:
    Windows: %APPDATA%\.djmixplayer\license.lic
    Linux:   ~/.djmixplayer/license.lic
"""
import base64
import json
import sys
from datetime import date
from pathlib import Path

# ── CHAVE PRIVADA — MANTENHA EM SEGREDO, NUNCA COMPARTILHE ──────────────────
_PRIVATE_KEY_B64 = "edka0BQ+fKgjBxZs2GBcRUDDXXvc64P4b0d2kR7l6Es="
# ─────────────────────────────────────────────────────────────────────────────


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(1)

    machine_id = sys.argv[1].upper()
    user       = sys.argv[2]
    expiry     = sys.argv[3] if len(sys.argv) >= 4 else None
    issued     = date.today().isoformat()

    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import (
            Encoding, PrivateFormat, NoEncryption
        )
    except ImportError:
        print("Instale: pip install cryptography")
        sys.exit(1)

    priv_key = Ed25519PrivateKey.from_private_bytes(
        base64.b64decode(_PRIVATE_KEY_B64)
    )

    payload = f"{machine_id}|{user}|{issued}|{expiry}".encode()
    sig = base64.b64encode(priv_key.sign(payload)).decode()

    lic = {
        "machine_id": machine_id,
        "user":       user,
        "issued":     issued,
        "expiry":     expiry,
        "signature":  sig,
    }

    out = Path(f"license_{machine_id[:8]}.lic")
    out.write_text(json.dumps(lic, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Licença gerada: {out}")
    print(f"  Usuário : {user}")
    print(f"  Máquina : {machine_id}")
    print(f"  Emitida : {issued}")
    print(f"  Validade: {expiry or 'permanente'}")
    print()
    print(f"Envie o arquivo '{out}' ao usuário.")
    print("Ele deve salvá-lo em:")
    print(r"  Windows: %APPDATA%\.djmixplayer\license.lic")
    print(r"  Linux:   ~/.djmixplayer/license.lic")


if __name__ == "__main__":
    main()
