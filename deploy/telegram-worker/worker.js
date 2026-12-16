/**
 * Recebe as mensagens do bot do Telegram e, com um comando de COMMANDS, acorda o workflow dele no GitHub.
 *
 * Variáveis (wrangler.toml): GITHUB_REPO, GITHUB_WORKFLOW, GITHUB_REF.
 * Segredos (setup.sh): TELEGRAM_CHAT_ID, TELEGRAM_WEBHOOK_SECRET, GITHUB_TOKEN.
 */

/** Workflow do /season: fica no código para não obrigar a criar uma variável no painel da Cloudflare. */
const SEASON_WORKFLOW = "season.yml";
/** Comandos do bot: o workflow que cada um acorda e o que se responde logo no chat. */
const COMMANDS = new Map([
  ["performance", { workflow: (env) => env.GITHUB_WORKFLOW, started: "🔎 A procurar o último jogo." }],
  ["season", { workflow: () => SEASON_WORKFLOW, started: "📊 A ler os números da época." }],
]);
/** "/comando nome do jogador" ou "/comando_id", com ou sem "@NomeDoBot". */
const COMMAND = /^\/([a-z]+)(?:_(\d+))?(?:@\w+)?(?:\s+([\s\S]*))?$/i;
const MAX_QUERY = 80;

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
 * @param {string} workflow Ficheiro do workflow ("season.yml").
 * @param {object} inputs Parâmetros do workflow.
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
    const message = update.message || update.channel_post;
    if (!message || String(message.chat.id) !== String(env.TELEGRAM_CHAT_ID)) return new Response("ok");
    const command = parseCommand(message.text);
    if (!command) return new Response("ok");
    const { name, query } = command;
    if (!query) return reply(message, `Escreve o nome do jogador a seguir ao comando. Exemplo: /${name} Lamine Yamal`);
    const { workflow, started } = COMMANDS.get(name);
    return (await dispatch(env, workflow(env), { query }))
      ? reply(message, `${started} O copy chega dentro de 1 a 3 minutos.`)
      : reply(message, "⚠️ Não consegui acordar o GitHub. O token pode ter expirado.");
  },
};
