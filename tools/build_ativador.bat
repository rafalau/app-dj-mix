@echo off
echo === Buildando Gerador de Licencas ===
py -3 -m pip install -q cryptography pyinstaller
py -3 -m PyInstaller --onefile --windowed --name "GeradordeLicencas" ^
    --hidden-import cryptography.hazmat.primitives.asymmetric.ed25519 ^
    --hidden-import cryptography.hazmat.primitives.serialization ^
    --hidden-import cryptography.exceptions ^
    tools\gerador_licenca.pyw
echo.
echo Pronto: dist\GeradordeLicencas.exe
pause
