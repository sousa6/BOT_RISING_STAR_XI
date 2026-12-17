#!/usr/bin/env bash
# Publica o Worker na Cloudflare, guarda os segredos e liga o bot do Telegram ao Worker.
# Lê TELEGRAM_BOT_TOKEN e TELEGRAM_CHAT_ID do .env do projeto e pede o token do GitHub (não fica gravado no PC).
# Antes: npx -y -p node@22 -p wrangler@4 wrangler login
set -euo pipefail
cd "$(dirname "$0")"
ENV_FILE=../../.env

wrangler() {  # com o Node 22: o Node 23.7 não tem o zstd de que o wrangler precisa
  npx --yes -p node@22 -p wrangler@4 wrangler "$@"
}
read_env() {  # valor de uma variável do .env, sem aspas
  sed -n "s/^$1=//p" "$ENV_FILE" | tail -1 | tr -d "\"'\r"
}
[ -f "$ENV_FILE" ] || { echo "Falta o .env do projeto"; exit 1; }
BOT_TOKEN=$(read_env TELEGRAM_BOT_TOKEN)
CHAT_ID=$(read_env TELEGRAM_CHAT_ID)
[ -n "$BOT_TOKEN" ] && [ -n "$CHAT_ID" ] || { echo "Faltam TELEGRAM_BOT_TOKEN e/ou TELEGRAM_CHAT_ID no .env"; exit 1; }

if [ -z "${GITHUB_TOKEN_WORKER:-}" ]; then
  read -rsp "Token do GitHub (Actions: Read and write): " GITHUB_TOKEN_WORKER; echo
fi
[ -n "$GITHUB_TOKEN_WORKER" ] || { echo "Falta o token do GitHub"; exit 1; }
WEBHOOK_SECRET=$(openssl rand -hex 32)

echo "→ A publicar o Worker…"
OUTPUT=$(wrangler deploy 2>&1) || { echo "$OUTPUT"; exit 1; }
echo "$OUTPUT"
WORKER_URL=$(grep -oE 'https://[a-zA-Z0-9.-]+\.workers\.dev' <<<"$OUTPUT" | head -1 || true)
[ -n "$WORKER_URL" ] || { echo "Não encontrei o endereço workers.dev. Ativa-o em Workers & Pages e repete."; exit 1; }

echo "→ A guardar os segredos…"
printf '{"TELEGRAM_CHAT_ID":"%s","TELEGRAM_WEBHOOK_SECRET":"%s","GITHUB_TOKEN":"%s"}' \
  "$CHAT_ID" "$WEBHOOK_SECRET" "$GITHUB_TOKEN_WORKER" | wrangler secret bulk

telegram() {  # método, JSON; o endereço (com o token) vai por stdin para não aparecer na lista de processos
  curl -sS --fail-with-body -H 'Content-Type: application/json' --data "$2" --config - \
    <<<"url = \"https://api.telegram.org/bot$BOT_TOKEN/$1\""
  echo
}
echo "→ A ligar o Telegram ao Worker…"
telegram setWebhook "{\"url\":\"$WORKER_URL\",\"secret_token\":\"$WEBHOOK_SECRET\",\"allowed_updates\":[\"message\",\"channel_post\",\"callback_query\"]}"
telegram setMyCommands '{"commands":[
  {"command":"performance","description":"Copy do último jogo de um jogador"},
  {"command":"season","description":"Números da época de um jogador na liga"},
  {"command":"last3games","description":"Golos e assistências nos últimos 3 jogos na liga"},
  {"command":"last4games","description":"Golos e assistências nos últimos 4 jogos na liga"},
  {"command":"last5games","description":"Golos e assistências nos últimos 5 jogos na liga"}]}'
echo "Pronto. Experimenta no Telegram: /performance Lamine Yamal, /season Lamine Yamal ou /last5games Lamine Yamal"
