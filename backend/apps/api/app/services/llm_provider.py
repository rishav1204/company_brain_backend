"""OpenAI + Anthropic client facade — every chat/JSON call routes through AI Gateway (Wave 6)."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from typing import Any

from app.core.config import settings
from app.services.ai_gateway.gateway import AIBudgetExceededError, ai_gateway
from app.services.ai_gateway.types import ExecutionClass, GatewayRequest
from app.services.llm_runtime import llm_runtime_guard
from app.services.metrics import metrics_store
from app.services.logger import log_event


def _provider_name() -> str:
    return (settings.llm_provider or "openai").strip().lower()


def _ai_master_enabled() -> bool:
    if not getattr(settings, "ai_enabled", True):
        return False
    return _provider_name() not in {"", "none", "off", "disabled", "false", "0"}



def _embedding_provider() -> str:
    return (getattr(settings, "embedding_provider", "openai") or "openai").strip().lower()


def _voyage_embedding(text: str, *, model: str) -> tuple[list[float], int]:
    """One text through the Voyage embeddings API. Returns (vector, tokens)."""
    import httpx

    resp = httpx.post(
        "https://api.voyageai.com/v1/embeddings",
        headers={"Authorization": f"Bearer {settings.voyage_api_key}"},
        json={
            "input": [text],
            "model": model,
            "output_dimension": int(settings.embedding_dimensions),
        },
        timeout=settings.llm_timeout_seconds,
    )
    resp.raise_for_status()
    body = resp.json()
    data = body.get("data") or []
    if not data:
        raise RuntimeError("Embedding response returned no data")
    return [float(x) for x in data[0]["embedding"]], int((body.get("usage") or {}).get("total_tokens") or 0)

class LlmProvider:
    """Multi-provider LLM facade (OpenAI chat/embed + Anthropic Messages)."""

    def __init__(self) -> None:
        self.openai_client = None
        self.anthropic_client = None
        self._init_openai()
        self._init_anthropic()

    def _init_openai(self) -> None:
        if not settings.openai_api_key:
            return
        try:
            from openai import OpenAI
        except ImportError:
            log_event("llm.openai.import_failed")
            return
        kwargs: dict = {"api_key": settings.openai_api_key}
        base_url = (settings.openai_base_url or "").strip()
        if base_url:
            kwargs["base_url"] = base_url
        else:
            os.environ.pop("OPENAI_BASE_URL", None)
        self.openai_client = OpenAI(**kwargs)

    def _init_anthropic(self) -> None:
        if not settings.anthropic_api_key:
            return
        try:
            from anthropic import Anthropic
        except ImportError:
            log_event("llm.anthropic.import_failed", detail="pip install anthropic")
            return
        kwargs: dict[str, Any] = {"api_key": settings.anthropic_api_key}
        # Always pass it: the SDK reads ANTHROPIC_BASE_URL itself and breaks on an empty value.
        kwargs["base_url"] = (getattr(settings, "anthropic_base_url", "") or "").strip() or "https://api.anthropic.com"
        self.anthropic_client = Anthropic(**kwargs)

    # Back-compat for older call sites that inspected .client
    @property
    def client(self) -> Any:
        if _provider_name() == "anthropic":
            return self.anthropic_client
        return self.openai_client

    @client.setter
    def client(self, value: Any) -> None:
        if _provider_name() == "anthropic":
            self.anthropic_client = value
        else:
            self.openai_client = value

    def is_ready(self) -> bool:
        """True when AI is on and the active chat provider has a client."""
        if not _ai_master_enabled():
            return False
        p = _provider_name()
        if p == "anthropic":
            return self.anthropic_client is not None
        if p == "openai":
            return self.openai_client is not None
        return False

    def embedding_ready(self) -> bool:
        if not getattr(settings, "ai_enabled", True):
            return False
        emb = _embedding_provider()
        if emb in {"none", "off", "disabled"}:
            return False
        if emb == "voyage":
            return bool(getattr(settings, "voyage_api_key", ""))
        return self.openai_client is not None

    def active_provider(self) -> str:
        if not self.is_ready():
            return "none"
        return _provider_name()

    def _default_chat_model(self) -> str:
        if _provider_name() == "anthropic":
            from app.services.ai_gateway.model_router import model_router

            # The router skips retired Claude ids that may still sit in .env.
            return model_router.aliases()["standard"]
        explicit = (getattr(settings, "ai_chat_model", "") or "").strip()
        return explicit or settings.openai_model or "gpt-4.1"

    def _invoke_chat(
        self,
        model: str,
        messages: list[dict],
        temperature: float,
        max_tokens: int | None,
    ) -> Any:
        """Gateway callback: returns OpenAI-shaped object with .choices and .usage."""
        if not _ai_master_enabled():
            raise RuntimeError("AI is disabled (AI_ENABLED=false or LLM_PROVIDER=none).")
        provider = _provider_name()
        # If model id clearly belongs to the other family, prefer matching client
        mid = (model or "").lower()
        if mid.startswith("claude") or provider == "anthropic":
            return self._invoke_anthropic(model, messages, temperature, max_tokens)
        return self._invoke_openai(model, messages, temperature, max_tokens)

    def _invoke_openai(
        self,
        model: str,
        messages: list[dict],
        temperature: float,
        max_tokens: int | None,
    ) -> Any:
        if not self.openai_client:
            raise RuntimeError("OpenAI is not configured. Set OPENAI_API_KEY.")
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "timeout": settings.llm_timeout_seconds,
        }
        if max_tokens:
            kwargs["max_tokens"] = max_tokens
        return self.openai_client.chat.completions.create(**kwargs)

    def _invoke_anthropic(
        self,
        model: str,
        messages: list[dict],
        temperature: float,
        max_tokens: int | None,
    ) -> Any:
        if not self.anthropic_client:
            raise RuntimeError("Anthropic is not configured. Set ANTHROPIC_API_KEY.")
        system_parts: list[str] = []
        anth_messages: list[dict[str, Any]] = []
        for m in messages:
            role = (m.get("role") or "user").lower()
            content = m.get("content") or ""
            if role == "system":
                system_parts.append(str(content))
            elif role == "assistant":
                anth_messages.append({"role": "assistant", "content": str(content)})
            else:
                anth_messages.append({"role": "user", "content": str(content)})
        if not anth_messages:
            anth_messages = [{"role": "user", "content": ""}]
        # Anthropic requires alternating user/assistant; collapse leading assistant if any
        if anth_messages[0]["role"] != "user":
            anth_messages.insert(0, {"role": "user", "content": "(continue)"})

        chosen = model or self._default_chat_model()
        kwargs: dict[str, Any] = {
            "model": chosen,
            "messages": anth_messages,
            "max_tokens": int(max_tokens or 4096),
            "timeout": settings.llm_timeout_seconds,
        }
        if _is_claude5(chosen):
            # 5.x rejects sampling params and always thinks: a small cap could leave no text, so floor it
            # and keep these single-shot writing calls at low effort.
            kwargs["max_tokens"] = max(kwargs["max_tokens"], 4096)
            kwargs["output_config"] = {"effort": "low"}
        else:
            kwargs["temperature"] = temperature
        if system_parts:
            kwargs["system"] = "\n\n".join(system_parts)
        response = self.anthropic_client.messages.create(**kwargs)
        text_parts: list[str] = []
        for block in getattr(response, "content", None) or []:
            t = getattr(block, "text", None)
            if t:
                text_parts.append(str(t))
        text = "".join(text_parts)
        usage = getattr(response, "usage", None)
        prompt_tokens = int(getattr(usage, "input_tokens", 0) or 0) if usage else 0
        completion_tokens = int(getattr(usage, "output_tokens", 0) or 0) if usage else 0
        # Normalize to OpenAI-like shape so AI Gateway stays provider-agnostic
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
            usage=SimpleNamespace(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=prompt_tokens + completion_tokens,
            ),
            model=getattr(response, "model", model),
            provider="anthropic",
        )

    def converse(self, messages: list[dict], tools: list[dict], *, tier: str = "strong", on_text=None) -> dict:
        """One Anthropic tool-use turn. Messages keep native content blocks (tool_use / tool_result).

        Returns text, tool_calls (dotted names), the assistant content blocks to append verbatim,
        stop_reason and tokens. Raises if the provider is down. Does not cache the reply.
        With on_text, the reply is streamed and on_text gets each text delta as it arrives.
        """
        if not self.anthropic_client and _provider_name() == "anthropic":
            raise RuntimeError("Anthropic is not configured. Set ANTHROPIC_API_KEY.")
        if not _ai_master_enabled():
            raise RuntimeError("AI is disabled.")
        if self.anthropic_client is None:
            raise RuntimeError("No chat client is configured for tool use.")
        from app.services.ai_gateway.model_router import model_router

        aliases = model_router.aliases()
        copilot = (getattr(settings, "copilot_model", "") or "").strip() if tier == "strong" else ""
        model = copilot or aliases.get("strong" if tier == "strong" else "cheap") or self._default_chat_model()
        system_text = ""
        anth_messages: list[dict[str, Any]] = []
        for message in messages:
            role = (message.get("role") or "user").lower()
            content = message.get("content")
            if role == "system":
                system_text = str(content or "")
                continue
            if isinstance(content, list):
                content = [_to_api_block(block) for block in content]
            else:
                content = str(content or "")
            anth_messages.append({"role": "assistant" if role == "assistant" else "user", "content": content})
        if not anth_messages or anth_messages[0]["role"] != "user":
            anth_messages.insert(0, {"role": "user", "content": "(continue)"})
        anth_tools: list[dict[str, Any]] = []
        for tool in tools:
            if tool.get("type"):
                anth_tools.append(dict(tool))  # server tool (e.g. tool search): sent as declared
                continue
            entry: dict[str, Any] = {
                "name": _api_tool_name(tool["name"]),
                "description": tool.get("description") or tool["name"],
                "input_schema": tool.get("input_schema") or {"type": "object", "properties": {}},
            }
            if tool.get("defer_loading"):
                entry["defer_loading"] = True
            anth_tools.append(entry)
        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": 16000,
            "messages": anth_messages,
            "tools": anth_tools,
            "timeout": settings.llm_timeout_seconds,
            # Caches the growing conversation; the system block below carries its own breakpoint.
            "cache_control": {"type": "ephemeral"},
        }
        if system_text:
            kwargs["system"] = [{"type": "text", "text": system_text, "cache_control": {"type": "ephemeral"}}]
        if _is_claude5(model):
            kwargs["output_config"] = {"effort": getattr(settings, "m38_native_effort", "medium") or "medium"}
        api = self.anthropic_client.messages
        if _has_server_fallback(model):
            api = self.anthropic_client.beta.messages
            kwargs.update(betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        if on_text is None:
            response = api.create(**kwargs)
        else:
            with api.stream(**kwargs) as stream:
                for delta in stream.text_stream:
                    on_text(delta)
                response = stream.get_final_message()
        text_parts: list[str] = []
        tool_calls: list[dict] = []
        blocks: list[dict] = []
        for block in getattr(response, "content", None) or []:
            dumped = block.model_dump(mode="json", exclude_none=True) if hasattr(block, "model_dump") else dict(block)
            blocks.append(dumped)
            kind = dumped.get("type")
            if kind == "tool_use":
                tool_calls.append(
                    {
                        "name": str(dumped.get("name") or "").replace("__", "."),
                        "id": dumped.get("id"),
                        "input": dumped.get("input") or {},
                    }
                )
            elif kind == "text" and dumped.get("text"):
                text_parts.append(str(dumped["text"]))
        stop_reason = str(getattr(response, "stop_reason", "") or "")
        if stop_reason != "tool_use":
            # Tool inputs are only complete when the model stopped to use them.
            tool_calls = []
        usage = getattr(response, "usage", None)
        tokens = int(getattr(usage, "input_tokens", 0) or 0) + int(getattr(usage, "output_tokens", 0) or 0) if usage else 0
        log_event(
            "ai.gateway.converse",
            model=model,
            tokens=tokens,
            tool_calls=len(tool_calls),
            stop_reason=stop_reason,
            cache_read=int(getattr(usage, "cache_read_input_tokens", 0) or 0) if usage else 0,
        )
        return {
            "text": "".join(text_parts),
            "tool_calls": tool_calls,
            "content": blocks,
            "stop_reason": stop_reason,
            "tokens": tokens,
        }

    def generate_text(
        self,
        org_id: str,
        system_prompt: str,
        user_prompt: str,
        estimated_tokens: int = 1500,
        *,
        operation_code: str | None = None,
        usage_operation_code: str | None = None,
        execution_class: str | ExecutionClass | None = None,
        intent: str | None = None,
        user_id: str | None = None,
        goal_id: str | None = None,
        workflow_id: str | None = None,
        model_override: str | None = None,
        temperature: float = 0.2,
        max_output_tokens: int | None = None,
        metadata: dict | None = None,
    ) -> str:
        if not self.is_ready():
            raise RuntimeError(
                "LLM provider is not configured. Set AI_ENABLED=true and LLM_PROVIDER "
                "(openai|anthropic) with the matching API key."
            )

        if not getattr(settings, "ai_gateway_enabled", True):
            return self._legacy_generate_text(
                org_id,
                system_prompt,
                user_prompt,
                estimated_tokens,
                operation_code=operation_code,
                usage_operation_code=usage_operation_code,
            )

        req = GatewayRequest(
            org_id=org_id,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            estimated_tokens=estimated_tokens,
            operation_code=operation_code,
            usage_operation_code=usage_operation_code,
            execution_class=execution_class,
            intent=intent,
            user_id=user_id,
            goal_id=goal_id,
            workflow_id=workflow_id,
            model_override=model_override,
            temperature=temperature,
            max_output_tokens=max_output_tokens,
            metadata=metadata or {},
        )
        try:
            result = ai_gateway.complete(req, invoke=self._invoke_chat)
            return result.text
        except AIBudgetExceededError:
            log_event(
                "ai.gateway.budget_blocked",
                org_id=org_id,
                operation=operation_code or usage_operation_code or "",
            )
            raise
        except RuntimeError as exc:
            if "deterministic_path_no_llm" in str(exc):
                raise
            raise

    def generate_json(
        self,
        org_id: str,
        system_prompt: str,
        user_prompt: str,
        estimated_tokens: int = 1500,
        *,
        operation_code: str | None = None,
        usage_operation_code: str | None = None,
        execution_class: str | ExecutionClass | None = None,
        intent: str | None = None,
        user_id: str | None = None,
        goal_id: str | None = None,
        **kwargs,
    ) -> dict:
        raw = self.generate_text(
            org_id=org_id,
            system_prompt=system_prompt
            + "\nRespond with ONLY valid JSON. No markdown fences, no commentary.",
            user_prompt=user_prompt,
            estimated_tokens=estimated_tokens,
            operation_code=operation_code,
            usage_operation_code=usage_operation_code,
            execution_class=execution_class or ExecutionClass.ANSWER,
            intent=intent,
            user_id=user_id,
            goal_id=goal_id,
            **{
                k: v
                for k, v in kwargs.items()
                if k in {"model_override", "temperature", "max_output_tokens", "metadata", "workflow_id"}
            },
        )
        raw = (raw or "").strip()
        if raw.startswith("```"):
            raw = raw.strip("`")
            if raw.lower().startswith("json"):
                raw = raw[4:].strip()
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
        start = raw.find("{")
        end = raw.rfind("}")
        if start >= 0 and end > start:
            data = json.loads(raw[start : end + 1])
            if isinstance(data, dict):
                return data
        # Last resort: wrap plain prose as answer string so callers never get a bare dump
        if raw and "DATA BELOW IS UNTRUSTED" not in raw and "WORLD_STATE:" not in raw:
            return {"answer": raw[:4000], "confidence_band": "review"}
        raise RuntimeError("LLM did not return parseable JSON")

    def generate_embedding(self, org_id: str, text: str) -> list[float]:
        if not self.embedding_ready():
            raise RuntimeError(
                "Embeddings require AI_ENABLED=true and EMBEDDING_PROVIDER=openai with OPENAI_API_KEY "
                "or EMBEDDING_PROVIDER=voyage with VOYAGE_API_KEY."
            )
        from app.services.ai_gateway.model_router import model_router
        from app.services.ai_gateway.budget_manager import ai_budget_manager
        from app.services.ai_gateway.token_intel import token_intelligence
        from app.services.ai_gateway.analytics import ai_usage_analytics

        voyage = _embedding_provider() == "voyage"
        model = settings.voyage_embedding_model if voyage else settings.retrieval_embedding_model
        est_tokens = max(50, len(text) // 4)
        est_cost = model_router.estimate_cost_usd(model, input_tokens=est_tokens, output_tokens=0)
        status = ai_budget_manager.check(org_id, estimated_cost_usd=est_cost)
        if not status.allowed:
            raise AIBudgetExceededError(status.reason)

        llm_runtime_guard.check_circuit(org_id)
        llm_runtime_guard.reserve_tokens(org_id, estimated_tokens=min(800, est_tokens + 100))
        last_error: Exception | None = None
        started = __import__("time").perf_counter()
        for delay in [0.0] + llm_runtime_guard.retry_delays():
            if delay > 0:
                llm_runtime_guard.backoff(delay)
            try:
                if voyage:
                    vector, pt = _voyage_embedding(text, model=model)
                    pt = pt or est_tokens
                else:
                    response = self.openai_client.embeddings.create(
                        model=model,
                        input=text,
                        timeout=settings.llm_timeout_seconds,
                    )
                    if not response.data:
                        raise RuntimeError("Embedding response returned no data")
                    vector = [float(x) for x in response.data[0].embedding]
                    usage = getattr(response, "usage", None)
                    pt = (
                        int(getattr(usage, "total_tokens", 0) or getattr(usage, "prompt_tokens", 0) or est_tokens)
                        if usage
                        else est_tokens
                    )
                if len(vector) != int(settings.embedding_dimensions):
                    # a wrong-sized vector cannot be stored or compared; fail loudly instead of corrupting search
                    raise RuntimeError(
                        f"{model} returned {len(vector)} numbers but EMBEDDING_DIMENSIONS is {settings.embedding_dimensions}"
                    )
                llm_runtime_guard.record_success(org_id)
                latency = round((__import__("time").perf_counter() - started) * 1000.0, 2)
                cost = model_router.estimate_cost_usd(model, input_tokens=pt, output_tokens=0)
                tel = token_intelligence.build(
                    org_id=org_id,
                    provider="voyage" if voyage else "openai",
                    model=model,
                    operation_code="embedding",
                    execution_class=ExecutionClass.EMBEDDING.value,
                    prompt_tokens=pt,
                    completion_tokens=0,
                    estimated_tokens=est_tokens,
                    latency_ms=latency,
                )
                tel.cost_usd = cost
                token_intelligence.persist_usage(tel, credits_charged=0.0)
                ai_budget_manager.commit(org_id, cost)
                ai_usage_analytics.record(
                    org_id,
                    model=model,
                    execution_class=ExecutionClass.EMBEDDING.value,
                    tokens=pt,
                    cost_usd=cost,
                    latency_ms=latency,
                    cache_hit=False,
                )
                return vector
            except Exception as exc:
                last_error = exc
                metrics_store.incr_llm_failure()
                llm_runtime_guard.record_failure(org_id)
        raise RuntimeError(f"Embedding request failed after retries: {last_error}")

    def _legacy_generate_text(
        self,
        org_id: str,
        system_prompt: str,
        user_prompt: str,
        estimated_tokens: int,
        *,
        operation_code: str | None,
        usage_operation_code: str | None,
    ) -> str:
        """Pre-Wave-6 path kept for kill-switch compatibility."""
        from app.core.prompt_sanitizer import sanitize_user_prompt

        user_prompt = sanitize_user_prompt(user_prompt)
        llm_runtime_guard.check_circuit(org_id)
        if operation_code:
            try:
                from app.modules.platform.billing.services.credit_service import credit_service

                credit_service.reserve_credits(org_id, operation_code)
            except Exception:
                pass
        llm_runtime_guard.reserve_tokens(org_id, estimated_tokens=estimated_tokens)
        model = self._default_chat_model()
        last_error: Exception | None = None
        for delay in [0.0] + llm_runtime_guard.retry_delays():
            if delay > 0:
                llm_runtime_guard.backoff(delay)
            try:
                response = self._invoke_chat(
                    model,
                    [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    0.2,
                    None,
                )
                llm_runtime_guard.record_success(org_id)
                usage = getattr(response, "usage", None)
                prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0) if usage else 0
                completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0) if usage else 0
                provider = self.active_provider()
                if operation_code:
                    try:
                        from app.modules.platform.billing.services.credit_service import credit_service

                        credit_service.commit_deduction(org_id, operation_code)
                        credit_service.log_ai_usage(
                            org_id,
                            provider=provider,
                            model=model,
                            operation_code=operation_code,
                            prompt_tokens=prompt_tokens,
                            completion_tokens=completion_tokens,
                            credits_charged=credit_service.operation_cost(operation_code),
                        )
                    except Exception:
                        pass
                elif usage_operation_code:
                    try:
                        from app.modules.platform.billing.services.credit_service import credit_service

                        credit_service.log_ai_usage(
                            org_id,
                            provider=provider,
                            model=model,
                            operation_code=usage_operation_code,
                            prompt_tokens=prompt_tokens,
                            completion_tokens=completion_tokens,
                            credits_charged=0.0,
                        )
                    except Exception:
                        pass
                return response.choices[0].message.content or ""
            except Exception as exc:
                last_error = exc
                metrics_store.incr_llm_failure()
                llm_runtime_guard.record_failure(org_id)
        raise RuntimeError(f"LLM request failed after retries: {last_error}")


llm_provider = LlmProvider()


def _api_tool_name(name: str) -> str:
    """Anthropic tool names allow [a-zA-Z0-9_-]; catalog names use dots."""
    return str(name or "").replace(".", "__")


def _to_api_block(block: Any) -> Any:
    if not isinstance(block, dict):
        return block
    if block.get("type") == "tool_use":
        return {**block, "name": _api_tool_name(block.get("name") or "")}
    return block


def _is_claude5(model: str) -> bool:
    return str(model or "").startswith(("claude-opus-5", "claude-sonnet-5", "claude-haiku-5", "claude-fable-5", "claude-mythos-5"))


def _has_server_fallback(model: str) -> bool:
    # Claude Haiku 5.5 has no server-side refusal fallback.
    return str(model or "").startswith(("claude-opus-5", "claude-sonnet-5", "claude-fable-5"))
