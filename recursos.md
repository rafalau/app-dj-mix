# DJ Mix Player — Recursos

## Organização

- 8 abas, cada uma com o layout de grade que você escolher: `2×1`, `3×1`, `4×1`, `2×2`, `3×2`, `4×2`, `3×3` ou `4×3` (clique direito na aba pra trocar).
- Várias playlists por aba, cada uma com nome próprio (renomeável).
- Abre rápido mesmo com milhares de músicas na biblioteca.
- Tudo fica salvo automaticamente — não precisa clicar em "salvar".

## Playlists

- Arrastar e soltar músicas ou pastas inteiras direto do computador pra dentro de uma playlist.
- Arrastar uma música de uma playlist pra outra **move** ela; segurando **Ctrl** enquanto solta, **copia** (fica nas duas playlists).
- **Ctrl + duplo clique** numa música manda ela direto pra pré-escuta, sem precisar tocar na saída principal antes.
- Importar pastas grandes com barra de progresso, sem travar o app.
- Buscar dentro de uma playlist (só digitar) ou em todas de uma vez (`Ctrl+F`), com opção de tocar, mandar pra outra playlist, ou pra um slot de sonoplastia/Play Deck direto do resultado.
- Reordenar músicas: mover pro topo, subir, descer, mandar pro fim.
- Ordenar A→Z, Z→A, ou embaralhar.
- Renomear uma música só na exibição (sem mexer no arquivo) e restaurar o nome original quando quiser.
- Mandar uma música pra outra playlist (move) ou copiar pra outra (fica nas duas) — mesmo efeito do arrastar, só que pelo menu de clique direito.
- Marca automaticamente as músicas que já tocaram, com opção de resetar esse histórico por playlist ou tudo de uma vez.
- Mostra quantas músicas tem em cada playlist e quantos CUE points cada faixa já tem.

### Formatos aceitos
`.mp3` `.wav` `.flac` `.ogg` `.aac` `.m4a` `.wma` `.opus` `.mp2` `.mp4`

## Tocar música

- Saída principal e pré-escuta (fone) em dispositivos de áudio separados, alternáveis com `Ctrl+P`.
- Play/pause, stop, avançar/retroceder, controle de volume, barra de progresso.
- VU meter (medidor de volume) esquerdo/direito com peak hold.

## CUE points

- 6 pontos de CUE por música, com waveform pra marcar visualmente onde cada um fica.
- Fade-in opcional em cada CUE.
- Botões `F1–F6` pra disparar ou definir os CUE points, tanto tocando normal quanto na janela de CUE.
- Escolher qual CUE (ou o início da música) vai ser o ponto de partida padrão daquela faixa.

## Sonoplastia (efeitos rápidos)

- 50 espaços pra efeitos sonoros, divididos em 5 páginas (A a E) de 10 cada.
- Teclas `0` a `9` disparam o efeito da página que estiver ativa.
- Dá pra cortar o início/fim do efeito e aplicar fade-in/fade-out, pra ele soar redondo.
- Controle de volume dos efeitos e de quanto a música principal abaixa quando um efeito toca.

## Play Deck

- Um painel à parte com 128 espaços (duas grades de 8×8) pra músicas ou efeitos de disparo rápido.
- Pode ficar encaixado como mais uma aba ou "solto" numa janela flutuante em cima de tudo.
- Arrasta a música pra um quadrado e clica pra tocar; um botão STOP para tudo de uma vez.

## Temas

6 opções de cores pro app: Dark Blue, Dark Green, Dark Orange, Dark Purple, Contraste e Light (claro). Troca em Configurações, aplica depois de reiniciar.

## Configurações

- Escolher o dispositivo de saída e o de pré-escuta.
- Escolher a pasta padrão de músicas.
- Exportar tudo (playlists, CUE points, sonoplastia, Play Deck, histórico) num arquivo de backup, e importar de volta em outro computador.
- Resetar todas as configurações, se quiser começar do zero.
- Verificar se tem atualização nova a qualquer momento.

## Atualização

- O próprio app avisa quando sai uma versão nova, sem precisar ficar checando o site.

## Atalhos de teclado

**Tocando na saída principal**
| Tecla | Ação |
|---|---|
| Enter / duplo clique | Tocar a música selecionada |
| Espaço | Play / Pause |
| ← → | Voltar / avançar 2s |
| F1–F6 | Disparar CUE 1–6 |
| Ctrl+F | Buscar música |

**Pré-escuta (fone)**
| Tecla | Ação |
|---|---|
| Ctrl+P | Alternar entre saída e pré-escuta |
| Ctrl+Enter / Ctrl+duplo clique | Pré-escutar a música |
| Ctrl+Espaço | Play / Pause da pré-escuta |
| Ctrl+← Ctrl+→ | Voltar / avançar 2s |

**Janela de CUE**
| Tecla | Ação |
|---|---|
| Espaço | Play / Pause |
| ← → | Voltar / avançar 2s |
| F1–F6 | Definir ou ir para o CUE 1–6 |

**Navegação**
| Tecla | Ação |
|---|---|
| Ctrl+1 – Ctrl+9 | Focar playlist 1 a 9 |
| Ctrl+Alt+0/1/2 | Focar playlist 10/11/12 |
| ↑ ↓ | Navegar na lista de músicas |
| Digitar | Filtrar a playlist ativa |
| Alt+1 – Alt+8 | Trocar de aba |
| Clique direito na aba | Escolher o layout da aba |
| 0–9 | Tocar o efeito da página ativa da sonoplastia |

## Onde rodar

- Windows: instalador único, atualiza sozinho quando você roda uma versão nova.
- Linux (Debian/Ubuntu): pacote `.deb`, com script de atualização que troca a versão antiga pela nova.
