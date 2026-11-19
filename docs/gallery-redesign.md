# Galeria v2 — briefing para implementação

Estado atual: `pipeline/gallery.py` (servidor stdlib em http://localhost:8765, página HTML
embutida na string `PAGE`). Funciona: player 9:16, copiar título/descrição/hashtags/tudo,
links de produto Shopee/ML, marcar publicado (`output/<id>/published.json`), busca.
Pedido do usuário (2026-11-19): **apagar pela interface** + interface **bem pensada,
bonita, fora do convencional e muito útil**. Usar a skill `frontend-design` ao codar.

## 1. Requisitos funcionais

### Apagar (novo)
- **Apagar um corte**: move o mp4 para `output/.lixeira/<id>/` e remove a entrada de
  `output/<id>/results.json` (guardar a entrada removida junto, para restaurar).
- **Apagar um vídeo de origem inteiro**: move `output/<id>/` para a lixeira. Opção
  extra (checkbox, desmarcada): "apagar também os arquivos de trabalho" → `work/<id>/`
  (source.mp4 ~650 MB + transcrição; liberar disco). Isso **não** vai para a lixeira:
  deixar claro no texto que é definitivo e mostrar o tamanho que será liberado.
- **Lixeira com restaurar** (nada é apagado de vez sem passar por ela, exceto work/);
  botão "Esvaziar lixeira" com confirmação mostrando quantos arquivos/MB.
- Desfazer imediato: toast "Corte apagado · Desfazer" por ~6 s.
- Endpoints novos: `POST /api/delete {source, clip?}`, `POST /api/restore {...}`,
  `GET /api/trash`, `POST /api/trash/empty`, `POST /api/delete-work {source}`.
  Validar caminhos (só dentro de `output/` e `work/`; hoje `_video` e `/api/published`
  já fazem isso — manter o padrão `resolve()` + checagem de parent).
- Limpar a sobra de teste `jNQXAC9IVRw` ("Me at the zoo") servirá de primeiro teste.

### Utilidade (o que o usuário faz de verdade)
Fluxo real de publicação de um Short, em ordem — a interface deve guiar isso:
1. assistir e aprovar (ou apagar)
2. baixar o mp4
3. colar título no YouTube
4. colar descrição (já com hashtags e crédito da música)
5. marcar produtos no YouTube Shopping (termos de busca Shopee/ML)
6. marcar como publicado
- **Estados por corte**: a revisar → aprovado → publicado (hoje só existe publicado;
  guardar em `output/<id>/status.json` substituindo/migrando `published.json`).
- **Atalhos de teclado**: J/K anterior/próximo, espaço play/pause, T copiar título,
  D copiar descrição, B baixar, P publicado, Delete apagar (com confirmação), / buscar.
  Mostrar um mapa de atalhos com `?`.
- Contadores úteis no topo: quantos a revisar / prontos para publicar / publicados.
- Avisos práticos no card: crédito da música presente na descrição? título ≤ 60
  caracteres? (contador de caracteres no título) — o YouTube corta acima disso.
- Permissão do canal de origem (vem de `discover.json` → `permission`): mostrar
  "permissão não confirmada" quando `?` — lembrar antes de publicar.

## 2. Direção de design (plano revisado — ver regras da skill frontend-design)

**Conceito: mesa de luz de montagem (ilha de edição).** O assunto é corte de vídeo; o
vocabulário visual vem do ofício de montador — negativo de filme com perfurações, mesa
de luz, marcações de lápis dermatográfico (grease pencil) que editores fazem no filme
para indicar corte/aprovação. Nada de grid de cards SaaS.

- **Paleta** (evitar os clichês: creme+terracota, preto+verde-ácido):
  - Mesa de luz `#E6ECF1` (fundo frio, luz azulada de lightbox)
  - Película `#1C2026` (tira de filme, áreas de vídeo)
  - Perfuração/aço `#8C96A1` (texto secundário, bordas)
  - Lápis vermelho `#C42A2F` (marcação: apagar, atenção, foco atual)
  - Fita de aprovado `#2F7D5B` (aprovado/publicado)
  - Papel de anotação `#FBFCFD` (painel da ficha)
- **Tipografia**: `Archivo` em largura condensada (slate/claquete) para títulos e
  números de tempo; `Atkinson Hyperlegible` para texto corrido (descrições longas,
  leitura rápida). Sem caixa-alta em labels, sem monoespaçada decorativa.
- **Layout** (desktop):
  ```
  ┌──────────┬────────────────────┬─────────────────────┐
  │ tira de  │                    │ ficha de publicação │
  │ filme    │   player 9:16      │ 1 Título  [copiar]  │
  │ vertical │   grande, central  │ 2 Descrição[copiar] │
  │ (fila de │   sobre "película" │ 3 Produtos  [links] │
  │ cortes,  │                    │ 4 Publicado [marcar]│
  │ perfura- │   barra de estado: │                     │
  │ ções)    │   revisar/aprov./  │ (passos numerados:  │
  │          │   publicado        │  é sequência real)  │
  └──────────┴────────────────────┴─────────────────────┘
  ```
  - Esquerda: fila de cortes como uma **tira de negativo vertical** com perfurações,
    agrupada por vídeo de origem; corte atual marcado com "X"/círculo de lápis vermelho.
    Estado de cada frame mostrado como marca de lápis (risco = apagar, ✓ fita verde =
    publicado).
  - Centro: um corte por vez, grande (foco em revisar, não em navegar grid).
  - Direita: a ficha segue a ordem real de publicação (numeração justificada por ser
    sequência). Texto alinhado à esquerda.
  - Mobile: tira vira faixa horizontal no topo; ficha abaixo do player.
- **Ousadia em um lugar só**: a tira de filme com marcações de lápis. Resto quieto.
- **Movimento**: só como resposta — avançar na tira desliza o filme; marcar publicado
  "cola" a fita verde. Respeitar `prefers-reduced-motion`.
- **Microcopy** em PT-BR, voz ativa, mesmo verbo do botão ao toast
  ("Apagar corte" → "Corte apagado"), erros dizem o que houve e como resolver.

## 3. Restrições técnicas
- Manter stdlib (sem dependências novas no servidor); fontes via Google Fonts.
- Considerar mover o HTML da string `PAGE` para `pipeline/gallery/index.html` +
  servir estático (mais fácil de editar).
- Testar com Playwright (plugin disponível): screenshot desktop + 390 px, console sem
  erros, atalhos, apagar → restaurar.
- Range requests do vídeo já funcionam — não quebrar.
