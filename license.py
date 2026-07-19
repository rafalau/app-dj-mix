"""
Verificação de licença Ed25519 para DJ Mix Player.
A chave privada fica apenas com o desenvolvedor (tools/generate_license.py).
"""
import base64
import hashlib
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

# Chave pública Ed25519 — gerada uma única vez pelo desenvolvedor
_PUBLIC_KEY_B64 = "SiOWUdqwIOLBCy8uEMH9nK4sdGVdpKkWnYNoL5UJFzE="

_LICENSE_FILENAME = "license.lic"


@dataclass
class LicenseInfo:
    machine_id: str
    user: str
    issued: str
    expiry: str | None


def _get_windows_machine_guid() -> str:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\Microsoft\Cryptography") as k:
            return winreg.QueryValueEx(k, "MachineGuid")[0]
    except Exception:
        return ""


def _get_disk_serial() -> str:
    try:
        result = subprocess.run(
            ["wmic", "diskdrive", "get", "SerialNumber"],
            capture_output=True, text=True, timeout=5
        )
        lines = [l.strip() for l in result.stdout.splitlines()
                 if l.strip() and l.strip() != "SerialNumber"]
        return lines[0] if lines else ""
    except Exception:
        return ""


def get_machine_id() -> str:
    """Retorna ID único desta máquina (16 chars hex maiúsculo)."""
    if sys.platform.startswith("win"):
        raw = _get_windows_machine_guid() + "|" + _get_disk_serial()
    else:
        try:
            raw = Path("/etc/machine-id").read_text().strip()
        except Exception:
            raw = ""
    return hashlib.sha256(raw.encode()).hexdigest()[:16].upper()


def _license_dirs() -> list[Path]:
    """Locais onde o app procura o arquivo de licença."""
    dirs = []
    if sys.platform.startswith("win"):
        appdata = os.environ.get("APPDATA", "")
        if appdata:
            dirs.append(Path(appdata) / ".djmixplayer")
    else:
        dirs.append(Path.home() / ".djmixplayer")
    # também aceita licença ao lado do executável (para deploy manual)
    exe_dir = Path(sys._MEIPASS) if hasattr(sys, "_MEIPASS") else Path(__file__).parent
    dirs.append(exe_dir)
    return dirs


def find_license() -> Path | None:
    for d in _license_dirs():
        p = d / _LICENSE_FILENAME
        if p.exists():
            return p
    return None


def default_license_dir() -> Path:
    """Pasta padrão onde salvar a licença (AppData)."""
    if sys.platform.startswith("win"):
        appdata = os.environ.get("APPDATA", str(Path.home()))
        return Path(appdata) / ".djmixplayer"
    return Path.home() / ".djmixplayer"


def verify_license(lic_path: Path) -> tuple[bool, LicenseInfo | None, str]:
    """
    Verifica a licença em lic_path.
    Retorna (válida, LicenseInfo, mensagem_erro).
    """
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
        from cryptography.exceptions import InvalidSignature

        data = json.loads(lic_path.read_text(encoding="utf-8"))

        machine_id = data.get("machine_id", "")
        user       = data.get("user", "")
        issued     = data.get("issued", "")
        expiry     = data.get("expiry")
        sig_b64    = data.get("signature", "")

        pub_key = Ed25519PublicKey.from_public_bytes(
            base64.b64decode(_PUBLIC_KEY_B64)
        )
        payload = f"{machine_id}|{user}|{issued}|{expiry}".encode()
        pub_key.verify(base64.b64decode(sig_b64), payload)

        # confere se a licença é para esta máquina
        if machine_id != get_machine_id():
            return False, None, "Esta licença pertence a outra máquina."

        # confere validade
        if expiry:
            from datetime import date
            if date.today() > date.fromisoformat(expiry):
                return False, None, f"Licença expirada em {expiry}."

        info = LicenseInfo(machine_id=machine_id, user=user,
                           issued=issued, expiry=expiry)
        return True, info, ""

    except InvalidSignature:
        return False, None, "Assinatura inválida — licença adulterada ou falsa."
    except Exception as e:
        return False, None, f"Erro ao ler licença: {e}"


def import_license(src: Path) -> tuple[bool, str]:
    """
    Copia src para a pasta de dados do app e verifica.
    Retorna (sucesso, mensagem).
    """
    valid, info, err = verify_license(src)
    if not valid:
        return False, err

    dest_dir = default_license_dir()
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / _LICENSE_FILENAME
    dest.write_bytes(src.read_bytes())
    return True, f"Licença ativada para {info.user}."
