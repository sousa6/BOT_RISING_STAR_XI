/** Testes do Worker (node --test): comandos, botões, segurança e chamada ao GitHub. */
import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import worker, { parseCommand } from "./worker.js";

const ENV = {
  TELEGRAM_CHAT_ID: "42", TELEGRAM_WEBHOOK_SECRET: "s3cret", GITHUB_TOKEN: "gh",
  GITHUB_REPO: "o/r", GITHUB_WORKFLOW: "performance.yml", GITHUB_REF: "main",
};
const realFetch = globalThis.fetch;
afterEach(() => { globalThis.fetch = realFetch; });

/** Simula o GitHub e devolve a lista de chamadas recebidas. */
function github(status = 204) {
  const calls = [];
  globalThis.fetch = async (url, init) => {
    calls.push({ url, body: JSON.parse(init.body) });
    return new Response(null, { status });
  };
  return calls;
}

/** Envia uma mensagem ao Worker. */
function send(text, { chat = 42, secret = "s3cret", env = ENV, kind = "message" } = {}) {
  return worker.fetch(new Request("https://w.dev/", {
    method: "POST", headers: { "X-Telegram-Bot-Api-Secret-Token": secret },
    body: JSON.stringify({ [kind]: { chat: { id: chat }, text } }),
  }), env);
}

test("lê o nome, o id e o nome do bot", () => {
  assert.equal(parseCommand("/performance Lamine  Yamal"), "Lamine Yamal");
  assert.equal(parseCommand("/performance@MeuBot João Neves"), "João Neves");
  assert.equal(parseCommand("/performance_1467236"), "1467236");
  assert.equal(parseCommand("/performance_1467236@MeuBot"), "1467236");
  assert.equal(parseCommand("/performance"), "");
  for (const other of ["/performances x", "/search x", "olá", undefined]) assert.equal(parseCommand(other), null);
});

test("acorda o workflow com o jogador e confirma no chat", async () => {
  for (const kind of ["message", "channel_post"]) {
    const calls = github();
    const answer = await (await send("/performance Endrick", { kind })).json();
    assert.equal(calls.length, 1);
    assert.equal(calls[0].url, "https://api.github.com/repos/o/r/actions/workflows/performance.yml/dispatches");
    assert.deepEqual(calls[0].body, { ref: "main", inputs: { query: "Endrick" } });
    assert.equal(answer.method, "sendMessage");
  }
});

test("recusa pedidos sem o segredo, também quando ele não está configurado", async () => {
  const calls = github();
  assert.equal((await send("/performance X", { secret: "errado" })).status, 403);
  assert.equal((await send("/performance X", { secret: "", env: { ...ENV, TELEGRAM_WEBHOOK_SECRET: "" } })).status, 403);
  assert.equal(calls.length, 0);
});

test("ignora outros chats e outras mensagens", async () => {
  const calls = github();
  assert.equal(await (await send("/performance X", { chat: 7 })).text(), "ok");
  assert.equal(await (await send("olá")).text(), "ok");
  assert.equal(calls.length, 0);
});

test("sem nome explica o uso; com o GitHub a recusar, avisa", async () => {
  const calls = github(401);
  assert.match((await (await send("/performance")).json()).text, /Exemplo/);
  assert.equal(calls.length, 0);
  assert.match((await (await send("/performance X")).json()).text, /token/);
});

test("responde no tópico onde o comando foi escrito", async () => {
  github();
  const request = (message) => worker.fetch(new Request("https://w.dev/", {
    method: "POST", headers: { "X-Telegram-Bot-Api-Secret-Token": "s3cret" }, body: JSON.stringify({ message }),
  }), ENV).then((response) => response.json());
  assert.equal((await request({ chat: { id: 42 }, text: "/performance X", message_thread_id: 9 })).message_thread_id, 9);
  assert.equal("message_thread_id" in (await request({ chat: { id: 42 }, text: "/performance X" })), false);
});

const ID = "6761f2a39f3c";
const COPY = "🇪🇸💥 𝗬𝗔𝗠𝗔𝗟 (𝟭𝟵) vs Getafe:\n\n• 100% Passes + 1 & more\n\nSTARBOY ⭐";
const SHARE = { text: "Publicar no X", url: `https://x.com/intent/post?text=${encodeURIComponent(COPY)}` };

/** Envia ao Worker o toque num botão; por omissão, a mensagem traz também o botão «Publicar no X». */
function press(data, { chat = 42, secret = "s3cret", message = {}, buttons = [[SHARE], [{ text: "b", callback_data: data }]] } = {}) {
  return worker.fetch(new Request("https://w.dev/", {
    method: "POST", headers: { "X-Telegram-Bot-Api-Secret-Token": secret },
    body: JSON.stringify({ callback_query: { id: "cb1", data, message: message && {
      chat: { id: chat }, text: "/performance X", reply_markup: { inline_keyboard: buttons }, ...message } } }),
  }), ENV);
}

test("«Outra versão» acorda o buttons.yml com o copy da mensagem e avisa logo", async () => {
  const calls = github();
  const answer = await (await press(`version:${ID}`)).json();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "https://api.github.com/repos/o/r/actions/workflows/buttons.yml/dispatches");
  assert.deepEqual(calls[0].body, { ref: "main", inputs: { action: "version", post: ID, previous: COPY } });
  assert.equal(answer.method, "answerCallbackQuery");
  assert.equal(answer.callback_query_id, "cb1");
  assert.match(answer.text, /outra versão/);
  assert.ok(answer.text.length <= 200);
});

test("«Não interessa» só envia o id da história", async () => {
  const calls = github();
  assert.match((await (await press(`reject:${ID}`)).json()).text, /registar/);
  assert.deepEqual(calls[0].body.inputs, { action: "reject", post: ID });
});

test("«Outra versão» de um /performance repete o comando com o id do jogador", async () => {
  const calls = github();
  await press("performance:1467236");
  assert.match(calls[0].url, /\/performance\.yml\/dispatches$/);
  assert.deepEqual(calls[0].body.inputs, { query: "1467236", previous: COPY });
});

test("sem o botão do X (ou com a mensagem inacessível) segue sem o copy anterior", async () => {
  const calls = github();
  await press(`version:${ID}`, { buttons: [[{ text: "b", callback_data: "x" }]] });
  await press(`version:${ID}`, { message: { reply_markup: undefined } });
  for (const call of calls) assert.deepEqual(call.body.inputs, { action: "version", post: ID });
  assert.equal(calls.length, 2);
});

test("botões: recusa sem segredo e ignora outros chats e textos desconhecidos", async () => {
  const calls = github();
  assert.equal((await press(`version:${ID}`, { secret: "errado" })).status, 403);
  assert.equal(await (await press(`version:${ID}`, { chat: 7 })).text(), "ok");
  assert.equal(await (await press(`version:${ID}`, { message: null })).text(), "ok");
  for (const data of ["", undefined, "version:", `version:${ID}0`, `delete:${ID}`, "version:../../x", "performance:abc"]) {
    assert.equal(await (await press(data)).text(), "ok");
  }
  assert.equal(calls.length, 0);
});

test("botões: com o GitHub a recusar, mostra um alerta", async () => {
  github(401);
  const answer = await (await press(`reject:${ID}`)).json();
  assert.match(answer.text, /token/);
  assert.equal(answer.show_alert, true);
});
