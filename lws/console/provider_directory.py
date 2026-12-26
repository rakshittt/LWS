from dataclasses import dataclass
from html import escape


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    kind: str
    endpoint: str
    documentation: str
    mono: bool = False


PROVIDERS = (
    Provider("openai", "OpenAI", "native", "/v1/chat/completions · /v1/responses",
             "https://developers.openai.com/api/reference", True),
    Provider("anthropic", "Anthropic", "native", "/v1/messages",
             "https://platform.claude.com/docs/en/api/messages/create", True),
    Provider("gemini", "Google Gemini", "compatible", "https://generativelanguage.googleapis.com/v1beta/openai",
             "https://ai.google.dev/gemini-api/docs/openai"),
    Provider("groq", "Groq", "compatible", "https://api.groq.com/openai/v1",
             "https://console.groq.com/docs/openai", True),
    Provider("mistral", "Mistral AI", "compatible", "https://api.mistral.ai/v1",
             "https://docs.mistral.ai/api/endpoint/chat/"),
    Provider("deepseek", "DeepSeek", "compatible", "https://api.deepseek.com",
             "https://api-docs.deepseek.com/"),
    Provider("xai", "xAI", "compatible", "https://api.x.ai/v1",
             "https://docs.grok.com/developers/rest-api-reference/inference/chat", True),
    Provider("openrouter", "OpenRouter", "compatible", "https://openrouter.ai/api/v1",
             "https://openrouter.ai/docs/api/reference/overview"),
    Provider("together", "Together AI", "compatible", "https://api.together.ai/v1",
             "https://docs.together.ai/docs/inference/openai-compatibility"),
    Provider("fireworks", "Fireworks AI", "compatible", "https://api.fireworks.ai/inference/v1",
             "https://docs.fireworks.ai/tools-sdks/openai-compatibility"),
    Provider("cerebras", "Cerebras", "compatible", "https://api.cerebras.ai/v1",
             "https://inference-docs.cerebras.ai/resources/openai"),
    Provider("huggingface", "Hugging Face", "compatible", "https://router.huggingface.co/v1",
             "https://huggingface.co/docs/inference-providers/tasks/chat-completion"),
    Provider("ollama", "Ollama", "local", "http://127.0.0.1:11434/v1",
             "https://docs.ollama.com/api/openai-compatibility", True),
    Provider("vllm", "vLLM", "local", "http://127.0.0.1:8000/v1",
             "https://docs.vllm.ai/en/latest/serving/openai_compatible_server/"),
)
BY_ID = {provider.id: provider for provider in PROVIDERS}
KINDS = {"native": "Native", "compatible": "Compatible chat", "local": "Self-hosted chat"}


def logo(provider):
    classes = "provider-logo mono" if provider.mono else "provider-logo"
    return (
        f'<img class="{classes}" src="/assets/providers/{provider.id}.svg" '
        'alt="" width="22" height="22">'
    )


def provider_strip():
    return "".join(
        f'<a href="/providers#{provider.id}">{logo(provider)}<strong>{escape(provider.name)}</strong></a>'
        for provider in (BY_ID[id_] for id_ in ("openai", "anthropic", "gemini", "groq", "mistral", "openrouter"))
    )


def provider_cards():
    cards = []
    for provider in PROVIDERS:
        name = escape(provider.name)
        endpoint = escape(provider.endpoint)
        native = provider.kind == "native"
        setup = "/docs#gateway" if native else "/docs#compatible"
        copy = "" if native else (
            f'<button class="copy-value" type="button" data-copy-text="{endpoint}" '
            f'aria-label="Copy {name} base URL">Copy</button>'
        )
        cards.append(f"""
<article class="integration-card" id="{provider.id}" data-kind="{provider.kind}" data-provider="{name}">
  <div class="integration-head">{logo(provider)}<h2>{name}</h2><span>{KINDS[provider.kind]}</span></div>
  <div class="integration-endpoint"><code>{endpoint}</code>{copy}</div>
  <div class="integration-links">
    <a href="{setup}">LWS setup <span class="site-icon icon-right" aria-hidden="true"></span></a>
    <a href="{escape(provider.documentation)}">Provider docs <span class="site-icon icon-up" aria-hidden="true"></span></a>
  </div>
</article>""")
    return "".join(cards)
