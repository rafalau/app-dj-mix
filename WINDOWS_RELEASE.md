# Como gerar e publicar uma release do Windows

Passo a passo pra buildar o `.exe` no Windows e publicar no Dropbox, deixando
o auto-update funcionando igual já está no Linux.

## 1. Pré-requisitos (uma vez só)

- **Python 3.12 (64-bit)** instalado, com `py` no PATH.
- **Inno Setup 6**: https://jrsoftware.org/isdl.php (instala em
  `C:\Program Files (x86)\Inno Setup 6\` — o `build_windows.bat` já procura
  nesse caminho).
- **Dropbox Desktop** instalado e logado na mesma conta, com a pasta
  **"APLICATIVOS UTEIS"** sincronizada (aparece em
  `C:\Users\<seu_usuario>\Dropbox\APLICATIVOS UTEIS\`).
- O repositório clonado (`git clone git@github.com:rafalau/app-dj-mix.git`)
  ou, se já clonado, atualizado.

## 2. Atualizar o código

Sempre puxar antes de buildar, pra pegar a versão certa (o número da versão
mora em `version.py` e é definido do lado do Linux/Claude a cada release):

```
git pull origin main
```

## 3. Buildar

Na raiz do projeto:

```
build_windows.bat
```

Isso instala as dependências, empacota com PyInstaller e compila o instalador
com o Inno Setup. O resultado fica em:

```
dist\installer\DJMixPlayer_Setup_v<versão>.exe
```

## 4. Subir pro Dropbox

1. Copia esse `.exe` pra pasta sincronizada:
   `C:\Users\<seu_usuario>\Dropbox\APLICATIVOS UTEIS\`
2. Espera o ícone de sincronização (check verde) confirmar que terminou de
   subir.
3. Clica com o botão direito no arquivo → **Dropbox → Copiar link**
   (ou "Share" → "Copy link", dependendo da versão do cliente).
4. Confere a permissão do link: precisa estar como **"Qualquer pessoa com o
   link pode visualizar"** — não "editar" e sem senha.

## 5. Calcular o checksum

No PowerShell, dentro da pasta do arquivo:

```powershell
Get-FileHash ".\DJMixPlayer_Setup_v<versão>.exe" -Algorithm SHA256
```

Copia o hash (`Hash` na saída).

## 6. Me manda 3 coisas

Volta aqui no chat e me passa:

1. O **link** copiado no passo 4 (pode deixar com `?dl=0`, eu ajusto).
2. O **sha256** calculado no passo 5.
3. A **versão** do build (aparece no nome do arquivo).

Eu atualizo o `version.json` do manifest (o mesmo que já está publicado pro
Linux) com a entrada `"windows"` certa, e confirmo que ficou tudo
sincronizado. Não precisa mexer no `version.json` você mesmo — ele tem uma
particularidade (o link do Dropbox muda se for editado do jeito errado) que
já resolvi do lado de cá.

## Não precisa fazer

- Não precisa gerar o `version.json` — eu cuido disso.
- Não precisa subir nada pro GitHub (não usamos mais Releases lá).
- Não precisa mexer no número de versão em `version.py`/`installer\DJMixPlayer.iss`
  — isso é decidido junto com a release do Linux antes de você buildar.


## Build do executável portátil (arquivo único)

Na raiz do projeto, com Python 3.12 x64, Git e Inno Setup 6 instalados:

1. Instale as dependências com `py -3.12 -m pip install -r requirements.txt`.
2. Gere o executável com `py -3.12 -m PyInstaller --noconfirm djmix_portable.spec`
   (sai em `dist\DJMixPlayer.exe`, com o Python já incluído — abre com dois cliques).
3. Opcional: compile `installer\DJMixPlayer-portable.iss` no Inno Setup para gerar
   um instalador desse executável em `dist\installer\`.
