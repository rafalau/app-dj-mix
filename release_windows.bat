@echo off
setlocal enabledelayedexpansion
echo ===========================================================
echo    DJ Mix Player - Release Windows (Dropbox)
echo ===========================================================

:: -----------------------------------------------------------
::  CONFIGURACAO - preencha UMA VEZ e nunca mais mexa
::
::  WIN_URL  = link de compartilhamento do Dropbox para
::             "DJMixPlayer_Setup_latest.exe"  (termine em dl=1)
::
::  LINUX_URL = link para "DJMixPlayer_latest_amd64.deb"
::              Deixe vazio se nao tiver build Linux.
:: -----------------------------------------------------------
set "DROPBOX_DIR=D:\Dropbox\APLICATIVOS UTEIS"
set "WIN_URL=https://www.dropbox.com/scl/fi/8wxss5bg7g1drvnqu8ng7/DJMixPlayer_Setup_latest.exe?rlkey=sg9vbbo1m6lsbokmczfol5l3u&dl=1"
set "LINUX_URL="
:: -----------------------------------------------------------

:: Valida configuracao
if "%WIN_URL%"=="" (
    echo.
    echo ERRO: WIN_URL nao configurado.
    echo Edite release_windows.bat e preencha WIN_URL com o link
    echo de compartilhamento do Dropbox para DJMixPlayer_Setup_latest.exe
    echo.
    pause & exit /b 1
)

if not exist "%DROPBOX_DIR%\" (
    echo.
    echo ERRO: Pasta do Dropbox nao encontrada:
    echo %DROPBOX_DIR%
    echo.
    pause & exit /b 1
)

:: Le versao atual
for /f "delims=" %%i in ('py -3 -c "from version import APP_VERSION; print(APP_VERSION)"') do set APP_VERSION=%%i
if "%APP_VERSION%"=="" (
    echo ERRO: nao foi possivel ler APP_VERSION de version.py
    pause & exit /b 1
)
echo.
echo Versao: %APP_VERSION%

:: Changelog
echo.
set /p CHANGELOG="Changelog (Enter para 'Correcoes e melhorias gerais'): "
if "!CHANGELOG!"=="" set "CHANGELOG=Correcoes e melhorias gerais"

echo.
echo [1/5] Instalando dependencias...
py -3 -m pip install -q -r requirements.txt
if errorlevel 1 ( echo ERRO ao instalar dependencias & pause & exit /b 1 )

echo [2/5] Empacotando com PyInstaller...
py -3 -m PyInstaller djmix_windows.spec --clean --noconfirm
if errorlevel 1 ( echo ERRO no PyInstaller & pause & exit /b 1 )

if not exist "dist\DJMixPlayer\DJMixPlayer.exe" (
    echo ERRO: executavel nao gerado.
    pause & exit /b 1
)
echo     OK: dist\DJMixPlayer\DJMixPlayer.exe

echo [3/5] Gerando installer com Inno Setup...
set ISCC=
if exist "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" set "ISCC=C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
if exist "C:\Program Files\Inno Setup 6\ISCC.exe"       set "ISCC=C:\Program Files\Inno Setup 6\ISCC.exe"
if exist "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"

if "%ISCC%"=="" (
    echo ERRO: Inno Setup 6 nao encontrado.
    echo Baixe em: https://jrsoftware.org/isinfo.php
    pause & exit /b 1
)

"%ISCC%" installer\DJMixPlayer.iss
if errorlevel 1 ( echo ERRO no Inno Setup & pause & exit /b 1 )

set "EXE_SRC=dist\installer\DJMixPlayer_Setup_v%APP_VERSION%.exe"
if not exist "%EXE_SRC%" (
    echo ERRO: installer nao encontrado em %EXE_SRC%
    pause & exit /b 1
)
echo     OK: %EXE_SRC%

echo [4/5] Gerando version.json...
py -3 packaging\make_manifest.py "%WIN_URL%" "%LINUX_URL%" "%DROPBOX_DIR%\build_updates\version.json"
if errorlevel 1 ( echo ERRO ao gerar version.json & pause & exit /b 1 )

py -3 -c "import json,sys; p='dist/version.json'; d=json.load(open(p,encoding='utf-8')); d['changelog']=sys.argv[1]; json.dump(d,open(p,'w',encoding='utf-8'),ensure_ascii=False,indent=2)" "!CHANGELOG!"
if errorlevel 1 ( echo ERRO ao atualizar changelog & pause & exit /b 1 )

echo     OK: dist\version.json

echo [5/5] Copiando para Dropbox...
copy /y "%EXE_SRC%" "%DROPBOX_DIR%\DJMixPlayer_Setup_latest.exe"
if errorlevel 1 ( echo ERRO ao copiar installer para Dropbox & pause & exit /b 1 )

copy /y "dist\version.json" "%DROPBOX_DIR%\build_updates\version.json"
if errorlevel 1 ( echo ERRO ao copiar version.json para Dropbox & pause & exit /b 1 )

echo.
echo ===========================================================
echo   Release v%APP_VERSION% enviada para o Dropbox!
echo   Aguarde o check verde antes de avisar os usuarios.
echo ===========================================================
echo.
pause
