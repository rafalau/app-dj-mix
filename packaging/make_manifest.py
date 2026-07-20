#!/usr/bin/env python3
"""
Gera dist/version.json (manifest do auto-update) a partir dos artefatos já
buildados em dist/. Calcula o sha256 de cada um pra checagem de integridade
no cliente.

Uso:
    python3 packaging/make_manifest.py <url_windows?dl=1> [url_linux?dl=1] [manifest_existente.json]

As URLs são os links de compartilhamento do Dropbox (terminando em ?dl=1) dos
arquivos .exe e .deb já enviados pra pasta compartilhada.

Se um manifest_existente.json for informado (ex: o version.json já publicado
no Dropbox), seus campos são usados como base — assim um release feito só no
Windows não apaga a entrada "linux" já publicada, e vice-versa.
"""
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from version import APP_VERSION


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def find_one(pattern: str) -> Path | None:
    matches = sorted(Path('dist').glob(pattern))
    return matches[-1] if matches else None


def main():
    if len(sys.argv) < 2:
        print(f"Uso: {sys.argv[0]} <url_windows?dl=1> [url_linux?dl=1]")
        sys.exit(1)
    win_url = sys.argv[1]
    linux_url = sys.argv[2] if len(sys.argv) >= 3 else ""
    base_path = Path(sys.argv[3]) if len(sys.argv) >= 4 else None

    win_installer = find_one(f"installer/DJMixPlayer_Setup_v{APP_VERSION}.exe")
    deb_pkg = find_one("DJMixPlayer_latest_amd64.deb")

    manifest = {}
    if base_path and base_path.exists():
        manifest = json.loads(base_path.read_text(encoding='utf-8'))

    manifest["version"] = APP_VERSION
    manifest.setdefault("changelog", "")

    if win_installer:
        manifest["windows"] = {"url": win_url, "sha256": sha256_of(win_installer)}
    else:
        print(f"AVISO: instalador Windows não encontrado (dist/installer/DJMixPlayer_Setup_v{APP_VERSION}.exe)")
    if linux_url and deb_pkg:
        manifest["linux"] = {"url": linux_url, "sha256": sha256_of(deb_pkg)}
    elif linux_url and not deb_pkg:
        print("AVISO: pacote .deb não encontrado (dist/DJMixPlayer_latest_amd64.deb) — entrada Linux omitida")

    out = Path("dist/version.json")
    out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f"Gerado: {out}")
    print("Edite o campo 'changelog' e suba esse version.json + os instaladores pro Dropbox.")


if __name__ == '__main__':
    main()
