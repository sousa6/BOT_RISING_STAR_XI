"""Cliente LLM compatível com a API da OpenAI (OpenAI, OpenRouter, Groq, Azure, etc.)."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from openai import OpenAI, OpenAIError

from .flex import FlexTier
from .health import COUNTERS, LLM_CALLS

log = logging.getLogger(__name__)

_STAGE: ContextVar[str] = ContextVar("llm_stage", default="outros")


@contextmanager
def llm_stage(name: str) -> Iterator[None]:
    """Diz a que etapa pertencem os pedidos feitos lá dentro (só para o registo de tempos e tokens)."""
    token = _STAGE.set(name)
    try:
        yield
    finally:
        _STAGE.reset(token)


class LLMError(RuntimeError):
    """Erro irrecuperável ao chamar o LLM."""


class LLMResponseError(LLMError):
    """O LLM respondeu, mas a resposta não serve: é um problema deste pedido, não da API."""


def describe_usage(response: object, seconds: float) -> str:
    """Modo usado, duração (com a espera por um Flex falhado) e tokens de uma resposta, para o log.

    Nem todas as APIs compatíveis indicam os tokens ou o modo: o que faltar aparece como 0 ou "normal".
    """
    usage = getattr(response, "usage", None)
    cached = getattr(getattr(usage, "prompt_tokens_details", None), "cached_tokens", None) or 0
    reasoning = getattr(getattr(usage, "completion_tokens_details", None), "reasoning_tokens", None) or 0
    tier = getattr(response, "service_tier", None)
    return (f"modo={'normal' if tier in (None, 'default', 'auto') else tier} tempo={seconds:.1f}s "
            f"entrada={getattr(usage, 'prompt_tokens', None) or 0} cache={cached} "
            f"saida={getattr(usage, 'completion_tokens', None) or 0} raciocinio={reasoning}")


class LLMClient:
    """Envia prompts e devolve respostas JSON já interpretadas."""

    def __init__(self, api_key: str, model: str, base_url: str | None = None, retries: int = 2,
                 reasoning_effort: str | None = None, client: OpenAI | None = None,
                 flex: FlexTier | None = None) -> None:
        """Cria o cliente.

        Args:
            api_key: Chave da API.
            model: Nome do modelo.
            base_url: Endpoint alternativo compatível com OpenAI (opcional).
            retries: Tentativas extra quando a resposta não é JSON válido.
            reasoning_effort: Nível de raciocínio dos modelos que o têm ("none", "low", "medium", "high",
                "xhigh"); None para modelos sem raciocínio.
            client: Cliente já criado (substituível nos testes).
            flex: Modo Flex (metade do preço, mais lento); None para usar sempre o modo normal.
        """
        if client is None:
            client = OpenAI(api_key=api_key, base_url=base_url) if base_url else OpenAI(api_key=api_key)
        self.client = client
        self.model = model
        self.retries = retries
        self.reasoning_effort = reasoning_effort
        self.flex = flex

    def _sampling(self, temperature: float) -> dict:
        """Parâmetros de geração conforme o tipo de modelo.

        Os modelos de raciocínio recusam uma temperatura diferente da por omissão (erro 400): com eles envia-se
        o nível de raciocínio e não a temperatura.
        """
        if self.reasoning_effort:
            return {"reasoning_effort": self.reasoning_effort}
        return {"temperature": temperature}

    def _create(self, request: dict) -> object:
        """Faz um pedido, no Flex se estiver ligado e disponível, e regista o tempo e os tokens gastos."""
        start = time.monotonic()
        response = self.flex.create(self.client, request) if self.flex else None
        if response is None:
            response = self.client.chat.completions.create(**request)
        log.info("LLM %s: %s", _STAGE.get(), describe_usage(response, time.monotonic() - start))
        return response

    def json(self, system: str, user: str, temperature: float = 0.2) -> dict:
        """Pede uma resposta em JSON.

        Args:
            system: Instruções de sistema.
            user: Mensagem do utilizador.
            temperature: Criatividade (baixa para extração, mais alta para copy); ignorada nos modelos de
                raciocínio.

        Returns:
            O objeto JSON devolvido pelo modelo.

        Raises:
            LLMError: se a API falhar.
            LLMResponseError: se o JSON continuar inválido após as tentativas.
        """
        last_error: Exception | None = None
        for _ in range(self.retries + 1):
            COUNTERS[LLM_CALLS] += 1
            try:
                response = self._create({
                    "model": self.model,
                    **self._sampling(temperature),
                    "response_format": {"type": "json_object"},
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                })
                return json.loads(response.choices[0].message.content or "{}")
            except json.JSONDecodeError as exc:
                last_error = exc
                log.warning("Resposta do LLM não é JSON válido; a repetir")
            except OpenAIError as exc:
                raise LLMError(str(exc)) from exc
        raise LLMResponseError(f"JSON inválido após {self.retries + 1} tentativas: {last_error}")
