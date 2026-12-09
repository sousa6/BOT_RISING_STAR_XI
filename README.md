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

### Copy
- `**negrito**` é convertido em letras Unicode a negrito (𝗚𝗥𝗨𝗗𝗔), como na conta (`bold_style` no config).
- Bandeira + emoji de tema, **NOME** (idade), palavras-chave em CAPS, listas `•`/`◉`/`✅`, crédito `[Fonte]`
  e remate final (UNREAL. 🥶, MAGICIAN 🪄…). O guia completo está em `style/guide.md`.
- O tamanho é contado como o X conta (emoji e negrito valem 2); se passar do limite, o texto é encurtado.

Corre sozinho no **GitHub Actions** de 10 em 10 minutos (ou num VPS: ver `deploy/`).

## Estatísticas logo após os jogos (API-Football)

Para a Champions, Youth League e Big-7 (configurável em `match_stats.competitions`), o bot verifica cada jogo
~115 minutos depois do início e, quando terminou, procura os jogadores **até 23 anos** com uma exibição de destaque:
golo/assistência, nota ≥ 7.5 ou ser o melhor do jogo em vários indicadores ("MOST CHANCES CREATED (6)").

- Cabe no **plano grátis** (100 pedidos/dia): 1 pedido por dia para o calendário + 1 por jogo; um contador diário
  (`daily_request_limit: 90`) nunca deixa passar o limite.
- Idade e nacionalidade vêm da Wikidata; sem idade confirmada, a exibição **não** é enviada.
- Liga-se ao definir `API_FOOTBALL_KEY` (no `.env` e nos segredos do GitHub). Sem chave fica desligado.

## Como funciona

```
RSS (BBC, Guardian, ESPN, Sky, Record, Marca) + Google News
  → filtra por data e remove duplicados
  → LLM faz a triagem pelos títulos (barato)
  → lê o artigo (texto + og:image) e o LLM extrai os factos (sem inventar números)
  → confirma a idade na Wikidata (e vai buscar uma foto livre da Wikimedia como alternativa)
  → junta a mesma história vinda de vários jornais e fica com a melhor
  → LLM escreve o copy → Telegram
```

`state/seen.json` guarda o que já foi visto, para nunca repetir notificações.

## Configuração (≈10 minutos)

### 1. Bot do Telegram
1. No Telegram, fala com **@BotFather** → `/newbot` → guarda o **token**.
2. Manda uma mensagem qualquer ao teu bot.
3. Abre `https://api.telegram.org/bot<TOKEN>/getUpdates` no browser e copia o `"chat":{"id": ...}` → é o **chat id**.

### 2. Chave do LLM
Qualquer API compatível com OpenAI. Por omissão usa o modelo `gpt-4o-mini` (muda em `config.yaml` ou na
variável `LLM_MODEL`). Para OpenRouter/Groq/etc., define também `LLM_BASE_URL`.

### 3. Estilo
Cola 15-20 tweets reais em `style/tweets.txt`, separados por linhas `---`. O `style/guide.md` descreve o estilo
por palavras (opcional, mas ajuda).

### 4. GitHub
1. Cria um repositório **privado** e envia esta pasta.
2. *Settings → Secrets and variables → Actions → New repository secret*:
   `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `LLM_API_KEY` (e `LLM_BASE_URL` se aplicável);
   opcional: `API_FOOTBALL_KEY` para as estatísticas de jogos.
3. *Actions → U23 Scout → Run workflow* para testar já.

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
| `max_notifications_per_run` | limite por execução |
| `copy_language` / `max_copy_chars` | língua e tamanho do copy |
| `feeds` / `google_news.queries` | fontes |
| `photo_preference` | `article` (foto do jornal) ou `wikimedia` (foto com licença livre) primeiro |
| `bold_style` | `sans`, `serif` ou `none` |
| `stat_cards` / `card_accent` | ligar/desligar o cartão de números e a cor de destaque |

## Limites conhecidos
- Não são gerados: cartões de nota estilo app de resultados (ex.: "8,5 ★") nem tabelas de ranking (CIES, etc.).
  São imagens de terceiros: o link da notícia segue nos detalhes para as ires buscar.
- Letras acentuadas (Ò, É, Ñ) não existem em negrito Unicode: ficam normais dentro do nome a negrito.
- Os emblemas vêm da Wikipedia e são marcas registadas dos clubes.
- **Fotos do artigo têm direitos de autor** (agências como Getty/Reuters). Para publicar sem risco, põe
  `photo_preference: [wikimedia, article]` ou usa a foto só como referência.
- Estatísticas vêm do que as notícias reportam. Estatísticas jogo-a-jogo em tempo real exigem uma API
  paga (ex.: API-Football) — pode ser acrescentada como nova fonte.
- A mesma história (jogador + tipo + dia) só é notificada uma vez; um segundo feito do mesmo tipo no mesmo dia
  não gera nova notificação.
- O GitHub Actions pode atrasar execuções agendadas alguns minutos.
- Sem foto na Wikidata nem no artigo, a notificação segue só com texto.
- Idade sem confirmação aparece com ⚠️: confirma antes de publicar.
