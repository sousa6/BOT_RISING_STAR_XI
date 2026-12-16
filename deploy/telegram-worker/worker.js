/**
 * Recebe as mensagens e os botões do bot do Telegram e acorda o workflow certo no GitHub:
 * /performance → performance.yml; botões «Outra versão» e «Não interessa» → buttons.yml.
 *
 * Variáveis (wrangler.toml): GITHUB_REPO, GITHUB_WORKFLOW, GITHUB_REF.
 * Segredos (setup.sh): TELEGRAM_CHAT_ID, TELEGRAM_WEBHOOK_SECRET, GITHUB_TOKEN.
 */

const USAGE = "Escreve o nome do jogador a seguir ao comando. Exemplo: /performance Lamine Yamal";
const MAX_QUERY = 80;
const BUTTONS_WORKFLOW = "buttons.yml";
const SHARE_URL = "https://x.com/intent/post?";
const MAX_COPY = 4000;
const GITHUB_DOWN = "⚠️ Não consegui acordar o GitHub. O token pode ter expirado.";

/**
 * Lê o comando de uma mensagem.
 * @param {string} text Texto da mensagem.
 * @returns {string|null} Nome ou id do jogador ("" se faltar); null se não for o comando /performance.
 */
export function parseCommand(text) {
  const match = /^\/performance(?:_(\d+))?(?:@\w+)?(?:\s+([\s\S]*))?$/i.exec((text || "").trim());
  if (!match) return null;
  return (match[1] || match[2] || "").replace(/\s+/g, " ").trim().slice(0, MAX_QUERY);
}

/**
 * Lê o texto de um botão (ver src/u23scout/buttons.py).
 * @param {string} data callback_data do botão.
 * @returns {{action: string, id: string}|null} null se não for um botão deste bot.
 */
export function parseButton(data) {
  const match = /^(version|reject):([0-9a-f]{12})$/.exec(data || "") || /^(performance):(\d{1,12})$/.exec(data || "");
  return match && { action: match[1], id: match[2] };
}

/**
 * Copy da mensagem em que se tocou: está na ligação do botão «Publicar no X».
 * @param {object} message Mensagem com os botões.
 * @returns {string} "" se a mensagem não tiver esse botão.
 */
export function sharedCopy(message) {
  const buttons = (message.reply_markup?.inline_keyboard || []).flat();
  const url = buttons.find((button) => button.url?.startsWith(SHARE_URL))?.url;
  return url ? (new URL(url).searchParams.get("text") || "").slice(0, MAX_COPY) : "";
}

/**
 * Trata o toque num botão: acorda o workflow e mostra logo um aviso curto no Telegram.
 * @param {object} callback callback_query recebido.
 * @param {object} env Variáveis e segredos do Worker.
 * @returns {Promise<Response>}
 */
async function pressed(callback, env) {
  const button = parseButton(callback.data);
  if (!button) return new Response("ok");
  const copy = button.action === "reject" ? "" : sharedCopy(callback.message);
  const previous = copy ? { previous: copy } : {}; // a nova versão tem de ser diferente desta
  const accepted = button.action === "performance"
    ? await dispatch(env, env.GITHUB_WORKFLOW, { query: button.id, ...previous })
    : await dispatch(env, BUTTONS_WORKFLOW, { action: button.action, post: button.id, ...previous });
  const text = button.action === "reject"
    ? "👎 A registar. Confirmo no chat daqui a pouco."
    : "✍️ A escrever outra versão. Chega daqui a uns minutos.";
  return Response.json({
    method: "answerCallbackQuery", callback_query_id: callback.id,
    ...(accepted ? { text } : { text: GITHUB_DOWN, show_alert: true }),
  });
}

/**
 * Responde no chat através da própria resposta ao webhook (não precisa do token do bot).
 * @param {object} message Mensagem recebida: a resposta vai para o mesmo chat e o mesmo tópico.
 * @param {string} text Texto a enviar.
 * @returns {Response}
 */
function reply(message, text) {
  const thread = message.message_thread_id;
  return Response.json({
    method: "sendMessage", chat_id: message.chat.id, text, ...(thread ? { message_thread_id: thread } : {}),
  });
}

/**
 * Acorda o workflow no GitHub.
 * @param {object} env Variáveis e segredos do Worker.
 * @param {string} workflow Nome do ficheiro do workflow.
 * @param {object} inputs Valores do workflow_dispatch.
 * @returns {Promise<boolean>} true se o GitHub aceitou.
 */
async function dispatch(env, workflow, inputs) {
  const url = `https://api.github.com/repos/${env.GITHUB_REPO}/actions/workflows/${workflow}/dispatches`;
  try {
    const response = await fetch(url, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${env.GITHUB_TOKEN}`,
        Accept: "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
        "User-Agent": "u23-scout-worker",
      },
      body: JSON.stringify({ ref: env.GITHUB_REF, inputs }),
    });
    if (!response.ok) console.error("GitHub", response.status, await response.text());
    return response.ok;
  } catch (error) {
    console.error("GitHub", error);
    return false;
  }
}

export default {
  /** Trata um pedido: só aceita o Telegram (segredo do webhook) e só responde ao chat configurado. */
  async fetch(request, env) {
    const secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token");
    if (request.method !== "POST" || !env.TELEGRAM_WEBHOOK_SECRET || secret !== env.TELEGRAM_WEBHOOK_SECRET) {
      return new Response("Forbidden", { status: 403 });
    }
    // Daqui para a frente responde sempre 200: com outro código o Telegram repetia a mensagem.
    const update = await request.json().catch(() => ({}));
    const callback = update.callback_query;
    const message = callback ? callback.message : update.message || update.channel_post;
    if (!message || String(message.chat.id) !== String(env.TELEGRAM_CHAT_ID)) return new Response("ok");
    if (callback) return pressed(callback, env);
    const query = parseCommand(message.text);
    if (query === null) return new Response("ok");
    if (!query) return reply(message, USAGE);
    return (await dispatch(env, env.GITHUB_WORKFLOW, { query }))
      ? reply(message, "🔎 A procurar o último jogo. O copy chega dentro de 1 a 3 minutos.")
      : reply(message, GITHUB_DOWN);
  },
};
