from abc import ABC, abstractmethod
from enum import Enum
import json
import copy
import time
import logging

from openai import OpenAI
from google.genai import Client as GenAIClient
from google.genai import types
from openai.types.chat import ChatCompletionMessageParam
from groq import Groq as GroqClient

type ContentType = str | dict

log = logging.getLogger(__name__)


class STATUS(Enum):
    AVAILABLE = 0
    COOLING_DOWN = 1


class Failure(Enum):
    RATE_LIMITED = 0   # 429: wait it out
    TRANSIENT = 1      # 5xx / network: short wait
    OTHER = 2          # 400s, bad output: maybe just this input


def classify(e: BaseException) -> tuple[Failure, float | None]:
    code = getattr(e, "status_code", None) or getattr(e, "code", None)
    if code == 429:
        retry_after = None
        headers = getattr(getattr(e, "response", None), "headers", None)
        if headers:
            try:
                retry_after = float(headers.get("retry-after"))
            except (TypeError, ValueError):
                pass
        return Failure.RATE_LIMITED, retry_after
    if (isinstance(code, int) and (code >= 500 or code in (408, 409))) or \
       type(e).__name__ in {"APIConnectionError", "APITimeoutError"} or \
       isinstance(e, (ConnectionError, TimeoutError)):
        return Failure.TRANSIENT, None
    return Failure.OTHER, None


def _strictify(schema: dict) -> dict:
    """Make a JSON schema valid for strict structured outputs:
    every object gets additionalProperties=false and all properties required."""
    schema = copy.deepcopy(schema)

    def walk(node):
        if not isinstance(node, dict):
            return
        if node.get("type") == "object" or "properties" in node:
            props = node.setdefault("properties", {})
            node["additionalProperties"] = False
            node["required"] = list(props.keys())
            for sub in props.values():
                walk(sub)
        walk(node.get("items"))
        for key in ("anyOf", "allOf", "oneOf", "prefixItems"):
            for sub in node.get(key, []):
                walk(sub)
        for key in ("$defs", "definitions"):
            for sub in node.get(key, {}).values():
                walk(sub)

    walk(schema)
    return schema


class AllModelsFailedError(RuntimeError):
    def __init__(self, errors: list[tuple[str, BaseException]]):
        self.errors = errors
        detail = "; ".join(f"{name}: {type(e).__name__}: {e}" for name, e in errors)
        super().__init__(f"All {len(errors)} models failed. {detail}")


class DecisionModel[C](ABC):          # Python 3.12+ generic syntax
    def __init__(self, client: C, model: str):
        self.client = client
        self.model = model
        self._available_at = 0.0
        self._strikes = 0             # consecutive failures

    @abstractmethod
    def request(self, content: ContentType) -> str: ...

    @abstractmethod
    def setSystemRules(self, prompt: str, schema: dict) -> None: ...

    def _inputifyContent(self, content: ContentType) -> str:
        match content:
            case str():
                return content
            case dict():
                return json.dumps(content, indent=2)
            case _:
                raise NotImplementedError(
                    f"Unhandled content type: {type(content).__name__}"
                )

    @property
    def status(self) -> STATUS:
        if time.monotonic() >= self._available_at:
            return STATUS.AVAILABLE
        return STATUS.COOLING_DOWN

    def record_success(self) -> None:
        self._strikes = 0
        self._available_at = 0.0

    def record_failure(self, e: BaseException) -> None:
        kind, retry_after = classify(e)
        self._strikes += 1
        if kind is Failure.RATE_LIMITED:
            wait = retry_after or min(60 * 2 ** (self._strikes - 1), 3600)
        elif kind is Failure.TRANSIENT:
            wait = min(5 * 2 ** (self._strikes - 1), 300)
        else:
            # bad output / 400: don't punish until it keeps happening
            wait = 300 if self._strikes >= 3 else 0
        self._available_at = time.monotonic() + wait
        log.warning("%s failed (%s, strike %d), cooldown %.0fs: %r",
                    self.model, kind.name, self._strikes, wait, e)


class UnifiedDecisionModel:
    def __init__(self, models: list[DecisionModel], validate=None):
        self.models = models
        self.validate = validate  # optional: callable(str) that raises if output is bad

    def seconds_until_available(self) -> float:
        now = time.monotonic()
        return max(0.0, min(m._available_at for m in self.models) - now)

    def request(self, content: ContentType) -> str:
        errors: list[tuple[str, BaseException]] = []
        for mo in self.models:
            if mo.status is STATUS.COOLING_DOWN:
                errors.append((mo.model, RuntimeError("skipped: cooling down")))
                continue
            try:
                res = mo.request(content)
                if self.validate:
                    self.validate(res)
            except Exception as e:
                errors.append((mo.model, e))
                mo.record_failure(e)
                continue
            mo.record_success()
            return res
        raise AllModelsFailedError(errors)


class GenAIModel(DecisionModel[GenAIClient]):
    def __init__(self, client: GenAIClient, model: str):
        super().__init__(client, model)
        self.config: types.GenerateContentConfig | None = None

    def setSystemRules(self, prompt: str, schema: dict) -> None:
        self.config = types.GenerateContentConfig(
            system_instruction=prompt,
            response_mime_type="application/json",
            response_schema=schema,
            temperature=0,
        )

    def request(self, content: ContentType) -> str:
        res = self.client.models.generate_content(
            model=self.model,
            contents=self._inputifyContent(content),
            config=self.config,
        )

        if res.prompt_feedback and res.prompt_feedback.block_reason:
            raise RuntimeError(f"Prompt blocked: {res.prompt_feedback.block_reason}")
        if not res.candidates:
            raise RuntimeError("No candidates in response")

        reason = res.candidates[0].finish_reason
        if reason != types.FinishReason.STOP:
            raise RuntimeError(f"Generation did not finish normally: {reason}")
        if not res.text:
            raise RuntimeError(f"Empty response from model: {reason}")
        return res.text


class OpenAIModel(DecisionModel[OpenAI]):
    def __init__(self, client: OpenAI, model: str):
        super().__init__(client, model)
        self._system_prompt: str | None = None
        self._response_format: dict | None = None

    def setSystemRules(self, prompt: str, schema: dict) -> None:
        self._system_prompt = prompt
        self._response_format = {
            "type": "json_schema",
            "json_schema": {
                "name": "response",
                "schema": schema,
                "strict": True,
            },
        }

    def request(self, content: ContentType) -> str:
        messages: list[ChatCompletionMessageParam] = []
        if self._system_prompt:
            messages.append({"role": "system", "content": self._system_prompt})
        messages.append({"role": "user", "content": self._inputifyContent(content)})

        res = self.client.chat.completions.create(
            model=self.model,
            messages=messages,
            response_format=self._response_format,  # type: ignore[arg-type]
            temperature=0,
        )

        if not res.choices:
            raise RuntimeError("No choices in response")
        choice = res.choices[0]

        if choice.message.refusal:
            raise RuntimeError(f"Model refused: {choice.message.refusal}")
        if choice.finish_reason != "stop":
            raise RuntimeError(f"Generation did not finish normally: {choice.finish_reason}")
        if not choice.message.content:
            raise RuntimeError(f"Empty response from model: {choice.finish_reason}")
        return choice.message.content


class GroqModel(DecisionModel[GroqClient]):
    def __init__(self, client: GroqClient, model: str, strict: bool = True):
        super().__init__(client, model)
        self._system_prompt: str | None = None
        self._response_format: dict | None = None
        self._strict = strict

    def setSystemRules(self, prompt: str, schema: dict) -> None:
        self._system_prompt = prompt
        self._response_format = {
            "type": "json_schema",
            "json_schema": {
                "name": "response",
                "schema": _strictify(schema) if self._strict else schema,
                "strict": self._strict,
            },
        }

    def request(self, content: ContentType) -> str:
        messages = []
        if self._system_prompt:
            messages.append({"role": "system", "content": self._system_prompt})
        messages.append({"role": "user", "content": self._inputifyContent(content)})

        kwargs = {}
        if self._response_format:
            kwargs["response_format"] = self._response_format

        res = self.client.chat.completions.create(
            model=self.model,
            messages=messages,  # type: ignore[arg-type]
            temperature=0,
            **kwargs,
        )

        if not res.choices:
            raise RuntimeError("No choices in response")
        choice = res.choices[0]

        if choice.finish_reason != "stop":
            raise RuntimeError(f"Generation did not finish normally: {choice.finish_reason}")
        if not choice.message.content:
            raise RuntimeError(f"Empty response from model: {choice.finish_reason}")
        return choice.message.content
