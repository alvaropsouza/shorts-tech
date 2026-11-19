---
name: trends
description: Descobre o que está em alta no nicho tech no YouTube (BR) e recomenda quais vídeos longos vale cortar em Shorts — ranking por velocidade de views, outlier do canal e potencial de produto (afiliados). Use quando o usuário pedir tendências, "o que está bombando", ideias de vídeo para cortar, ou /trends.
argument-hint: [dias] [temas extras]
---

# /trends — o que cortar agora

Você é o editor de pauta do canal (nicho **tech e produtividade**, monetizado por
afiliados do YouTube Shopping — ver memória `canal-estrategia-afiliados` e a skill
`/shorts`). Os scripts levantam os números; **você** julga o que vale virar Short.

Entrada do usuário: `$ARGUMENTS` (opcional: janela em dias, temas extras).

## 1. Rodar a descoberta
```
.venv/Scripts/python.exe -u pipeline/discover.py                      # usa discover.json
.venv/Scripts/python.exe -u pipeline/discover.py --days 7
.venv/Scripts/python.exe -u pipeline/discover.py --query "teclado mecânico" --query "home office"
.venv/Scripts/python.exe -u pipeline/discover.py --list-themes             # temas do config
.venv/Scripts/python.exe -u pipeline/discover.py --theme tecnologia        # só esse(s) tema(s)
```
Leva ~2 min (rode em background e aguarde a notificação). Defina `PYTHONUTF8=1`.
Saída: `work/discover/<data>.md` (tabela) e `.json` (dados completos).
Config em `discover.json` (raiz): temas (`themes`: buscas + filtro de assunto de cada nicho/canal
do usuário; cada vídeo do ranking traz `themes`), canais monitorados com `permission`
(`sim` / `nao` / `?`), janela, mínimo de views, idiomas.

## 2. Ler e julgar
Leia o `.md` e o `.json`. Métricas:
- **heat** = views/dia desde a publicação (o quão rápido está crescendo).
- **outlier** = views ÷ mediana dos vídeos recentes do canal. > 2 = bem acima do normal
  daquele canal (sinal forte de tema quente). Canais pequenos geram outliers enormes —
  pondere com o volume absoluto.
- **Produto** = palavras de produto/setup no título/descrição (potencial de afiliado).

Para cada vídeo promissor, avalie (o script não sabe isso — você sabe):
| Critério | O que olhar |
|---|---|
| **Tema quente pro público BR geral** | IA no dia a dia, Big Techs, golpes/hackers, celulares, ciência e futuro, treta, notícia grande. Vídeos marcados `dev` (feitos para quem programa) perdem prioridade: só valem se tiverem momentos que um leigo entende. Descarte o que passou no filtro mas não é tech/ciência (economia geral, política, entretenimento). |
| **Rende cortes** | Podcast/conversa com rosto e opiniões fortes = ótimo pro pipeline. Tutorial de tela, live de código, review muito visual = fraco (layout `fit`, pouco gancho falado). Duração longa = mais garimpo. |
| **Potencial de produto** | Fala de setup, gadget, ferramenta física, livro? Marca o corte como `produto` lá no `/shorts`. |
| **Fonte original** | Se o vídeo já é de um canal de cortes, prefira o episódio original. |
| **Permissão** | `permission` do config. `?` = ninguém verificou. Nunca recomende `nao`. |

## 3. Entregar
- Tabela com as **3–7 melhores apostas** (não o ranking inteiro): vídeo + link, canal,
  idade, heat, outlier, por que vale (1 linha), tipo provável (`conteudo`/`produto`),
  permissão.
- Uma linha por descartado relevante do topo do ranking ("#3 é economia, não tech").
- Sugestões para o config: canais novos que apareceram bem (para monitorar), buscas
  que só trouxeram ruído, temas que surgiram e merecem busca própria.
- Próximo passo pronto: `/shorts <url>` do melhor candidato.
- Lembrete curto: confirmar permissão do canal antes de publicar cortes.

Não edite `discover.json` sem o usuário pedir — proponha a mudança.
