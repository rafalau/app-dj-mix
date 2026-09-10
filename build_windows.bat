@echo off
setlocal
echo === DJ Mix Player — Build Windows ===

:: ── 1. Instala dependencias ──────────────────────────────────────────────────
echo [1/4] Instalando dependencias...
py -3 -m pip install -q -r requirements.txt
if errorlevel 1 ( echo ERRO ao instalar dependencias & pause & exit /b 1 )

:: ── 2. PyInstaller ───────────────────────────────────────────────────────────
echo [2/4] Empacotando com PyInstaller...
py -3 -m PyInstaller djmix_windows.spec --clean --noconfirm
if errorlevel 1 ( echo ERRO no PyInstaller & pause & exit /b 1 )

if not exist "dist\DJMixPlayer\DJMixPlayer.exe" (
    echo ERRO: executavel nao gerado.
    pause & exit /b 1
)
echo     OK: dist\DJMixPlayer\DJMixPlayer.exe

:: ── 3. Inno Setup ────────────────────────────────────────────────────────────
echo [3/4] Gerando installer...

set ISCC=
if exist "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" set ISCC="C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
if exist "C:\Program Files\Inno Setup 6\ISCC.exe"       set ISCC="C:\Program Files\Inno Setup 6\ISCC.exe"
if exist "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" set ISCC="%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"

if "%ISCC%"=="" (
    echo AVISO: Inno Setup nao encontrado.
    echo        Baixe em: https://jrsoftware.org/isinfo.php
    echo        Depois rode: ISCC installer\DJMixPlayer.iss
    echo.
    echo Build concluido sem installer. Executavel em: dist\DJMixPlayer\
    goto :done
)

%ISCC% installer\DJMixPlayer.iss
if errorlevel 1 ( echo ERRO no Inno Setup & pause & exit /b 1 )

:: ── 4. Manifest de atualizacao ───────────────────────────────────────────────
echo [4/4] Instalador pronto em dist\installer\
echo.
echo Proximo passo (manual):
echo   1. Suba dist\installer\DJMixPlayer_Setup_v*.exe para a pasta compartilhada do Dropbox
echo   2. Pegue o link de compartilhamento (troque ?dl=0 por ?dl=1 no final)
echo   3. Rode: py -3 packaging\make_manifest.py "<url_windows?dl=1>" "<url_linux?dl=1>"
echo   4. Suba o dist\version.json gerado para o Dropbox (mesmo link do version.py)

:done
echo.
echo === Pronto! ===
pause
