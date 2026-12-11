"""Google Gemini Developer API provider using the official google-genai SDK."""

import time
from typing import Any

from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types
from pydantic import BaseModel, ValidationError

from app.core.logging import correlation_id_ctx, redact_string
from app.orchestration.provider import (
    MalformedModelOutputError,
    NonRetryableProviderError,
    ProviderAuthError,
    ProviderBlockedError,
    ProviderConfigError,
    ProviderRateLimitError,
    ProviderTimeoutError,
    RetryableProviderError,
    StructuredGenerationRequest,
    StructuredGenerationResult,
    TokenUsage,
)

_SAFETY_BLOCK_REASONS = frozenset(
    {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII"}
)


class GeminiProvider:
    """Google Gemini provider implementing PAIOS ModelProvider via google-genai."""

    provider_name = "gemini"

    def __init__(
        self,
        *,
        api_key: str,
        model_name: str = "gemini-3.5-flash-lite",
        timeout_seconds: float = 45.0,
        temperature: float = 0.2,
        max_output_tokens: int = 2048,
        client: Any | None = None,
    ) -> None:
        cleaned_key = api_key.strip()
        if not cleaned_key:
            raise ProviderConfigError("GEMINI_API_KEY must not be empty.")
        if not model_name.strip():
            raise ProviderConfigError("GEMINI_MODEL must not be empty.")

        self._api_key = cleaned_key
        self.model_name = model_name.strip()
        self.timeout_seconds = timeout_seconds
        self.temperature = temperature
        self.max_output_tokens = max_output_tokens

        if client is not None:
            self._client = client
            self._owns_client = False
        else:
            timeout_ms = max(1000, int(timeout_seconds * 1000))
            self._client = genai.Client(
                api_key=self._api_key,
                http_options=genai_types.HttpOptions(timeout=timeout_ms),
            )
            self._owns_client = True

    def _sanitize_error_message(self, raw: object) -> str:
        text = redact_string(str(raw))
        if self._api_key:
            text = text.replace(self._api_key, "***REDACTED***")
        return text

    def _translate_api_error(self, exc: genai_errors.APIError) -> Exception:
        status_code = getattr(exc, "code", None)
        safe_msg = self._sanitize_error_message(exc)
        if status_code in (401, 403):
            return ProviderAuthError(
                f"Gemini authentication/permission error (HTTP {status_code})."
            )
        if status_code == 429:
            return ProviderRateLimitError("Gemini rate limit or quota exceeded (HTTP 429).")
        if status_code in (400, 404):
            return ProviderConfigError(
                f"Gemini request or model configuration error (HTTP {status_code}): {safe_msg}"
            )
        if status_code == 408 or status_code == 504:
            return ProviderTimeoutError(f"Gemini request timed out (HTTP {status_code}).")
        if isinstance(status_code, int) and status_code >= 500:
            return RetryableProviderError(
                f"Gemini temporary server error (HTTP {status_code})."
            )
        return NonRetryableProviderError(f"Gemini API error: {safe_msg}")

    def generate_structured[T: BaseModel](
        self,
        request: StructuredGenerationRequest,
        response_schema: type[T],
    ) -> StructuredGenerationResult[T]:
        """Generate structured JSON via Gemini and validate against response_schema."""
        started = time.perf_counter()
        config = genai_types.GenerateContentConfig(
            system_instruction=request.system_prompt,
            temperature=self.temperature,
            max_output_tokens=self.max_output_tokens,
            response_mime_type="application/json",
            response_json_schema=response_schema.model_json_schema(),
        )

        try:
            response = self._client.models.generate_content(
                model=self.model_name,
                contents=request.user_prompt,
                config=config,
            )
        except genai_errors.APIError as exc:
            raise self._translate_api_error(exc) from exc
        except TimeoutError as exc:
            raise ProviderTimeoutError("Gemini request timed out.") from exc
        except OSError as exc:
            msg = self._sanitize_error_message(exc)
            if "timed out" in msg.lower():
                raise ProviderTimeoutError("Gemini network request timed out.") from exc
            raise RetryableProviderError(f"Gemini network error: {msg}") from exc
        except Exception as exc:
            raise NonRetryableProviderError(
                f"Unexpected Gemini client error: {self._sanitize_error_message(exc)}"
            ) from exc

        candidates = getattr(response, "candidates", None) or []
        finish_reason_str = "UNKNOWN"
        if candidates:
            raw_reason = getattr(candidates[0], "finish_reason", None)
            if raw_reason is not None:
                finish_reason_str = str(getattr(raw_reason, "name", raw_reason))

        if finish_reason_str in _SAFETY_BLOCK_REASONS:
            raise ProviderBlockedError(
                f"Gemini blocked the response (finish_reason={finish_reason_str})."
            )

        raw_text = getattr(response, "text", None)
        if not isinstance(raw_text, str) or not raw_text.strip():
            raise MalformedModelOutputError(
                f"Gemini returned an empty response (finish_reason={finish_reason_str})."
            )

        try:
            validated = response_schema.model_validate_json(raw_text)
        except (ValidationError, ValueError) as exc:
            if finish_reason_str == "MAX_TOKENS":
                raise MalformedModelOutputError(
                    "Gemini response was truncated at max_output_tokens and failed JSON validation."
                ) from exc
            raise MalformedModelOutputError(
                f"Gemini output failed schema validation for role '{request.agent_role}'."
            ) from exc

        usage_meta = getattr(response, "usage_metadata", None)
        token_usage = TokenUsage(
            prompt_tokens=getattr(usage_meta, "prompt_token_count", None) if usage_meta else None,
            completion_tokens=(
                getattr(usage_meta, "candidates_token_count", None) if usage_meta else None
            ),
            total_tokens=getattr(usage_meta, "total_token_count", None) if usage_meta else None,
        )

        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        return StructuredGenerationResult(
            output=validated,
            provider_name=self.provider_name,
            model_name=self.model_name,
            token_usage=token_usage,
            latency_ms=latency_ms,
            response_status=finish_reason_str,
            validation_passed=True,
            correlation_id=correlation_id_ctx.get(),
        )

    def test_connection(self) -> tuple[bool, str]:
        """Explicitly test Gemini API connectivity without creating workflows or running tools."""
        try:
            response = self._client.models.generate_content(
                model=self.model_name,
                contents="Reply with OK.",
                config=genai_types.GenerateContentConfig(max_output_tokens=128, temperature=0.0),
            )
            text = getattr(response, "text", None)
            if isinstance(text, str) and text.strip():
                return True, f"Connected to Gemini model '{self.model_name}'."
            return False, f"Gemini model '{self.model_name}' returned an empty test response."
        except genai_errors.APIError as exc:
            translated = self._translate_api_error(exc)
            return False, str(translated)
        except Exception as exc:
            return False, f"Connection test failed: {self._sanitize_error_message(exc)}"

    def close(self) -> None:
        """Close underlying SDK HTTP client resources."""
        if self._owns_client and hasattr(self._client, "close"):
            self._client.close()
