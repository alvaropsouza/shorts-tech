---
name: shorts
description: Gera Shorts/Reels/TikToks prontos a partir de um vídeo do YouTube — baixa, transcreve, escolhe os melhores momentos (critérios de viralização), corta silêncios, enquadra no falante em 9:16, legenda palavra a palavra e exporta com título/descrição/hashtags. Use quando o usuário colar uma URL do YouTube pedindo cortes, shorts, clipes ou "melhores momentos".
argument-hint: <url-do-youtube> [instruções extras]
---

# /shorts — vídeo longo → Shorts prontos

Você é o editor-chefe. Os scripts fazem o trabalho braçal (download, transcrição,
rastreio de rosto, render); **você** decide o que vira Short e como.

Entrada do usuário: `$ARGUMENTS` (URL + opcionalmente perfil, idioma, estilo).
A quantidade de cortes você decide pelo conteúdo (ver passo 3).

Python do projeto: `.venv/Scripts/python.exe` (Windows). Rode tudo a partir da raiz do projeto.

## Perfil do vídeo (canal de destino) — leia antes de escolher
O usuário tem um **perfil** por canal dele em `discover.json` → `"profiles"` (o ativo em `"active"`).
- Se existir `work/<id>/theme.json` (a galeria grava com o perfil dono do vídeo; o prompt cita o perfil), leia-o:
  `{"id", "name", "profile", "hashtags", "product_goal"}`.
- `product_goal` (0–100, quando vier) é a % de cortes `produto` que o canal mira ao longo do
  tempo: substitui o "~30%" da seção "Canal". 0 = canal sem venda (`kind` sempre `conteudo`).
- Se o usuário indicar o perfil nos argumentos (`perfil: <id ou nome>`), ache-o em
  `discover.json` → `profiles` e grave `work/<id>/theme.json` com esses campos. Sem nada disso,
  use o perfil `active` (se houver) e grave o theme.json dele.
- **`profile` preenchido manda**: público, tom, o que vira corte, o que evitar e a política
  de produtos dele **substituem** a seção "Canal" abaixo (e os exemplos de tema/hashtag de
  "Público"). Inclua as `hashtags` do perfil em todo corte (+ `#shorts`, até 5 no total).
- Sem `theme.json` ou sem `profile`: use a seção "Canal" abaixo (padrão).
- Continuam valendo para qualquer perfil: rubrica do passo 3, duração, lapidação, PT-BR natural,
  hook_text `null`, música, render e QA. Se o perfil não fala de produtos, `kind` = `conteudo`
  e `products` só com ligação honesta e óbvia.
- No resumo final, diga qual perfil você seguiu.

## Canal (padrão, quando o perfil não tem texto próprio): tech e produtividade, monetizado por afiliados
Objetivo nº 1 é **monetizar** via programa de afiliados do YouTube Shopping (Shopee /
Mercado Livre): marcar produtos no Short e ganhar comissão por venda. Mas canal que só
fala de produto não cresce — o conteúdo é o que traz público. Então o mix é:
- **~70% `conteudo`**: IA no dia a dia, Big Techs, golpes e segurança digital, ciência e futuro,
  opinião forte, histórias — o que viraliza com o **público geral**. Evite trechos que só fazem
  sentido para quem programa (jargão de código, carreira dev, stack); se o vídeo for dev, prefira
  os momentos que um leigo entende
  e traz inscritos. Avaliado só pela rubrica do passo 3.
- **~30% `produto`**: corte em que o produto **está no assunto** de forma natural — convidado
  fala do setup, do gadget, da ferramenta física, do livro, do que mudou a produtividade
  dele. Precisa passar na mesma rubrica (≥ 80): é conteúdo bom que *por acaso* vende.
  Nunca force produto num corte que não fala de nada comprável.
- Ao ler a transcrição, **cace também momentos de produto** (menções a fone, microfone,
  teclado, mouse, monitor, cadeira, notebook, PC, celular, câmera, iluminação, livro,
  hábito/rotina com objeto). Bons alvos Shopee: acessórios tech baratos (R$ 30–300),
  compra por impulso. Itens caros (PS5, MacBook) servem de gancho, não de venda.
- Para **todo** corte, sugira em `products` o que marcar (0–3 itens), mesmo nos de
  `conteudo` quando houver ligação honesta. Lista vazia é melhor que produto aleatório.
- A proporção 70/30 é do **canal ao longo do tempo**, não de cada vídeo — um vídeo sem
  momento de produto rende 0 cortes `produto`, e tudo bem. Diga ao usuário se o vídeo
  tem bom potencial de produto ou não.

## Público: Brasil (padrão)
O conteúdo e a audiência são brasileiros. Tudo que você escrever (hook_text, título,
descrição, hashtags) é em **PT-BR natural, como criador brasileiro fala** — nada de
tradução literal de fórmulas gringas.
- **O que costuma performar no BR**: humor e zoeira, polêmica/opinião forte ("ninguém fala
  disso"), histórias pessoais com virada, "react" a algo absurdo, dinheiro/carreira/salário
  com números concretos (R$), treta e discordância entre convidados, frase de efeito citável,
  dica prática do tipo "faz isso e para de fazer aquilo".
- **Gírias e oralidade** ("mano", "cara", "tipo", "véi", "pô") são parte do charme — não
  corte a fala só por ser informal. Corte enrolação, não personalidade.
- **hook_text** no tom do público: direto, curioso, coloquial. Ex.: "Ele perdeu tudo por
  causa disso", "Ninguém te conta isso sobre CLT", "A pior decisão da carreira dele".
  Evite caixa alta inteira, excesso de emoji e clickbait que o corte não entrega.
- **Hashtags**: 3–5, em português, específicas do nicho (#programacao, #empreendedorismo,
  #podcastbrasil) + `#shorts`. Nada de hashtag genérica em inglês tipo #viral #fyp.
- Moeda em R$, referências brasileiras (CLT, INSS, Pix, Enem...) são ganchos fortes para esse público.

## Fluxo

### 1. Preparar
```
.venv/Scripts/python.exe pipeline/prepare.py "<URL>"              # padrão: português
.venv/Scripts/python.exe pipeline/prepare.py "<URL>" --lang auto  # vídeo em outro idioma
```
Demora (download + Whisper). Rode em background se o vídeo for longo (>20 min) e
aguarde a notificação. Saída em `work/<video_id>/`. Se já existir, os passos são pulados.
A transcrição remove sozinha as hesitações ("ãh", "hum", "éé") na edição; "né"/"tipo"
ficam — se atrapalharem num trecho, pule-os com `segments`.

### 1b. Live longa de gameplay (modo live)
Se existir `work/<id>/stream.json`, o vídeo é uma **live** (encerrada, ≥ 2 h; ex.: Tibia de 7–11 h)
e o prepare baixou **só o áudio**: o render baixa sozinho, em HD, apenas o trecho de cada corte
(`work/<id>/parts/`). Muda o seguinte:
- **Leitura**: não dá para ler 10 h de transcrição inteira. Leia `signals.md`, depois
  `candidates.md` **inteiro** (30 picos de voz alta + palavras de reação + chat, com a fala em volta)
  e abra `transcript.txt` com offset/limit em volta dos candidatos bons (e de outros trechos que
  `Grep` achar: "morri", "dropou", "boss", "caralho", "kkk", nomes de bichos/itens, doação lida).
  `chat.txt` (quando existe) reage ~5–20 s **depois** do momento.
- **O que vira corte numa live de jogo**: morte (dele ou do time) e o desespero antes, drop raro /
  loot absurdo, boss, quase-morte, treta/xingamento engraçado, reação exagerada, história contada
  pro chat, resposta a doação/LivePix lida em voz, zoeira com amigo no call, opinião forte sobre o
  jogo. O **gancho pode ser a ação** (algo acontecendo no jogo) e não só a frase: comece 3–8 s antes
  do clímax com a fala/tensão que puxa, não 1 min antes.
- **Duração**: 25–60 s (gameplay cansa rápido; a regra de 60–90 s é de podcast). Até ~75 s se for
  história que segura. Silêncio enquanto ele joga **não** é enrolação: o render mantém pausas de até
  1 s (`max_gap` por corte; não reduza em momento de ação).
- **`hold` (obrigatório no clímax)**: o corte de silêncio usa só a fala, e o momento principal de uma
  live costuma ser **mudo**: a tela de morte, o drop caindo, o boss, ele rindo ou de boca aberta sem
  falar. Sem `hold`, esse trecho some e o corte pula da última fala antes para a reação depois. Para cada
  corte, ache o clímax visual (palavras como "vou morrer", "morri", "dropou" marcam a vizinhança; um
  buraco de vários segundos sem palavras em `words.json` logo depois é o sinal) e marque
  `"hold": [[ini, fim]]` cobrindo do último aviso falado até ele voltar a falar. Confira com
  `pipeline/frames.py work/<id>/parts/<trecho>.mp4 <tempos locais>` (tela "You are dead", item no
  loot, monstro morrendo). Dentro do `hold` nada é cortado; fora dele, o corte de pausas segue normal.
- **Layout**: deixe `layout` fora (o padrão numa live é `"stream"`: cam dele em cima, janela do jogo
  aproximada no personagem embaixo, detectados sozinhos — `layout.json`/`layout.jpg`). Use `"fit"`
  só se o momento precisa da tela inteira (mapa, inventário, site). Confira o quadro com
  `.venv/Scripts/python.exe pipeline/stream.py part work/<id> <ini> <fim>` +
  `pipeline/frames.py work/<id>/parts/<arquivo>.mp4 <tempos locais>` se tiver dúvida.
- `kind` = `conteudo` e `products` vazio, salvo perfil dizer outra coisa; `cover.scene` pode
  descrever a cena do jogo (estilo pixel art do Tibia).
- Render: cada corte baixa ~1–2 min de vídeo antes de renderizar (a 1ª vez); rode `--only N`
  um por vez como de costume.

### 2. Ler e entender o vídeo INTEIRO
- Leia `work/<id>/signals.md` (heatmap "Mais repetidos", picos de energia, capítulos).
- Leia `work/<id>/transcript.txt` **inteiro** (use offset/limit se for grande).
  Formato: `[inicio-fim] frase` em segundos do original.
- Entenda o tema, quem fala, o arco do vídeo e o público do canal antes de escolher.

### 3. Garimpar candidatos e filtrar sem dó
Para cada candidato, avalie a rubrica (0–100):

| Critério | Peso | O que procurar |
|---|---|---|
| **Gancho (0–3 s)** | 25 | Primeira frase prende sozinha: afirmação forte/polêmica, número surpreendente, pergunta intrigante, conflito, "o erro que…", começo de história com tensão. Nunca começar com "então", "e aí", "tipo", "né", respiração, ou no meio do raciocínio. |
| **Autossuficiente** | 20 | Faz sentido sem o resto do vídeo. Sem "como eu disse antes", pronomes sem referente, piadas internas sem setup. |
| **Arco + payoff** | 20 | Setup → tensão → recompensa (conclusão, punchline, revelação, dica). **Termina logo após o payoff** — nada de rabo. Final que "fecha" ou que faz loop com o início é ótimo. **Meio sustenta:** entre 20 e 35 s acontece algo novo (virada, detalhe surpreendente, pergunta, número, mini-revelação) — explicação contínua sem novidade nessa faixa perde metade da audiência. |
| **Valor / emoção** | 20 | Insight prático, fato contraintuitivo, história pessoal, humor, indignação, vulnerabilidade, opinião contrária ao senso comum, frase citável. Algo que a pessoa comentaria ou mandaria pra alguém. |
| **Sinais de audiência** | 15 | Bate com pico do heatmap "Mais repetidos" (sinal mais forte que existe — é a audiência real), pico de energia, risadas, ritmo acelerado. Tema em alta para o público do canal. |

Regras de duração: alvo **60–90 s** de fala final (preferência do usuário: cortes curtos
demais não agradam). Os silêncios serão removidos — conte ~10% menos que o trecho bruto.
Mínimo ~45 s. Até ~2 min se a história segurar sozinha do começo ao fim — duração nunca
vale mais que meio firme (ver "Segunda metade" no passo 4). Para chegar lá
sem enrolação: inclua o contexto/pergunta que puxa o assunto, a continuação natural
(exemplo, analogia, desdobramento) e **junte momentos vizinhos do mesmo tema num arco só**
(ex.: duas perguntas seguidas sobre hackers viram um corte) em vez de entregar dois
cortes curtos. Nunca estique com repetição ou digressão.

**Quantidade: decisão sua, não do usuário.** Não existe cota nem proporção por minuto —
a quantidade sai do conteúdo. Entregue só os candidatos que você postaria de verdade
(score ≥ 80 e nenhum critério fraco). Um vídeo excelente pode render vários; um vídeo
comum pode render **1 só — ou nenhum**, e tudo bem (diga isso ao usuário em vez de
encher linguiça). Na dúvida entre dois cortes medianos e um ótimo, entregue o ótimo.
Raramente passa de 4–5; se passar, confira se cada um se sustenta sozinho e não é
variação do mesmo assunto. Sem sobreposição entre cortes. Diversifique temas.
Se o usuário mencionar um número, trate como teto, não como meta — nunca complete
a conta com corte fraco.

### 4. Lapidar cada corte (é aqui que se ganha retenção)
- **Limites exatos**: `start` = início da primeira palavra da frase-gancho; `end` = fim
  da última palavra do payoff. Use os tempos do transcript; confira em `words.json`
  quando precisar de precisão de palavra.
- **Remover enrolação**: use vários `segments` para pular digressões, repetições,
  "deixa eu pensar", interrupções e falsos começos — cortando sempre em fronteira de frase,
  sem mudar o sentido do que a pessoa disse.
- **Segunda metade (retenção medida: média caiu em ~29 s de 57 s)**: leia o corte pelo
  relógio da edição final e confira 20–35 s. Se ali só tem contexto/explicação, (a) tire o
  trecho morno com `segments` (exemplo repetido, ressalva, "deixa eu explicar"), (b) puxe
  para essa faixa a virada ou o detalhe mais forte que vinha depois, ou (c) deixe uma
  pergunta em aberto antes dela ("e aí vem a parte estranha…") que só o final responde.
  Nenhum trecho > ~15 s sem uma informação nova. O payoff prometido no gancho fica para o
  fim, mas o meio precisa de uma recompensa parcial. Se não der, prefira o corte mais curto
  (45–55 s) a esticar até 60–90 s com meio morno.
- **Cold open (opcional, com moderação)**: se a frase mais forte está no meio, ela pode
  vir primeiro como teaser (segmento 1) e depois o contexto (segmentos seguintes) —
  só quando ficar natural e não descontextualizar. O render respeita a ordem de `segments`
  (sem sobreposição entre eles).
- **hook_text**: **padrão `null`** — o usuário prefere os Shorts sem título na tela
  (o gancho é a própria fala). Só preencha se o usuário pedir. Se pedir: 3–8 palavras,
  lacuna de curiosidade, honesto, sem repetir a primeira frase falada.
- **Layout**: confira o visual. Gere um contact sheet:
  ```
  .venv/Scripts/python.exe pipeline/frames.py work/<id> 120 135 150 165
  ```
  e abra a imagem com Read. `"auto"` (padrão) segue o rosto de quem fala e cai para
  tela cheia com fundo desfocado quando não há rosto. Use `"fit"` quando o conteúdo
  visual importa (slides, código, tela, jogo, demonstração, gráfico); `"face"` para
  forçar seguir rosto.

### 5. Escrever `work/<id>/clips.json`
```json
{
  "clips": [
    {
      "id": 1,
      "title": "Título para YouTube (≤ 60 caracteres, sem clickbait mentiroso)",
      "hook_text": null,
      "kind": "conteudo",
      "products": [
        {"name": "Suporte de notebook ajustável", "search": "suporte notebook aluminio ajustavel",
         "why": "aparece/é citado no setup dele aos 12:40"}
      ],
      "segments": [[812.4, 841.9], [846.2, 861.0]],
      "layout": "auto",
      "score": 88,
      "why": "Gancho: ... | Payoff: ... | Heatmap pico em 13:40",
      "description": "1–2 frases que vendem o corte + crédito: Trecho de \"<título>\" — <canal>. Vídeo completo: <url>",
      "hashtags": ["#shorts", "#tema", "#nicho"],
      "cover": {"text": "O QUE ESTÁ ACONTECENDO?", "style": "manchete",
                "scene": "a Terra vista do espaço com um asteroide em chamas vindo em direção a ela, raios e cidades em guerra embaixo"}
    }
  ]
}
```
Idioma de título/descrição/hook = idioma do vídeo (PT-BR por padrão).

- `cover`: capa que o usuário gera no ChatGPT (a galeria monta o prompt com estes campos e a
  foto do rosto). `text` = 2–5 palavras em CAIXA ALTA, diferentes do título, que criam
  curiosidade (pergunta, revelação, número, "ELE ESCOLHEU PERDOAR"); nada de mentira sobre o
  corte. `scene` = cena de fundo concreta e dramática em português (objetos, lugar, ação, luz),
  que mostre o assunto em 1 segundo — sem descrever a pessoa (ela vem da foto) e sem texto.
  `style` = `"manchete"` (texto no topo, pessoa embaixo: assunto grande/notícia/medo) ou
  `"faixas"` (pessoa em cima, cena embaixo, texto em faixas coloridas: história/emoção/fé).
- `kind`: `"conteudo"` ou `"produto"` (ver "Canal" no topo).
- `products`: 0–3 itens para marcar no YouTube Shopping. `name` = produto genérico (não
  invente marca/modelo que não foi dito; se o convidado citou marca, pode usar), `search` =
  termo para achar na Shopee/ML, `why` = ligação com o corte (minuto em que é citado).
  Num corte `produto`, a descrição pode convidar de leve ("o setup dele tá marcado aqui") —
  sem virar anúncio.
- Nos limites de `segments`, o `end` é o **fim** (`e`) da última palavra em `words.json`.
- `music`: trilha de fundo (nome do arquivo em `assets/music/`, sem extensão). **Leia
  `assets/music/catalog.json`**: 15 faixas com `mood` (tensao, misterio, energia, inspirador,
  reflexivo) e `use` (para que tipo de corte serve). Escolha pelo clima do corte e **varie**:
  não repita a mesma faixa em cortes seguidos do mesmo vídeo nem use sempre as mesmas.
  Fala densa/explicativa pede faixa discreta (Screen_Saver, Limit_70, Space_Jazz); tensão
  e revelação pedem as de `tensao`/`misterio`. Só faixas com licença que permite monetizar
  (Kevin MacLeod/incompetech, CC BY 4.0, sem vocal). Para incluir faixa nova: catálogo em
  incompetech.com/music/royalty-free/pieces.json, baixe em `mp3-royaltyfree/<filename>` e
  registre no `catalog.json`. **Sempre** acrescente no fim da `description` o `credit` da
  faixa no catálogo:
  `Música: "<faixa>" — Kevin MacLeod (incompetech.com). Licença CC BY 4.0: http://creativecommons.org/licenses/by/4.0/`.
  Nunca use música famosa/protegida (Content ID tira a monetização). Nível já calibrado
  (~16 dB abaixo da voz, `--music-lufs -24`); `--music-lufs` ajusta, `--no-music` desliga.
  Por corte: `"music_lufs"` no clips.json (mais negativo = mais baixo).

### 6. Renderizar
```
.venv/Scripts/python.exe pipeline/render.py work/<id>
.venv/Scripts/python.exe pipeline/render.py work/<id> --only 2,5      # refazer alguns
```
O render confere cada ponto de corte no áudio real (o Whisper erra ~100 ms) e o afasta da
fala quando cairia em som — nunca para dentro de palavra deixada de fora; `--no-snap` desliga.
Loudness em duas passadas (-14 LUFS, ganho linear).
Opções: `--max-gap 0.35` (silêncio máximo mantido; menor = mais frenético),
`--punch 1.12` (zoom alternado nos jump cuts, mais frequente em 15–40 s; `1` desliga; trecho
parado > 4,5 s ganha aproxima/afasta lento sozinho — `results.json` → `static_max_s`, `push_ins`), `--upper` (legenda caixa alta),
`--caption-y 1340`, `--no-captions`. Cada corte leva ~2–3 min: com muitos cortes, rode um por
vez (`--only N`, timeout 600000) em primeiro plano. Chamado pela galeria (sem usuário), nunca em
background: a sessão encerra antes do render e os cortes ficam pela metade.
No fim o render escolhe 3 quadros de capa por corte (`pipeline/thumbs.py`: rosto nítido,
frontal, olhos abertos) → `output/<id>/capas/` + `thumbs.json`; `--no-thumbs` desliga.
Esses quadros servem de foto do rosto para a capa do ChatGPT (`cover`); a imagem pronta volta
pela galeria (`output/<id>/capas_ia/`) e sobe no YouTube Studio pelo computador.

### 7. Controle de qualidade (obrigatório)
Para cada Short gerado, faça contact sheet do arquivo final em 4–6 pontos
(início, meio, viradas de falante, fim) e **olhe**:
```
.venv/Scripts/python.exe pipeline/frames.py output/<id>/01_xxx.mp4 0.5 5 12 20 28 --out work/<id>/qa_01.jpg
```
Verifique: rosto enquadrado e não cortado, legenda legível e não cobrindo o rosto,
hook visível, layout certo. Leia `output/<id>/results.json` (duração, jump cuts,
trocas de falante, `fit_layout_share`, `cuts_on_sound`) e **resolva todo item de `qa`**
(o render também imprime `[qa] ...`): começa com "então/né/tipo", termina em "de/que/mas"
(frase cortada), duração fora do alvo, muitas palavras de transcrição incerta. A galeria
mostra esses avisos ao usuário — corte entregue com `qa` pendente precisa de justificativa. Se algo estiver errado, ajuste `clips.json`
(segments/layout/hook) ou flags e re-renderize só aquele corte com `--only`.

### 8. Entregar
Resumo curto ao usuário: tabela com cada corte (arquivo, duração, score, tipo
conteudo/produto, por quê), produtos sugeridos para marcar, potencial de produto do vídeo
(bom / fraco / nenhum), caminho de `output/<id>/` e de `clips.md` (títulos, descrições,
hashtags e produtos prontos para colar).
Lembre de forma breve: só publicar conteúdo próprio ou com permissão do dono do canal.
