from html import escape
from pathlib import Path
from string import Template
from urllib.parse import urlencode

from fastapi.responses import HTMLResponse

from .provider_directory import provider_cards, provider_strip
from .saas import pilot_mode

SITE = Path(__file__).with_name("site")
PAGES = {
    "home": ("", "Bring your own OpenAI or Anthropic key. LWS Cloud meters every call—endpoint, tokens, and dollars."),
    "product": ("Product", "Meter each model API call, attribute spend, enforce budgets, and reconcile OpenAI and Anthropic bills."),
    "providers": ("Providers", "Explore native integrations, OpenAI-compatible providers, and self-hosted model servers."),
    "security": ("Security", "See what LWS stores, how BYOK credentials are encrypted, and where data flows."),
    "docs": ("Docs", "Connect your app to LWS Cloud with BYOK, or run LWS on your own infrastructure."),
    "changelog": ("Changelog", "Track the capabilities available in LWS v0.1."),
}
NAV = {
    "product": "Product",
    "providers": "Providers",
    "security": "Security",
    "docs": "Docs",
    "changelog": "Changelog",
}
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
    "font-src 'self'; img-src 'self'; frame-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "X-Content-Type-Options": "nosniff",
}


def marketing_page(slug, *, account=None):
    title, description = PAGES[slug]
    layout = Template((SITE / "layout.html").read_text(encoding="utf-8"))
    # Always surface auth on the marketing shell (Cloud BYOK is the primary path).
    # header-compact links collapse into the hamburger below the tablet breakpoint.
    actions = (
        '<a class="console-link header-compact" href="/login">Sign in</a>'
        '<a class="button button-small button-white header-signup" href="/signup">Sign up '
        '<span class="site-icon icon-up" aria-hidden="true"></span></a>'
    )
    mobile_extra = '<a href="/signup">Sign up</a><a href="/login">Sign in</a>'
    navigation = "".join(
        f'<a href="/{path}"' + (' aria-current="page"' if path == slug else "") + f'>{label}</a>'
        for path, label in NAV.items()
    )
    template = slug
    if pilot_mode():
        if slug in {"security", "docs"}:
            template = "pilot_" + slug
        description = "Track OpenAI and Anthropic costs with billing imports and optional usage reporting."
        layout = Template(layout.template.replace("Cloud BYOK", "Hosted pilot").replace(
            "Self-hosted AI cost accounting and budgets.", "LLM cost reporting and reconciliation."))
    content = (SITE / f"{template}.html").read_text(encoding="utf-8")
    if slug == "home":
        if pilot_mode():
            content = content.replace("local collector", "hosted collector")
        if account:
            query = escape(urlencode({"view": "finance", "workspace": account["workspace_id"],
                                     "project": account["project_id"]}), quote=True)
            preview = Template((SITE / "live_preview.html").read_text(encoding="utf-8")).substitute(
                workspace_query=query,
            )
            primary_href, primary_label = "/console?" + query, "Open workspace"
            secondary_href, secondary_label = "/onboarding", "Connection setup"
        else:
            preview = ('<img src="/assets/volcanic-river.jpg" alt="" width="1672" height="941" fetchpriority="high">'
                       if pilot_mode() else (SITE / "demo_preview.html").read_text(encoding="utf-8"))
            primary_href, primary_label = "/signup", "Sign up"
            secondary_href, secondary_label = "/console?view=sources", "Connect billing"
        content = Template(content).safe_substitute(
            provider_strip=provider_strip(),
            workspace_preview=preview,
            primary_href=primary_href,
            primary_label=escape(primary_label),
            secondary_href=secondary_href,
            secondary_label=escape(secondary_label),
        )
    elif slug == "providers":
        content = Template(content).substitute(providers=provider_cards())
    return HTMLResponse(layout.substitute(
        title=escape(f"{title} · LWS" if title else ("LWS · LLM costs" if pilot_mode() else "LWS — BYOK AI cost gateway")),
        description=escape(description, quote=True),
        navigation=navigation,
        header_actions=actions,
        mobile_extra=mobile_extra,
        content=content,
    ), headers={**HEADERS, "Cache-Control": "no-store"} if slug == "home" else HEADERS)
