"""Controlled backend-only model provider selection factory."""

from app.core.config import Settings
from app.orchestration.provider import DeterministicMockProvider, ModelProvider, ProviderConfigError
from app.providers.gemini import GeminiProvider


def build_model_provider(settings: Settings) -> ModelProvider:
    """Instantiate the configured model provider without silent fallback to mock."""
    if settings.paios_model_provider == "mock":
        return DeterministicMockProvider()

    if settings.paios_model_provider == "gemini":
        api_key = (
            settings.gemini_api_key.get_secret_value().strip()
            if settings.gemini_api_key is not None
            else ""
        )
        if not api_key:
            raise ProviderConfigError(
                "GEMINI_API_KEY must be configured when PAIOS_MODEL_PROVIDER=gemini."
            )
        return GeminiProvider(
            api_key=api_key,
            model_name=settings.gemini_model,
            timeout_seconds=settings.gemini_timeout_seconds,
            temperature=settings.gemini_temperature,
            max_output_tokens=settings.gemini_max_output_tokens,
        )

    raise ProviderConfigError(
        f"Unsupported model provider: '{settings.paios_model_provider}'."
    )
