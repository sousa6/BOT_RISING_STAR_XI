/** Testes do Worker (node --test): comandos, segurança e chamada ao GitHub. */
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
  for (const name of ["performance", "season"]) {
    assert.deepEqual(parseCommand(`/${name} Lamine  Yamal`), { name, query: "Lamine Yamal" });
    assert.deepEqual(parseCommand(`/${name}@MeuBot João Neves`), { name, query: "João Neves" });
    assert.deepEqual(parseCommand(`/${name}_1467236`), { name, query: "1467236" });
    assert.deepEqual(parseCommand(`/${name}_1467236@MeuBot`), { name, query: "1467236" });
    assert.deepEqual(parseCommand(`/${name}`), { name, query: "" });
  }
  assert.equal(parseCommand("/Season Pedri").name, "season");
  const others = ["/performances x", "/seasonx", "/season_x", "/search x", "/constructor x", "olá", "", undefined];
  for (const other of others) assert.equal(parseCommand(other), null);
});

test("cada comando acorda o seu workflow com o jogador e confirma no chat", async () => {
  const commands = [["performance", "performance.yml", /último jogo/], ["season", "season.yml", /época/]];
  for (const [name, workflow, text] of commands) {
    for (const kind of ["message", "channel_post"]) {
      const calls = github();
      const answer = await (await send(`/${name} Endrick`, { kind })).json();
      assert.equal(calls.length, 1);
      assert.equal(calls[0].url, `https://api.github.com/repos/o/r/actions/workflows/${workflow}/dispatches`);
      assert.deepEqual(calls[0].body, { ref: "main", inputs: { query: "Endrick" } });
      assert.equal(answer.method, "sendMessage");
      assert.match(answer.text, text);
    }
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
  assert.match((await (await send("/performance")).json()).text, /Exemplo: \/performance /);
  assert.match((await (await send("/season")).json()).text, /Exemplo: \/season /);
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
