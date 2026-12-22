# U23 Scout

Monitoriza notícias de futebol, deteta histórias de jogadores **sub-23** (exibições, estatísticas, recordes,
transferências, convocatórias, estreias…) e envia para o **Telegram**:

1. **Imagens + copy pronto a publicar no X**, no estilo da conta (`style/tweets.txt` + `style/guide.md`)
2. **Detalhes**: jogador, idade (✅ = confirmada na Wikidata), estatísticas, factos, fonte e link

### Imagens (por tipo de história)

| História | Imagens enviadas (álbum) |
|---|---|
| Exibição / estatísticas / recorde com 2+ números | **Cartão gerado** (foto com números grandes à esquerda, o último a dourado) + foto original |
| Transferência com clube interessado | Foto do jogador + **emblema do clube** num quadrado branco |
| Restantes | Foto da Wikimedia (limpa, licença livre) + foto do artigo como alternativa, quando há as duas |

### Copy: tipos de tweet
O LLM **escolhe o tipo** e **preenche só os campos** desse tipo; o **código monta o tweet** (`src/u23scout/posts.py`)
e põe sempre a bandeira, o **NOME (idade, posição)** a negrito, o adversário e a numeração dos rankings.

| Tipo | Quando | Forma |
|---|---|---|
| `match` | exibição num jogo, com 3+ números desse jogo | `🇪🇸💥 NOME (21, CB) vs Adversário:` + conquistas em CAPS + **todas** as estatísticas do jogo (até 17 marcadores) + remate |
| `season` | totais de um período | `2 STARTS.` / `4 GOALS.` … (até 6) + `NOME (20) 🇲🇦🔥` |
| `comparison` | posição entre os pares em vários indicadores (CIES, Opta) | `🏴📊 NOME (19, CM) vs Premier League Midfielders, per 90` + `◉ Indicador – 1st` / `◎ … – 3rd` |
| `last_games` | últimos 3, 4 ou 5 jogos na liga, a pedido | `🏴🥶 NOME (19) in his last four Bundesliga games for Köln:` + `⚽⚽ vs Adversário` por jogo + remate |
| `quote` | declarações do jogador | citações (só as que estão na notícia) + `🇩🇪🗣️ NOME (22)` |
| `highlight` | um número/recorde que impressiona (CIES, rácios) | frase com o número a negrito + uma linha por cada outro número do mesmo estudo (até 6) + remate opcional |
| `transfer` | interesse, proposta, contrato | uma frase factual (valor a negrito) |
| `news` | estreia, convocatória, prémio, lesão | uma frase curta |
| `ranking` | ranking de jovens de uma fonte de dados | frase de abertura + `1️⃣ Nome 🇭🇷 – €80M` (o valor, quando a fonte o dá) … até 🔟 |

- Cada tipo valida os campos (ex.: num `match` cada estatística tem um número e um rótulo curto, não uma frase).
- **Copy completo**: nos tipos de estatísticas (`match`, `season`, `comparison`, `highlight`) o código confirma que
  todos os números dos factos estão no tweet; os que faltam são devolvidos ao LLM para os pôr. Os que ficarem de fora
  (ex.: um total da época num tweet de jogo) aparecem como aviso nos detalhes.
  Números e superlativos têm de estar nos factos. Se o LLM falhar, recebe os problemas e corrige uma vez;
  se mesmo assim não houver um tweet válido, a notícia não é enviada.
- **Copy falhado**: as fontes que voltam a oferecer a história (líderes, números da época, listas) só a tentam outra
  vez passada 1 h, depois 6 h e depois de 24 em 24 h (`src/u23scout/backoff.py`). Uma falha do Telegram não conta:
  o envio repete-se na execução seguinte.
- **Bandeiras**: do código ISO do país na Wikidata (Inglaterra/Escócia/País de Gales incluídos) ou, sem Wikidata,
  do código que o LLM leu. Sem código válido, não há bandeira (nunca uma inventada).
- **Crédito** `[Fonte]`: só a origem dos dados citada no texto (CIES, Opta, um jornalista), nunca a conta ou a
  rede social onde apareceu.
- **Atualidade (só notícias do dia)**: rejeita outros desportos, notícias sem data do acontecimento e
  acontecimentos de antes de ontem (`max_event_age_days: 1`, contado a partir de hoje e não da publicação: um artigo
  de hoje sobre um jogo de há três dias é rejeitado). A data do acontecimento aparece nos detalhes (📅).
- **Cartão gráfico**: só com números que estão no próprio tweet.
- `**negrito**` → letras Unicode a negrito (𝗚𝗥𝗨𝗗𝗔); letras acentuadas ficam a negrito com o acento (𝐑𝐀𝐌𝐎́𝐍).
- O tamanho é contado como o X conta (emoji e negrito valem 2). O tom e os remates estão em `style/guide.md`;
  `style/tweets.txt` tem posts reais como referência de tom.

Corre no **GitHub Actions** de 10 em 10 minutos, acordado por um serviço externo (cron-job.org), porque o
agendamento do próprio GitHub atrasa ou salta corridas. Também pode correr num VPS: ver `deploy/`.

## Estatísticas logo após os jogos (API-Football)

Para a Champions, Youth League e Big-7 (configurável em `match_stats.competitions`), o bot verifica cada jogo
~115 minutos depois do início e, quando terminou, procura os jogadores **até 23 anos** com uma exibição de destaque:
golo/assistência, nota ≥ 7.5 ou ser o melhor do jogo em vários indicadores ("MOST CHANCES CREATED (6)").
Seguem para o copy todas as estatísticas do jogo que não são zero (passes certos e precisão, remates, dribles,
duelos, desarmes, interceções, bloqueios, defesas, faltas sofridas, penáltis, nota), a baliza a zero
(guarda-redes/defesas com 60+ minutos) e a nota mais alta do jogo.

- Cabe no **plano grátis** (100 pedidos/dia): 1 pedido por dia para o calendário + 1 por jogo; um contador diário
  (`daily_request_limit: 90`) nunca deixa passar o limite.
- Idade e nacionalidade vêm da Wikidata; sem idade confirmada, a exibição **não** é enviada.
- Liga-se ao definir `API_FOOTBALL_KEY` (no `.env` e nos segredos do GitHub). Sem chave fica desligado.

## Líderes de estatísticas sub-24 (FotMob, CIES, Opta, WhoScored, Sofascore, DataMB)

Quando um jogador **até 24 anos** (`lead_max_age`) é o **1.º isolado** de uma estatística, sai um post:

- **uma estatística**: `🇧🇪⚡ NOME (24) is the player with the MOST SUCCESSFUL DRIBBLES per 90 in the Premier League.`
  + `**4.6** Successful Dribbles per 90.` + `[FotMob]`. A frase é do LLM e é validada: começa por "is the", nomeia a
  liga e a estatística e não tem outros números além dos desses nomes ("Ligue 1", "per 90"; nada de "U22" ou "in the
  world": o FotMob compara com todos os jogadores da liga);
- **várias**: no estilo das comparações, `🇪🇸📊 NOME (19, RW) vs LaLiga:` + `◉ Assists – 1st (11)` … + remate.

- **FotMob** (`stat_leaders`): a página de estatísticas de cada liga (~48 estatísticas) é lida de 12 em 12 horas.
  Idade e posição vêm do plantel; o mesmo jogador com várias lideranças na mesma liga sai num só post.
  - Ficam de fora as estatísticas de `excluded_stats` (cartões, faltas, erros, minutos…) e os empates com o 2.º.
  - Estatísticas de taxa (por 90, percentagens, nota): pelo menos `min_minutes_rate_stats` (450) minutos na liga.
    O FotMob só exige metade dos jogos, e um suplente com 94 minutos chegava a liderar os remates por 90.
  - Cada liderança sai uma vez; se for perdida e recuperada, volta a sair. Sem limite próprio por dia.
- **Notícias** (CIES, Opta, WhoScored, Sofascore, DataMB citados no texto): o LLM marca `leads_statistic` quando o
  jogador é o 1.º de uma estatística entre pares, e aí o limite de idade passa a 24; nas restantes, continua 23.
- O Sofascore e o WhoScored recusam pedidos automáticos (403), por isso só entram através das notícias e das redes.

## Listas de talentos sub-23 de um clube ou de uma seleção (Transfermarkt)

Um post por dia, a partir de `talents.post_hour_utc` (11h UTC): alterna entre um clube e uma seleção e escolhe o
grupo de sub-23 mais valioso que não saiu nos últimos 45 dias. A lista leva os 10 mais valiosos (≥ €2M), do mais
novo para o mais velho, com idade, posição e bandeira.

- **Escolha do assunto**: pelo ranking mundial dos 200 sub-23 mais valiosos do Transfermarkt (renovado
  semanalmente). Os jogadores de cada lista vêm do plantel detalhado do clube ou do ranking da nacionalidade
  (só a nacionalidade desportiva: um espanhol com passaporte argentino não entra na lista da Argentina).
- No Transfermarkt, «Under 23» vai só até aos 22 anos; os de 23 vêm do filtro por ano de nascimento.
- **Licença**: o Transfermarkt proíbe usar o seu conteúdo com IA. Os jogadores não seguem para o LLM: o código
  monta a lista e o LLM escreve só a frase e o remate a partir do nome do clube ou da seleção.
- Pedidos com 3 s de intervalo (o `Crawl-delay` do site): ~8 por semana para o ranking e 1 a 3 por lista.
- `talents.source: fotmob` volta ao índice de plantéis do FotMob (seleções só com o índice completo).

### Exibições logo após o jogo: o que sai e quando

- O jogo é verificado ~115 minutos depois do início e, se ainda não acabou, em cada execução seguinte: a exibição sai
  na primeira execução depois do apito final (até 40 jogos por execução).
- **Nota FotMob 8.0 ou mais** (`always_post_rating`): sai sempre, também para suplentes com menos de 30 minutos.
  Abaixo disso, só com 30+ minutos e relevância 7+ (golo, assistência, MOTM, idade…).
- As exibições têm limite próprio (`match_stats.max_notifications_per_run: 25`) e saem antes de tudo o resto; as
  notícias vêm a seguir e os líderes de estatísticas e as listas de talentos, que podem esperar, no fim.
- Repetições: uma história por jogador, dia e tipo (exibição/recorde, estatísticas, outras notícias). Uma notícia de
  transferência já não impede a exibição do mesmo dia.

## Tópicos do chat

| Tópico | O que recebe |
|---|---|
| ⚽ Performances | exibições após os jogos, recordes e respostas ao `/performance` e aos `/last3games`, `/last4games` e `/last5games` |
| 📋 Listas Sub-23 | a lista diária de um clube ou seleção |
| 📊 Season Stats | jogos, golos, assistências e minutos por G/A na liga; totais de época vindos de notícias; respostas ao `/season` |
| 🏅 Statistical Stats | líderes de uma estatística («the player with the MOST BIG CHANCES CREATED in the Premier League»), comparações e rankings |
| 📰 News | transferências, estreias, convocatórias, prémios, lesões, declarações |

Para ligar: ativa os tópicos do bot no **@BotFather**, corre
`PYTHONPATH=src .venv/bin/python -m u23scout.main --setup-topics` e envia o `state/topics.json` para o GitHub.
Sem esse ficheiro, ou se um tópico for apagado, as mensagens seguem para o chat geral. Regras em `src/u23scout/topics.py`.

## Resumo diário: está tudo a funcionar?

Uma mensagem por dia no chat geral, na primeira execução a partir das 7h UTC, sobre o dia anterior (UTC): histórias
enviadas por tópico, o que falhou e quantas vezes o bot correu e chamou a IA. A primeira linha diz tudo:

- **✅ Tudo normal**: sem falhas, ou só falhas passageiras e recusas de rotina (o Google News recusa pesquisas todos os
  dias).
- **⚠️ Há algo para ver**: a mesma falha em várias execuções (5, ou 3 nos textos, prints e envios), um texto ou o print a
  falhar dois dias seguidos, menos de 3/4 das execuções esperadas, ou um tópico vazio depois de 7 dias seguidos com histórias.

As falhas vêm dos avisos do log (`WARNING`/`ERROR`): um aviso novo aparece sozinho, com a mensagem original. Para o
mostrar em linguagem corrente, junta uma linha a `FAILURE_KINDS` em `src/u23scout/health_report.py`.

- **Se a mensagem não chegar, o bot está parado** (ou o Telegram recusou-a: nesse caso volta a tentar na execução
  seguinte). Vê o separador *Actions* do GitHub.
- O que se pede no chat (`/performance`…) corre à parte e não grava estas contagens. Também não entra uma execução
  cujo estado não chegou a ser gravado no repositório.
- Os totais ficam em `state/seen.json` (`meta.health`, 8 dias), sem endereços, tokens nem chaves.
- Configura-se em `health_report` no `config.yaml` (`enabled`, `hour`, `expected_runs_per_day`).

## Season Stats: números da época sub-23 (FotMob)

`15 GAMES.` / `12 GOALS.` / `11 ASSISTS.` / `54 MINUTES PER G/A.` + `NOME (19) in LaLiga this season.`

- Só jogos da liga. Até 23 anos, com 8+ golos e assistências e um a cada 120 minutos ou menos.
- Até 3 por dia, a partir das 9h UTC; primeiro quem precisa de menos minutos. O mesmo jogador só volta a sair com mais
  5 golos + assistências (8, 13, 18…) ou noutra época.
- Configura-se em `season_stats` no `config.yaml`.

## Comando `/performance` no Telegram

`/performance Lamine Yamal` devolve o copy, as imagens e os detalhes do **último jogo** do jogador, 1 a 3 minutos
depois. Serve para qualquer idade e qualquer nota, mesmo que a exibição já tenha sido enviada.

- Nome ambíguo («Endrick», «Silva»): o bot mostra os jogadores e os clubes; toca no `/performance_<id>` certo.
- Um jogo a decorrer ou sem estatísticas é saltado (até 3 jogos) e os detalhes avisam.
- Só responde ao chat de `TELEGRAM_CHAT_ID`. Os nomes pedidos ficam visíveis em *Actions* se o repositório for público.
- A pesquisa usa um serviço não oficial do FotMob, que pode mudar sem aviso.

Caminho: Telegram → Cloudflare Worker (`deploy/telegram-worker`) → workflow `performance.yml` → Telegram.

### Comando `/season`

`/season Lamine Yamal` envia para o tópico 📊 os números da época na liga do jogador (jogos, golos, assistências e
minutos por G/A), para qualquer idade e sem mínimos, mesmo que já tenham saído. Escolhe-se entre homónimos como no
`/performance`, com `/season_<id>`. Usa o workflow `season.yml`.

- Guarda-redes: jogos, defesas e jogos sem sofrer golos. Defesas: também os jogos completos sem sofrer golos.
- Sem golos nem assistências não há minutos por G/A. Só com jogos para mostrar, juntam-se os minutos.
- Nas ligas com duas fases no mesmo ano (Argentina, México) conta o ano todo.
- Se a época já não for a atual, o post diz qual é («in the 2025/2026 LaLiga season») e os detalhes avisam.
- Sem clube, retirado ou sem jogos na liga: o bot explica no chat.

### Comandos `/last3games`, `/last4games` e `/last5games`

`/last4games Mikey Moore` envia para o tópico ⚽ os últimos 4 jogos do jogador na liga, do mais antigo para o mais
recente, com um símbolo por golo (⚽) e por assistência (🅰️), ou ❌ sem nenhum. Escolhe-se entre homónimos com
`/last4games_<id>`. Usa o workflow `last-games.yml`.

- Só contam jogos da liga em que entrou em campo, e só pelo clube atual nessa liga: é o que a frase do post diz.
- Guarda-redes: 🧤 num jogo completo sem sofrer golos.
- Com menos jogos do que os pedidos, o post diz o número certo e os detalhes avisam. Um jogo a decorrer não conta.
- Os nomes das equipas são os curtos do FotMob («Köln», «Man City», mas «Bayern München» e «RB Leipzig»).

### Atualizar um Worker já instalado

Quem já tem o Worker instalado só precisa de colar o novo `worker.js` no painel da Cloudflare: não há variáveis novas.
Para o comando aparecer no menu do bot, corre o `./setup.sh` ou envia a lista completa ao **@BotFather** (`/setcommands`):
`performance - Copy do último jogo de um jogador`, `season - Números da época de um jogador na liga` e, para N = 3, 4 e 5,
`lastNgames - Golos e assistências nos últimos N jogos na liga`.

### Instalar os comandos

Depois de os workflows estarem no `main`:
1. **Token do GitHub**: *fine-grained*, só para este repositório, com *Actions: Read and write* (como no passo 5 da
   configuração). Quando expirar, o bot avisa no chat: cria outro e repete o passo 3.
2. `cd deploy/telegram-worker && npx -y -p node@22 -p wrangler@4 wrangler login` (abre a Cloudflare no browser). Numa conta nova, abre antes
   *Workers & Pages* no painel, para criar o teu endereço `workers.dev`.
3. `./setup.sh`: publica o Worker, guarda os segredos e liga o bot. Lê o `.env` e pede o token do GitHub.

Com o bot ligado ao Worker, o `getUpdates` deixa de funcionar (só serve para descobrir o chat id).
Testes do Worker: `cd deploy/telegram-worker && node --test`. Sem Telegram:
`PYTHONPATH=src .venv/bin/python -m u23scout.main --dry-run --performance="Lamine Yamal"` (ou `--season=`, ou `--last-games=` com `--games=4`).

## Botões por baixo de cada história

A mensagem dos detalhes traz três botões (o Telegram não aceita botões em álbuns):

| Botão | O que faz |
|---|---|
| **Publicar no X** | abre o X com o copy já escrito (as imagens têm de ser juntas à mão) |
| **Outra versão** | o LLM escreve outro copy com os mesmos factos e outro remate; chega ao mesmo tópico, com botões |
| **Não interessa** | regista a história em `state/feedback.json`, para o filtro das notícias aprender; o bot confirma no chat |

- As histórias ficam 3 dias em `state/posts.json`; depois disso, o bot responde que a história expirou.
- Uma mensagem pode chegar antes de a execução que a enviou gravar o estado. Se tocares logo num botão, a resposta
  espera por essa gravação (até 18 minutos).
- As respostas ao `/performance` não têm «Não interessa», e «Outra versão» repete o comando com o id do jogador: se ele
  jogou entretanto, vem o jogo novo.
- `state/` está no repositório: se for público, as histórias rejeitadas também são públicas.

Caminho: Telegram → Cloudflare Worker → workflow `buttons.yml` (ou `performance.yml`) → Telegram. Cada ficheiro de
estado tem um só workflow a escrevê-lo (`seen.json` e `posts.json`: `scout.yml`; `feedback.json`: `buttons.yml`), por isso
podem gravar ao mesmo tempo sem conflitos.

O Worker só recebe os toques se o webhook incluir `callback_query` em `allowed_updates` (o `setup.sh` já o faz). Num bot
já instalado é preciso publicar o `worker.js` novo e repetir o `setWebhook`.

## Pesquisas de notícias em várias línguas (Bing News + Google News)

As pesquisas estão em `news_search.searches` no `config.yaml`; cada uma corre nas edições indicadas
(`pt-PT`, `pt-BR`, `es-ES`, `it-IT`, `de-DE`, `fr-FR`, `nl-NL`, `en-GB`, `en-US`) e em cada motor de `engines`.
Incluem os torneios de formação (Mundial Sub-17 e Sub-20, Euros sub-19/sub-21, Youth League) e termos de
"promessa" em cada língua.

- **Bing News**: o link leva ao artigo, que é lido (texto e foto). Corre primeiro, por isso, quando o mesmo título
  aparece nos dois motores, fica a versão do Bing.
- **Google News**: mais resultados, mas o link não abre (página de consentimento da Google); o LLM só vê título e
  resumo.

Os motores recusam rajadas: cada execução faz só as próximas `max_searches_per_run` (por turnos guardados no
estado), com `seconds_between_searches` entre elas. `max_extractions_per_run` limita os artigos analisados por
execução; o resto segue na seguinte.

Na extração, uma notícia com vários jovens fica com o principal (os outros vão para os factos), e um jogador de uma
equipa ou competição de formação (Sub-17, Sub-19, Sub-20, Sub-21, Youth League) conta como jovem mesmo sem idade na
Wikidata. Uma notícia que não diz a idade do jogador não é descartada por isso: se o LLM o conhece, segue e a Wikidata
confirma; se não o conhece, só sai com a idade confirmada. Cada notícia descartada fica no log com o motivo dado pelo LLM.

## Menos notícias e melhores: interesse, repetições e «Não interessa»

- **Interesse internacional** (`min_interest: 5`): o LLM dá a cada notícia 1-10 pelo interesse para quem segue jovens
  talentos de todo o mundo (nível dos clubes e da competição, perfil do jogador), na triagem e outra vez depois de ler
  o artigo, sem chamadas a mais. Abaixo do mínimo é rejeitada, com o valor e o motivo no log. Jovens internacionais,
  torneios de formação e academias de clubes conhecidos ficam acima do mínimo; amadores e entrevistas de circunstância,
  abaixo. É independente de `min_score` e não recebe o bónus das competições prioritárias.
- **A mesma notícia em dias seguidos** (`repeat_news_days: 4`): se o jogador já teve uma notícia enviada nesses dias, o
  LLM compara os factos das duas (não os títulos) e a repetida não sai. Uma novidade (nova proposta, outro clube, novo
  recorde, outro jogo) sai. Só há chamada extra nesse caso; se a resposta não servir, a notícia segue. Não se aplica às
  histórias do FotMob, que têm regras próprias.
- **«Não interessa»**: as 20 rejeições mais recentes de `state/feedback.json` vão na triagem como exemplos do *tipo* de
  história a evitar, sem banir o jogador. Sem o ficheiro, ou com ele estragado, nada muda.

Para afinar, procura no log `interesse` (valor dado a cada notícia) e `repete a notícia`.

## Redes sociais (Reddit e Bluesky)

As publicações entram como notícias: passam pela mesma triagem, extração, verificação da idade e copy.
O texto da publicação é a notícia; se partilhar um artigo, o artigo também é lido (links para X, Instagram,
YouTube e imagens não são abertos: o texto da publicação já diz o que interessa). Nos detalhes do Telegram
aparece a conta e o link da publicação. Configura-se na secção `social` do `config.yaml`.

- **Bluesky**: API pública, sem conta. Pesquisas (`queries`) e contas a seguir (`accounts`). Há pouco futebol
  lá; pesquisas genéricas ("youngest", "18-year-old") trazem sobretudo ruído e gastam LLM. Uma conta da própria empresa
  que produz os dados leva `credit` (`{account: ..., credit: ...}`), e é esse o crédito do post.
- **Gradient Sports** (ex-PFF FC): entra pela conta deles no Bluesky, pelas contas e jornalistas que citam os dados e
  por uma pesquisa de notícias; as estatísticas saem no tópico *Statistical Stats*. São poucas publicações por mês sobre
  sub-23. As tabelas do site e da app não são lidas: estão protegidas contra programas, e a API é paga.
- **Reddit**: API oficial, gratuita para uso pessoal. Lê as publicações novas de `subreddits` (por omissão
  r/soccer) e, opcionalmente, pesquisas (`searches`). Precisa de uma app:
  1. Com a tua conta do Reddit, abre <https://www.reddit.com/prefs/apps> → *create another app…*
  2. Tipo **script**; nome `u23-scout`; *redirect uri* `http://localhost:8080` (não é usado).
     Se o Reddit pedir um pedido de acesso à API antes de criar a app, preenche-o (uso pessoal, só leitura).
  3. O **client id** é o código por baixo do nome da app; o **secret** está em *secret*.
  4. Guarda-os como `REDDIT_CLIENT_ID` e `REDDIT_CLIENT_SECRET` no `.env` e nos segredos do GitHub.
  Sem eles, o Reddit fica desligado e o resto funciona igual.

## Como funciona

```
RSS (BBC, Guardian, ESPN, Sky, Record, Marca) + Bing News + Google News (9 edições/línguas) + Reddit + Bluesky
  → filtra por data e remove duplicados
  → LLM faz a triagem pelos títulos (barato): jogador jovem e interesse internacional
  → lê o artigo (texto + og:image) e o LLM extrai os factos (sem inventar números) e confirma o interesse
  → confirma a idade na Wikidata (e vai buscar uma foto livre da Wikimedia como alternativa)
  → junta a mesma história vinda de vários jornais e fica com a melhor; não repete a que já saiu nos últimos dias
  → LLM escreve o copy → Telegram
```

`state/seen.json` guarda o que já foi visto, para nunca repetir notificações; `state/posts.json`, as histórias dos
últimos dias, para os botões.

## Configuração (≈10 minutos)

### 1. Bot do Telegram
1. No Telegram, fala com **@BotFather** → `/newbot` → guarda o **token**.
2. Manda uma mensagem qualquer ao teu bot.
3. Abre `https://api.telegram.org/bot<TOKEN>/getUpdates` no browser e copia o `"chat":{"id": ...}` → é o **chat id**.

### 2. Chave do LLM
Qualquer API compatível com OpenAI. Por omissão usa o modelo `gpt-6-luna` com raciocínio `xhigh`
(muda em `config.yaml` ou nas variáveis `LLM_MODEL` e `LLM_REASONING_EFFORT`). Para OpenRouter/Groq/etc., define também `LLM_BASE_URL`.

As execuções automáticas podem usar o modo **Flex** da OpenAI (metade do preço, respostas mais lentas), que passa ao
modo normal quando falha ou demora demais; os comandos e botões do Telegram usam sempre o modo normal. Está desligado
e liga-se com `llm_flex: enabled: true` no `config.yaml`. O log de cada execução mostra o modo, o tempo e os tokens de cada pedido
(linhas `LLM triagem: modo=flex tempo=… entrada=… saida=…`).

### 3. Estilo
Cola 15-20 tweets reais em `style/tweets.txt`, separados por linhas `---`. O `style/guide.md` descreve o estilo
por palavras (opcional, mas ajuda).

### 4. GitHub
1. Cria um repositório **privado** e envia esta pasta.
2. *Settings → Secrets and variables → Actions → New repository secret*:
   `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `LLM_API_KEY` (e `LLM_BASE_URL` se aplicável);
   opcional: `API_FOOTBALL_KEY` para as estatísticas de jogos, `REDDIT_CLIENT_ID` e `REDDIT_CLIENT_SECRET`
   para o Reddit.
3. *Actions → U23 Scout → Run workflow* para testar já.

### 5. Acordar o GitHub de 10 em 10 minutos (cron-job.org)
O agendamento do GitHub (`schedule`) não é garantido: com muita carga atrasa horas ou salta corridas. Por isso
um serviço externo carrega no botão "Run workflow" pela API; o `schedule` do workflow fica só de hora a hora,
como rede de segurança.

1. **Token do GitHub** (só para este repositório): *Settings (do perfil) → Developer settings →
   Personal access tokens → Fine-grained tokens → Generate new token*.
   - *Repository access*: **Only select repositories** → este repositório.
   - *Permissions → Repository permissions → Actions*: **Read and write** (nada mais).
   - Validade: a mais longa que aceitares; anota a data para o renovar.
2. Em [cron-job.org](https://cron-job.org) (grátis), *Create cronjob*:
   - **URL**: `https://api.github.com/repos/<utilizador>/<repositório>/actions/workflows/scout.yml/dispatches`
   - **Execution schedule**: *Every 10 minutes*
   - *Advanced* → **Request method**: `POST`
   - **Headers**: `Authorization: Bearer <token>`, `Accept: application/vnd.github+json`,
     `X-GitHub-Api-Version: 2022-11-28`
   - **Request body**: `{"ref":"main"}`
3. *Test run*: a resposta certa é **204** (sem conteúdo) e aparece uma corrida nova em *Actions* com o evento
   `workflow_dispatch`. 401/403 = token errado ou sem a permissão *Actions*; 404 = URL ou repositório errados.
4. Ativa a notificação de falhas do cron-job.org, para saberes se o token expirou.

Corridas que se sobrepõem não correm ao mesmo tempo (`concurrency` no workflow): a seguinte espera pela anterior.

## Testar localmente

```bash
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
cp .env.example .env        # preenche os valores
PYTHONPATH=src .venv/bin/python -m u23scout.main --test-telegram   # mensagem de teste
PYTHONPATH=src .venv/bin/python -m u23scout.main --dry-run         # mostra na consola e grava imagens em preview/
.venv/bin/pytest && .venv/bin/ruff check src tests
```

## Afinar (`config.yaml`)

| Opção | O que faz |
|---|---|
| `max_age` | idade máxima (inclusive) |
| `min_score` | relevância mínima 1-10 (sobe para receber menos, desce para receber mais) |
| `min_interest` | interesse internacional mínimo 1-10 (sobe para receber menos; 0 desliga) |
| `repeat_news_days` | dias em que a mesma notícia de um jogador não volta a sair (0 desliga) |
| `max_notifications_per_run` | limite por execução (a idade só é verificada até haver este número de histórias) |
| `match_stats.min_request_interval_seconds` | segundos entre pedidos à API-Football (o plano grátis limita por minuto) |
| `copy_language` / `max_copy_chars` | língua e tamanho do copy |
| `feeds` / `google_news.queries` | fontes |
| `photo_preference` | `article` (foto do jornal) ou `wikimedia` (foto com licença livre) primeiro |
| `bold_style` | `sans`, `serif` ou `none` |
| `stat_cards` / `card_accent` | ligar/desligar o cartão de números e a cor de destaque |

## Limites conhecidos
- Não são gerados: cartões de nota estilo app de resultados (ex.: "8,5 ★") nem tabelas de ranking (CIES, etc.).
  São imagens de terceiros: o link da notícia segue nos detalhes para as ires buscar.
- Letras sem decomposição Unicode (ø, ł, ß) ficam sem negrito dentro do nome.
- O código não distingue sozinho números de um jogo de números da época: depende do LLM respeitar a
  regra de cada tipo (e dos rótulos que a extração dá a cada estatística).
- Os emblemas vêm da Wikipedia e são marcas registadas dos clubes.
- **Fotos do artigo têm direitos de autor** (agências como Getty/Reuters). Para publicar sem risco, põe
  `photo_preference: [wikimedia, article]` ou usa a foto só como referência.
- Estatísticas vêm do que as notícias reportam. Estatísticas jogo-a-jogo em tempo real exigem uma API
  paga (ex.: API-Football) — pode ser acrescentada como nova fonte.
- A mesma história (jogador + tipo + dia) só é notificada uma vez; um segundo feito do mesmo tipo no mesmo dia
  não gera nova notificação.
- A mesma notícia pode ainda sair duas vezes se dois jornais a derem na **mesma execução** e o LLM lhes der tipos
  diferentes, ou se a primeira tiver sido uma exibição do FotMob e a notícia do jogo chegar no dia seguinte.
- A Wikimedia trava os IPs partilhados do GitHub Actions (erro 429).
  Cada execução espera no máximo 60 s no total; depois disso, as pesquisas que faltam falham logo.
  Uma exibição de jogo sem idade confirmada por causa disso não é enviada (e não volta a ser tentada).
  As idades confirmadas ficam guardadas 30 dias em `state/seen.json`, o que reduz muito os pedidos.
- Homónimos (pai e filho, irmãos): com só o apelido ou um clube que não os distinga, a idade fica por
  confirmar (⚠️) em vez de ser atribuída à pessoa errada.
- Sem foto na Wikidata nem no artigo, a notificação segue só com texto.
- Idade sem confirmação aparece com ⚠️: confirma antes de publicar.
