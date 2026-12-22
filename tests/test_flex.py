"""Modo Flex: metade do preço nas execuções automáticas, com regresso ao modo normal quando falha ou demora."""

import json
import logging
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import openai
import pytest

from u23scout.config import load_settings
from u23scout.flex import FlexConfig, FlexTier
from u23scout.llm import LLMClient, LLMError, LLMResponseError, llm_stage
from u23scout.main import build_command_tools, build_llm, build_pipeline

try:
    import httpx2 as httpx  # versões recentes do SDK da OpenAI
except ImportError:
    import httpx

ROOT = Path(__file__).resolve().parents[1]
REQUEST = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")


def api_error(kind, status, message="erro"):
    """Erro da API com o código HTTP indicado."""
    return kind(message, response=httpx.Response(status, request=REQUEST), body=None)


def answer(content='{"ok": true}', tier="default"):
    """Resposta da API com os tokens gastos."""
    usage = SimpleNamespace(prompt_tokens=1000, completion_tokens=500,
                            prompt_tokens_details=SimpleNamespace(cached_tokens=800),
                            completion_tokens_details=SimpleNamespace(reasoning_tokens=400))
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))], usage=usage,
                           service_tier=tier)


class FakeApi:
    """API falsa: cada pedido Flex consome uma resposta de `flex` (exceção ou resposta) e avança o relógio."""

    def __init__(self, *flex, seconds=1.0):
        self.flex, self.seconds, self.now = list(flex), seconds, 0.0
        self.tiers, self.options = [], []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def with_options(self, **options):
        self.options.append(options)
        return self

    def create(self, **request):
        self.tiers.append(request.get("service_tier"))
        if request.get("service_tier") != "flex":
            return answer()
        self.now += self.seconds
        reply = self.flex.pop(0) if self.flex else answer(tier="flex")
        if isinstance(reply, Exception):
            raise reply
        return reply


def client(api, **limits):
    """LLMClient com o Flex ligado e o relógio da API falsa."""
    return LLMClient("k", "m", client=api, flex=FlexTier(FlexConfig(enabled=True, **limits), clock=lambda: api.now))


def test_flex_answers_without_a_normal_request():
    api = FakeApi()
    assert client(api).json("s", "u") == {"ok": True}
    assert api.tiers == ["flex"]
    assert api.options == [{"timeout": 120, "max_retries": 0}]


@pytest.mark.parametrize("error", [
    api_error(openai.RateLimitError, 429, "Resource unavailable"),
    api_error(openai.InternalServerError, 503),
    openai.APITimeoutError(request=REQUEST),
    openai.APIConnectionError(request=REQUEST),
    api_error(openai.BadRequestError, 400, "Invalid service_tier argument"),
])
def test_failed_flex_request_is_repeated_in_normal_mode(error):
    api = FakeApi(error)
    assert client(api).json("s", "u") == {"ok": True}
    assert api.tiers == ["flex", None]


@pytest.mark.parametrize("error", [
    api_error(openai.AuthenticationError, 401),
    api_error(openai.BadRequestError, 400, "Unsupported value: temperature"),
])
def test_errors_the_normal_mode_would_also_give_are_not_repeated(error):
    api = FakeApi(error)
    with pytest.raises(LLMError):
        client(api).json("s", "u")
    assert api.tiers == ["flex"]


def test_failure_in_both_modes_is_an_llm_error():
    no_credits = api_error(openai.RateLimitError, 429, "You have no credits remaining")
    api = FakeApi(no_credits)
    normal = api.create

    def create(**request):
        if request.get("service_tier") != "flex":
            raise no_credits
        return normal(**request)

    api.chat.completions.create = create
    with pytest.raises(LLMError, match="no credits") as failure:
        client(api).json("s", "u")
    assert not isinstance(failure.value, LLMResponseError)


def test_run_stops_using_flex_when_its_time_is_spent():
    api = FakeApi(seconds=100)
    llm = client(api, timeout_seconds=120, max_seconds_per_run=250)
    for _ in range(5):
        llm.json("s", "u")
    assert api.tiers == ["flex", "flex", "flex", None, None]
    assert [o["timeout"] for o in api.options] == [120, 120, 50]  # o último só tem o tempo que resta


def test_failed_flex_requests_also_spend_the_time_of_the_run():
    timeout = openai.APITimeoutError(request=REQUEST)
    api = FakeApi(timeout, timeout, seconds=120)
    llm = client(api, timeout_seconds=120, max_seconds_per_run=240)
    for _ in range(3):
        llm.json("s", "u")
    assert api.tiers == ["flex", None, "flex", None, None]


def test_without_flex_requests_are_unchanged():
    api = FakeApi()
    LLMClient("k", "m", client=api).json("s", "u")
    assert api.tiers == [None] and api.options == []


def test_log_shows_stage_mode_and_tokens(caplog):
    caplog.set_level(logging.INFO, "u23scout")
    llm = client(FakeApi(answer(tier="flex"), api_error(openai.RateLimitError, 429)))
    with llm_stage("triagem"):
        llm.json("s", "u")
    llm.json("s", "u")
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("LLM ")]
    assert lines[0].startswith("LLM triagem: modo=flex tempo=")
    assert lines[0].endswith("entrada=1000 cache=800 saida=500 raciocinio=400")
    assert lines[1].startswith("LLM outros: modo=normal ")


def test_real_sdk_sends_the_tier_and_falls_back():
    """Com o SDK verdadeiro e só a rede simulada: o Flex recusado uma vez passa logo ao modo normal."""
    bodies = []

    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        if body.get("service_tier") == "flex":
            return httpx.Response(429, json={"error": {"message": "Resource unavailable", "code": "x"}})
        message = {"role": "assistant", "content": '{"ok": true}'}
        return httpx.Response(200, json={
            "id": "1", "object": "chat.completion", "created": 1, "model": "m", "service_tier": "default",
            "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}})

    sdk = openai.OpenAI(api_key="k", http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    llm = LLMClient("k", "m", client=sdk, reasoning_effort="xhigh", flex=FlexTier(FlexConfig(enabled=True)))
    assert llm.json("s", "u") == {"ok": True}
    assert [b.get("service_tier") for b in bodies] == ["flex", None]
    assert all(b["reasoning_effort"] == "xhigh" and b["model"] == "m" for b in bodies)


# ---------- quem usa o Flex ----------

@pytest.fixture
def settings(monkeypatch):
    """Definições do config.yaml do projeto, com uma chave falsa."""
    for name in ("LLM_BASE_URL", "LLM_MODEL", "LLM_REASONING_EFFORT"):
        monkeypatch.setenv(name, "")
    monkeypatch.setenv("LLM_API_KEY", "k")
    return load_settings(ROOT / "config.yaml")


def test_automatic_runs_use_flex_and_commands_do_not(settings):
    settings = replace(settings, llm_flex=FlexConfig(enabled=True))
    assert build_pipeline(settings, dry_run=True).analyst.llm.flex is not None
    _, _, publisher, _ = build_command_tools(settings, dry_run=True, preview_dir=None)
    assert publisher.copywriter.llm.flex is None


def test_flex_is_only_for_openai_and_can_be_turned_off(settings):
    other_api = replace(settings, llm_flex=FlexConfig(enabled=True), llm_base_url="https://openrouter.ai/api/v1")
    assert build_llm(other_api, background=True).flex is None
    turned_off = replace(settings, llm_flex=FlexConfig.from_dict({"enabled": False}))
    assert build_llm(turned_off, background=True).flex is None


def test_config_reads_the_limits():
    assert FlexConfig.from_dict({"enabled": True, "timeout_seconds": 60}) == FlexConfig(True, 60, 300)
