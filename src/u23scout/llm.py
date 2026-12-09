"""Cliente LLM compatível com a API da OpenAI (OpenAI, OpenRouter, Groq, Azure, etc.)."""

from __future__ import annotations

import json
import logging

from openai import OpenAI, OpenAIError

log = logging.getLogger(__name__)


class LLMError(RuntimeError):
    """Erro irrecuperável ao chamar o LLM."""


class LLMClient:
    """Envia prompts e devolve respostas JSON já interpretadas."""

    def __init__(self, api_key: str, model: str, base_url: str | None = None, retries: int = 2) -> None:
        """Cria o cliente.

        Args:
            api_key: Chave da API.
            model: Nome do modelo.
            base_url: Endpoint alternativo compatível com OpenAI (opcional).
            retries: Tentativas extra quando a resposta não é JSON válido.
        """
        self.client = OpenAI(api_key=api_key, base_url=base_url) if base_url else OpenAI(api_key=api_key)
        self.model = model
        self.retries = retries

    def json(self, system: str, user: str, temperature: float = 0.2) -> dict:
        """Pede uma resposta em JSON.

        Args:
            system: Instruções de sistema.
            user: Mensagem do utilizador.
            temperature: Criatividade (baixa para extração, mais alta para copy).

        Returns:
            O objeto JSON devolvido pelo modelo.

        Raises:
            LLMError: se a API falhar ou o JSON continuar inválido após as tentativas.
        """
        last_error: Exception | None = None
        for _ in range(self.retries + 1):
            try:
                response = self.client.chat.completions.create(
                    model=self.model,
                    temperature=temperature,
                    response_format={"type": "json_object"},
                    messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                )
                return json.loads(response.choices[0].message.content or "{}")
            except json.JSONDecodeError as exc:
                last_error = exc
                log.warning("Resposta do LLM não é JSON válido; a repetir")
            except OpenAIError as exc:
                raise LLMError(str(exc)) from exc
        raise LLMError(f"JSON inválido após {self.retries + 1} tentativas: {last_error}")
