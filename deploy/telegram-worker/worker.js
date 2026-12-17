/**
 * Recebe as mensagens e os botões do bot do Telegram e acorda o workflow certo no GitHub: o do comando (ver COMMANDS)
 * ou, nos botões «Outra versão» e «Não interessa» de uma história guardada, buttons.yml.
 *
 * Variáveis (wrangler.toml): GITHUB_REPO, GITHUB_WORKFLOW, GITHUB_REF.
 * Segredos (setup.sh): TELEGRAM_CHAT_ID, TELEGRAM_WEBHOOK_SECRET, GITHUB_TOKEN.
 */

/** Workflow do /season: fica no código para não obrigar a criar uma variável no painel da Cloudflare. */
const SEASON_WORKFLOW = "season.yml";
/** Workflow do /last3games, /last4games e /last5games: o número de jogos segue em "games". */
const LAST_GAMES_WORKFLOW = "last-games.yml";
/** Comandos do bot: o workflow que cada um acorda, o que se responde logo no chat e outros valores do workflow. */
const COMMANDS = new Map([
  ["performance", { workflow: (env) => env.GITHUB_WORKFLOW, started: "🔎 A procurar o último jogo." }],
  ["season", { workflow: () => SEASON_WORKFLOW, started: "📊 A ler os números da época." }],
  ...["3", "4", "5"].map((games) => [`last${games}games`, {
    workflow: () => LAST_GAMES_WORKFLOW, started: `📅 A ler os últimos ${games} jogos na liga.`, inputs: { games },
  }]),
]);
/** "/comando nome do jogador" ou "/comando_id", com ou sem "@NomeDoBot". */
const COMMAND = /^\/([a-z][a-z0-9]*)(?:_(\d+))?(?:@\w+)?(?:\s+([\s\S]*))?$/i;
const MAX_QUERY = 80;
const BUTTONS_WORKFLOW = "buttons.yml";
const SHARE_URL = "https://x.com/intent/post?";
const MAX_COPY = 4000;
const GITHUB_DOWN = "⚠️ Não consegui acordar o GitHub. O token pode ter expirado.";

/**
 * Lê o comando de uma mensagem.
 * @param {string} text Texto da mensagem.
 * @returns {{name: string, query: string}|null} Comando e nome ou id do jogador ("" se faltar); null se não for um
 *   dos COMMANDS.
 */
export function parseCommand(text) {
  const match = COMMAND.exec((text || "").trim());
  const name = match?.[1].toLowerCase();
  if (!COMMANDS.has(name)) return null;
  return { name, query: (match[2] || match[3] || "").replace(/\s+/g, " ").trim().slice(0, MAX_QUERY) };
}

/**
 * Lê o texto de um botão (ver src/u23scout/buttons.py).
 * @param {string} data callback_data do botão.
 * @returns {{action: string, id: string}|null} null se não for um botão deste bot.
 */
export function parseButton(data) {
  const stored = /^(version|reject):([0-9a-f]{12})$/.exec(data || "");
  const command = /^([a-z][a-z0-9]*):(\d{1,12})$/.exec(data || "");
  const match = stored || (command && COMMANDS.has(command[1]) ? command : null);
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
  const command = COMMANDS.get(button.action); // resposta a um comando: repete-o com o id do jogador
  const accepted = command
    ? await dispatch(env, command.workflow(env), { query: button.id, ...command.inputs, ...previous })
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
 * Acorda um workflow no GitHub.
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
    const command = parseCommand(message.text);
    if (!command) return new Response("ok");
    const { name, query } = command;
    if (!query) return reply(message, `Escreve o nome do jogador a seguir ao comando. Exemplo: /${name} Lamine Yamal`);
    const { workflow, started, inputs } = COMMANDS.get(name);
    return (await dispatch(env, workflow(env), { query, ...inputs }))
      ? reply(message, `${started} O copy chega dentro de 1 a 3 minutos.`)
      : reply(message, GITHUB_DOWN);
  },
};
