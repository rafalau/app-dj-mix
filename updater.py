"""
Verificador e instalador de atualizações via manifest JSON (hospedado no Dropbox).
Download e instalação rodam em thread separada para não travar a UI.
"""
import hashlib
import json
import os
import shlex
import subprocess
import sys
import threading
import urllib.request

from version import APP_VERSION, APP_NAME, UPDATE_MANIFEST_URL


def _parse_ver(v: str) -> tuple:
    try:
        return tuple(int(x) for x in v.lstrip("v").split("."))
    except Exception:
        return (0,)


def _fetch_manifest() -> dict | None:
    try:
        req = urllib.request.Request(
            UPDATE_MANIFEST_URL,
            headers={"User-Agent": f"{APP_NAME}/{APP_VERSION}"},
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            return json.loads(resp.read().decode())
    except Exception:
        return None


def _platform_key() -> str | None:
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform.startswith("linux"):
        return "linux"
    return None


def check_for_update(on_update_found, on_no_update=None):
    """
    Chama on_update_found(version, url, sha256, changelog) se houver versão nova
    para a plataforma atual. Executa em thread background — callbacks devem
    usar signal/slot (Qt) para thread-safety.
    """
    def _run():
        data = _fetch_manifest()
        if not data:
            return
        version = str(data.get("version", "")).lstrip("v")
        is_newer = bool(version) and _parse_ver(version) > _parse_ver(APP_VERSION)
        if not is_newer:
            if on_no_update:
                on_no_update()
            return
        plat = _platform_key()
        info = data.get(plat) if plat else None
        if not info or not info.get("url"):
            if on_no_update:
                on_no_update()
            return
        on_update_found(version, info["url"], info.get("sha256", ""), data.get("changelog", ""))

    threading.Thread(target=_run, daemon=True).start()


def download_update(url: str, dest_path: str, sha256: str, on_progress=None) -> None:
    """
    Baixa o instalador/pacote para dest_path, chamando on_progress(baixado, total)
    a cada bloco lido. Levanta exceção se o download falhar ou o checksum não bater.
    Deve ser chamado em thread background.
    """
    req = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME}/{APP_VERSION}"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        total = int(resp.headers.get("Content-Length", 0))
        downloaded = 0
        hasher = hashlib.sha256()
        with open(dest_path, "wb") as f:
            while True:
                chunk = resp.read(262144)
                if not chunk:
                    break
                f.write(chunk)
                hasher.update(chunk)
                downloaded += len(chunk)
                if on_progress:
                    on_progress(downloaded, total)

    if sha256 and hasher.hexdigest().lower() != sha256.lower():
        os.remove(dest_path)
        raise ValueError("Checksum não confere — arquivo baixado corrompido ou inválido.")


def install_windows(installer_path: str) -> None:
    """
    Dispara o instalador Inno Setup em modo silencioso, desanexado do processo atual.
    O instalador fecha o app (CloseApplications) e reabre (RestartApplications)
    depois de substituir os arquivos.
    """

    DETACHED_PROCESS = 0x00000008
    CREATE_NEW_PROCESS_GROUP = 0x00000200
    subprocess.Popen(
        [installer_path, "/SILENT", "/SUPPRESSMSGBOXES",
         "/CLOSEAPPLICATIONS", "/RESTARTAPPLICATIONS", "/NORESTART", "/TASKS=desktopicon"],
        creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
        close_fds=True,
    )


def install_linux(deb_path: str) -> bool:
    """
    Instala o .deb via pkexec (prompt gráfico de senha). Retorna True se ok.
    Bloqueia até o usuário responder ao prompt — chamar em thread background.
    """
    result = subprocess.run(["pkexec", "dpkg", "-i", deb_path], capture_output=True, text=True)
    return result.returncode == 0


def relaunch_linux() -> None:
    """
    Aguarda o processo atual encerrar de vez (libera dispositivos de áudio)
    e só então reabre o executável (já substituído pelo dpkg) num processo novo.
    """
    pid = os.getpid()
    exe = shlex.quote(sys.executable)
    subprocess.Popen(
        ["/bin/sh", "-c", f"while kill -0 {pid} 2>/dev/null; do sleep 0.2; done; exec {exe}"],
        start_new_session=True,
    )
