"""Signup, sign-in, onboarding, settings, and account lifecycle pages."""

from __future__ import annotations

import os
from html import escape
from pathlib import Path
from string import Template
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse

from . import rate_limit
from .account_tokens import (
    complete_password_reset,
    send_verification,
    start_password_reset,
    verify_email,
)
from .saas import (
    authenticate_account,
    create_account,
    create_project,
    create_workspace,
    delete_billing_scope,
    delete_provider_credential,
    list_account_scopes,
    list_billing_scopes,
    list_gateway_keys,
    list_provider_credentials,
    mint_gateway_key,
    revoke_gateway_key,
    saas_mode,
    pilot_mode,
    save_provider_credential,
    upsert_billing_scope,
)
from .session_auth import (
    clear_session,
    csrf_token,
    current_account,
    ensure_csrf_cookie,
    pop_flash,
    require_account,
    require_csrf,
    set_flash,
    set_session,
)

SITE = Path(__file__).with_name("site")


def guard_account_routes(request: Request):
    if pilot_mode() and request.scope["path"].startswith(("/onboarding/", "/settings/")):
        raise HTTPException(404, "This pilot uses operator-managed connections")


router = APIRouter(dependencies=[Depends(guard_account_routes)])

AUTH_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; "
        "img-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "X-Content-Type-Options": "nosniff",
}


def public_api_base() -> str:
    return os.environ.get("LWS_PUBLIC_API_BASE", "https://api.example.com").rstrip("/")


def _detail(exc: Exception) -> str:
    if isinstance(exc, HTTPException):
        return str(exc.detail)
    return "Something went wrong"


def _csrf_field(token: str) -> str:
    return f'<input type="hidden" name="csrf_token" value="{escape(token)}">'


def _shell(
    title: str,
    body: str,
    *,
    account: dict | None = None,
    response: Response | None = None,
    csrf: str | None = None,
) -> HTMLResponse:
    layout = Template((SITE / "auth_layout.html").read_text(encoding="utf-8"))
    nav = ""
    if account:
        nav = (
            f'<span class="auth-email">{escape(account["email"])}</span>'
            f'<a href="/console?view=requests">Console</a>'
            f'<a href="/settings">Settings</a>'
            f'<form method="post" action="/logout" class="inline-form">'
            f'{_csrf_field(csrf or account.get("csrf") or "")}'
            f'<button type="submit" class="linkish">Sign out</button></form>'
        )
    html = HTMLResponse(layout.substitute(
        title=escape(title),
        navigation=nav,
        content=body,
    ), headers=AUTH_HEADERS)
    if csrf:
        ensure_csrf_cookie(html, csrf)
    if response is not None:
        for value in response.headers.getlist("set-cookie"):
            html.headers.append("set-cookie", value)
    return html


def _error_banner(message: str | None) -> str:
    if not message:
        return ""
    return f'<p class="auth-error" role="alert">{escape(message)}</p>'


def _saas_required_card(title: str) -> str:
    return f"""
    <section class="auth-card">
      <p class="eyebrow">LWS Cloud</p>
      <h1>{escape(title)}</h1>
      <p class="lede">Use your organization’s sign-in page to access this self-hosted workspace.</p>
      <div class="actions">
        <a class="button button-white" href="/docs#cloud">Cloud BYOK setup</a>
        <a class="button button-quiet" href="/docs#console">Console setup</a>
      </div>
    </section>
    """


@router.get("/signup")
def signup_page(request: Request, error: str = ""):
    if not saas_mode():
        return _shell("Sign up · LWS", _saas_required_card("Sign up"))
    if current_account(request):
        return RedirectResponse("/onboarding", status_code=307)
    token = csrf_token(request)
    body = f"""
    <section class="auth-card auth-account">
      <p class="eyebrow">LWS Cloud · Step 1 of 2</p>
      <h1>Create your account</h1>
      <p class="lede">{"Use the invitation sent by your workspace administrator." if pilot_mode() else "Next you’ll connect a provider key and get an LWS API key in one submit."}</p>
      {_error_banner(error)}
      <form method="post" action="/signup" class="auth-form">
        {_csrf_field(token)}
        <label>Email <input type="email" name="email" required maxlength="254" autocomplete="email"></label>
        <label>Password <input type="password" name="password" required minlength="10" maxlength="200" autocomplete="new-password"></label>
        {'<label>Invitation code<input type="password" name="invite" required maxlength="128" autocomplete="off"></label>' if pilot_mode() else ''}
        <button class="button button-white" type="submit">Sign up</button>
      </form>
      <p class="auth-foot">Already have an account? <a href="/login">Sign in</a></p>
    </section>
    """
    return _shell("Sign up · LWS", body, csrf=token)


@router.post("/signup")
def signup_submit(
    request: Request,
    invite: str = Form("", max_length=128),
    email: str = Form(...),
    password: str = Form(...),
    csrf_token: str = Form(""),
):
    if not saas_mode():
        return RedirectResponse("/", status_code=307)
    rate_limit.enforce(request, limit=10, window=60.0)
    try:
        require_csrf(request, csrf_token)
        account = create_account(email, password, invite)
    except Exception as exc:
        return RedirectResponse(f"/signup?error={quote(_detail(exc))}", status_code=303)
    response = RedirectResponse("/onboarding", status_code=303)
    set_session(response, account)
    return response


@router.get("/login")
def login_page(request: Request, error: str = ""):
    if not saas_mode():
        return _shell("Sign in · LWS", _saas_required_card("Sign in"))
    if current_account(request):
        return RedirectResponse("/console?view=finance", status_code=307)
    token = csrf_token(request)
    body = f"""
    <section class="auth-card auth-account">
      <p class="eyebrow">LWS Cloud</p>
      <h1>Sign in</h1>
      <p class="lede">{"Review billing, usage and spend issues in your workspace." if pilot_mode() else "Open Finance and connect apps with your LWS API key."}</p>
      {_error_banner(error)}
      <form method="post" action="/login" class="auth-form">
        {_csrf_field(token)}
        <label>Email <input type="email" name="email" required maxlength="254" autocomplete="email"></label>
        <label>Password <input type="password" name="password" required minlength="10" maxlength="200" autocomplete="current-password"></label>
        <button class="button button-white" type="submit">Sign in</button>
      </form>
      <p class="auth-foot"><a href="/forgot">Forgot password</a> · <a href="/signup">Create an account</a></p>
    </section>
    """
    return _shell("Sign in · LWS", body, csrf=token)


@router.post("/login")
def login_submit(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    csrf_token: str = Form(""),
):
    if not saas_mode():
        return RedirectResponse("/", status_code=307)
    rate_limit.enforce(request, limit=20, window=60.0)
    try:
        require_csrf(request, csrf_token)
        account = authenticate_account(email, password)
    except Exception as exc:
        return RedirectResponse(f"/login?error={quote(_detail(exc))}", status_code=303)
    response = RedirectResponse("/console?view=finance", status_code=303)
    set_session(response, account)
    return response


@router.post("/logout")
def logout(request: Request, csrf_token: str = Form("")):
    try:
        require_csrf(request, csrf_token)
    except HTTPException:
        pass
    response = RedirectResponse("/", status_code=303)
    clear_session(response)
    return response


@router.get("/forgot")
def forgot_page(request: Request, error: str = "", notice: str = ""):
    if not saas_mode():
        return RedirectResponse("/", status_code=307)
    token = csrf_token(request)
    body = f"""
    <section class="auth-card">
      <p class="eyebrow">Account</p>
      <h1>Reset password</h1>
      <p class="lede">We will email a single-use reset link if that address has an account.</p>
      {_error_banner(error)}
      {"<p class='auth-success'>" + escape(notice) + "</p>" if notice else ""}
      <form method="post" action="/forgot" class="auth-form">
        {_csrf_field(token)}
        <label>Email <input type="email" name="email" required maxlength="254" autocomplete="email"></label>
        <button class="button button-white" type="submit">Send reset link</button>
      </form>
      <p class="auth-foot"><a href="/login">Back to sign in</a></p>
    </section>
    """
    return _shell("Forgot password · LWS", body, csrf=token)


@router.post("/forgot")
def forgot_submit(request: Request, email: str = Form(...), csrf_token: str = Form("")):
    if not saas_mode():
        return RedirectResponse("/", status_code=307)
    rate_limit.enforce(request, limit=10, window=60.0)
    try:
        require_csrf(request, csrf_token)
        start_password_reset(email)
    except Exception as exc:
        return RedirectResponse(f"/forgot?error={quote(_detail(exc))}", status_code=303)
    return RedirectResponse("/forgot?notice=If%20an%20account%20exists%2C%20a%20reset%20link%20was%20sent", status_code=303)


@router.get("/reset")
def reset_page(request: Request, token: str = "", error: str = ""):
    if not saas_mode():
        return RedirectResponse("/", status_code=307)
    csrf = csrf_token(request)
    body = f"""
    <section class="auth-card">
      <p class="eyebrow">Account</p>
      <h1>Choose a new password</h1>
      {_error_banner(error)}
      <form method="post" action="/reset" class="auth-form">
        {_csrf_field(csrf)}
        <input type="hidden" name="token" value="{escape(token)}">
        <label>New password <input type="password" name="password" required minlength="10" maxlength="200" autocomplete="new-password"></label>
        <button class="button button-white" type="submit">Update password</button>
      </form>
    </section>
    """
    return _shell("Reset password · LWS", body, csrf=csrf)


@router.post("/reset")
def reset_submit(
    request: Request,
    token: str = Form(...),
    password: str = Form(...),
    csrf_token: str = Form(""),
):
    if not saas_mode():
        return RedirectResponse("/", status_code=307)
    try:
        require_csrf(request, csrf_token)
        complete_password_reset(token, password)
    except Exception as exc:
        return RedirectResponse(f"/reset?token={quote(token)}&error={quote(_detail(exc))}", status_code=303)
    return RedirectResponse("/login", status_code=303)


@router.get("/verify")
def verify_page(request: Request, token: str = ""):
    if not saas_mode():
        return RedirectResponse("/", status_code=307)
    try:
        verify_email(token)
        notice = "Email verified. You can continue onboarding."
        error = ""
    except Exception as exc:
        notice = ""
        error = _detail(exc)
    csrf = csrf_token(request)
    body = f"""
    <section class="auth-card">
      <p class="eyebrow">Account</p>
      <h1>Email verification</h1>
      {_error_banner(error)}
      {"<p class='auth-success'>" + escape(notice) + "</p>" if notice else ""}
      <a class="button button-white" href="/onboarding">Continue</a>
    </section>
    """
    return _shell("Verify email · LWS", body, csrf=csrf)


@router.post("/verify/resend")
def verify_resend(request: Request, csrf_token: str = Form("")):
    account = require_account(request)
    require_csrf(request, csrf_token)
    rate_limit.enforce(request, limit=5, window=300.0)
    try:
        send_verification(account["account_id"], account["email"])
    except Exception as exc:
        return RedirectResponse(f"/onboarding?error={quote(_detail(exc))}", status_code=303)
    return RedirectResponse("/onboarding?error=", status_code=303)


def pilot_setup(account):
    project = escape(account["project_id"])
    body = f"""
    <section class="auth-card auth-wide">
      <p class="eyebrow">Private pilot · {project}</p>
      <h1>Connect your costs</h1>
      <p class="lede">Keep calling your provider directly. Your inference keys stay in your app.</p>
      <h2>1. Start with the bill</h2>
      <p>Review your scheduled imports or upload a daily cost CSV for the project your administrator assigned.
      A bill alone cannot show which customers made calls.</p>
      <h2>2. Add usage when ready</h2>
      <p>Use your operator’s reporting URL and feed token in a server-side SDK or records export.
      Send usage counts and opaque tags only. Check the preview before activating the feed.</p>
      <div class="actions">
        <a class="button button-white" href="/console?view=sources">Provider imports</a>
        <a class="button button-quiet" href="/console?view=finance">Open Finance</a>
      </div>
    </section>"""
    return _shell("Connect your costs · LWS", body, account=account)


@router.get("/onboarding")
def onboarding(request: Request, error: str = ""):
    if not saas_mode():
        return RedirectResponse("/", status_code=307)
    if not current_account(request):
        return RedirectResponse("/login", status_code=307)
    account = require_account(request)
    if pilot_mode():
        return RedirectResponse("/console?view=sources", status_code=307)
    project_id = account["project_id"]
    creds = list_provider_credentials(project_id)
    keys = list_gateway_keys(project_id)
    active = [k for k in keys if k.get("revoked_at") is None]
    base = public_api_base()
    flash = Response()
    minted = pop_flash(request, flash) or ""
    token = account.get("csrf") or csrf_token(request)
    verify_form = f"""
      <form method="post" action="/verify/resend" class="inline-form">
        {_csrf_field(token)}
        <button type="submit" class="linkish">Resend verification email</button>
      </form>
    """
    if minted:
        openai_snippet = f'''from openai import OpenAI

client = OpenAI(
    api_key="{minted}",
    base_url="{base}/v1",
)
'''
        anthropic_snippet = f'''import anthropic

client = anthropic.Anthropic(
    api_key="{minted}",
    base_url="{base}",
)
'''
        body = f"""
    <section class="auth-card auth-wide">
      <p class="eyebrow">You're connected</p>
      <h1>Copy your LWS key</h1>
      <p class="lede">This is the only setup step after signup. LWS stores a hash only—copy the secret now, then open Finance.</p>
      {_error_banner(error)}
      <div class="auth-success">
        <h2>Your LWS API key</h2>
        <pre><code>{escape(minted)}</code></pre>
        <h2>OpenAI SDK</h2>
        <pre><code>{escape(openai_snippet)}</code></pre>
        <h2>Anthropic SDK</h2>
        <pre><code>{escape(anthropic_snippet)}</code></pre>
        <p class="tip">Tag product surfaces with <code>X-Gw-Feature</code> so Finance can chart spend by use case.</p>
        <div class="actions">
          <a class="button button-white" href="/console?view=finance">Open Finance</a>
          <a class="button button-quiet" href="/console?view=requests">Open Calls</a>
          <a class="button button-quiet" href="/settings">Settings</a>
        </div>
      </div>
      {verify_form}
    </section>
    """
    elif creds and active:
        cred_rows = "".join(
            f"<li><strong>{escape(c['provider'])}</strong> · {escape(c['key_hint'])}</li>"
            for c in creds
        )
        body = f"""
    <section class="auth-card auth-wide">
      <p class="eyebrow">Onboarding</p>
      <h1>You're connected</h1>
      <p class="lede">Provider key and LWS API key are ready. Open Finance, or mint another key if you need rotation.</p>
      {_error_banner(error)}
      <ul class="key-list">{cred_rows}</ul>
      <p>Base URL: <code>{escape(base)}/v1</code></p>
      <div class="actions">
        <a class="button button-white" href="/console?view=finance">Open Finance</a>
        <a class="button button-quiet" href="/settings">Manage keys</a>
      </div>
      <form method="post" action="/onboarding/gateway-key" class="auth-form" style="margin-top:1.25rem">
        {_csrf_field(token)}
        <label>New key label <input type="text" name="label" value="default" maxlength="64"></label>
        <button class="button button-quiet" type="submit">Mint another LWS key</button>
      </form>
      {verify_form}
    </section>
    """
    else:
        body = f"""
    <section class="auth-card auth-wide">
      <p class="eyebrow">Step 2 of 2</p>
      <h1>Connect your provider</h1>
      <p class="lede">One step after signup: paste your OpenAI or Anthropic key. LWS encrypts it, mints your LWS API key, and shows the SDK snippet.</p>
      {_error_banner(error)}
      <form method="post" action="/onboarding/connect" class="auth-form">
        {_csrf_field(token)}
        <label>Provider
          <select name="provider">
            <option value="openai">OpenAI</option>
            <option value="anthropic">Anthropic</option>
          </select>
        </label>
        <label>Provider API key <input type="password" name="api_key" required minlength="20" maxlength="256" autocomplete="off"></label>
        <label>Account alias <input type="text" name="account" value="default" maxlength="64"></label>
        <label>LWS key label <input type="text" name="label" value="default" maxlength="64"></label>
        <button class="button button-white" type="submit">Connect and mint key</button>
      </form>
      {verify_form}
      <p class="tip">Need to manage keys later? Use <a class="inline-link" href="/settings">Settings</a>.</p>
    </section>
    """
    return _shell("Onboarding · LWS", body, account=account, response=flash, csrf=token)


@router.post("/onboarding/connect")
def onboarding_connect(
    request: Request,
    provider: str = Form(...),
    api_key: str = Form(...),
    account: str = Form("default"),
    label: str = Form("default"),
    csrf_token: str = Form(""),
):
    session = require_account(request)
    require_csrf(request, csrf_token)
    rate_limit.enforce(request, limit=10, window=60.0)
    try:
        save_provider_credential(session["project_id"], provider, api_key, account)
    except Exception as exc:
        return RedirectResponse(f"/onboarding?error={quote(_detail(exc))}", status_code=303)
    try:
        minted = mint_gateway_key(session["project_id"], label)
    except Exception as exc:
        return RedirectResponse(f"/onboarding?error={quote(_detail(exc))}", status_code=303)
    response = RedirectResponse("/onboarding", status_code=303)
    set_flash(response, minted["secret"])
    return response


@router.post("/onboarding/provider")
def onboarding_provider(
    request: Request,
    provider: str = Form(...),
    api_key: str = Form(...),
    account: str = Form("default"),
    csrf_token: str = Form(""),
):
    """Legacy single-step save; prefer POST /onboarding/connect."""
    session = require_account(request)
    require_csrf(request, csrf_token)
    try:
        save_provider_credential(session["project_id"], provider, api_key, account)
    except Exception as exc:
        return RedirectResponse(f"/onboarding?error={quote(_detail(exc))}", status_code=303)
    return RedirectResponse("/onboarding", status_code=303)


@router.post("/onboarding/gateway-key")
def onboarding_gateway_key(request: Request, label: str = Form("default"), csrf_token: str = Form("")):
    """Mint-only path for rotation after connect; prefer POST /onboarding/connect for first setup."""
    session = require_account(request)
    require_csrf(request, csrf_token)
    if not list_provider_credentials(session["project_id"]):
        return RedirectResponse("/onboarding?error=Save%20a%20provider%20key%20first", status_code=303)
    try:
        minted = mint_gateway_key(session["project_id"], label)
    except Exception as exc:
        return RedirectResponse(f"/onboarding?error={quote(_detail(exc))}", status_code=303)
    response = RedirectResponse("/onboarding", status_code=303)
    set_flash(response, minted["secret"])
    return response


@router.get("/settings")
def settings_page(request: Request, error: str = "", notice: str = ""):
    if not saas_mode():
        return RedirectResponse("/", status_code=307)
    if not current_account(request):
        return RedirectResponse("/login", status_code=307)
    account = require_account(request)
    if pilot_mode():
        return RedirectResponse("/console?view=sources", status_code=307)
    project_id = account["project_id"]
    token = account.get("csrf") or csrf_token(request)
    creds = list_provider_credentials(project_id)
    keys = list_gateway_keys(project_id)
    scopes = list_account_scopes(account["account_id"])
    billing = list_billing_scopes(project_id)
    cred_rows = "".join(
        f"""<li><strong>{escape(c['provider'])}</strong> · {escape(c['key_hint'])}
          <form method="post" action="/settings/provider/delete" class="inline-form">
            {_csrf_field(token)}
            <input type="hidden" name="provider" value="{escape(c['provider'])}">
            <button type="submit" class="linkish">Remove</button>
          </form></li>"""
        for c in creds
    ) or "<li class='quiet'>No provider keys stored</li>"
    key_rows = "".join(
        f"""<li><code>{escape(k['prefix'])}…</code> {escape(k['label'])}
          {"<em>revoked</em>" if k.get("revoked_at") else f'''
          <form method="post" action="/settings/gateway-key/revoke" class="inline-form">
            {_csrf_field(token)}
            <input type="hidden" name="key_id" value="{escape(k["id"])}">
            <button type="submit" class="linkish">Revoke</button>
          </form>'''}
        </li>"""
        for k in keys
    ) or "<li class='quiet'>No LWS keys</li>"
    scope_rows = "".join(
        f"<li>{escape(s['workspace_name'])} / {escape(s['project_name'])} "
        f"(<code>{escape(s['workspace_id'])}</code> · <code>{escape(s['project_id'])}</code>)</li>"
        for s in scopes
    )
    billing_rows = "".join(
        f"""<li><strong>{escape(b['provider'])}</strong> · {escape(b['scope_id'])}
          <form method="post" action="/settings/billing/delete" class="inline-form">
            {_csrf_field(token)}
            <input type="hidden" name="provider" value="{escape(b['provider'])}">
            <input type="hidden" name="scope_id" value="{escape(b['scope_id'])}">
            <button type="submit" class="linkish">Remove</button>
          </form></li>"""
        for b in billing
    ) or "<li class='quiet'>No billing scopes mapped</li>"
    body = f"""
    <section class="auth-card auth-wide">
      <p class="eyebrow">Settings</p>
      <h1>Keys, workspaces &amp; billing</h1>
      {_error_banner(error)}
      {"<p class='auth-success'>" + escape(notice) + "</p>" if notice else ""}
      <h2>Workspaces</h2>
      <ul class="key-list">{scope_rows}</ul>
      <form method="post" action="/settings/workspace" class="auth-form">
        {_csrf_field(token)}
        <label>New workspace name <input type="text" name="name" maxlength="80" placeholder="Acme"></label>
        <button class="button button-white" type="submit">Create workspace</button>
      </form>
      <form method="post" action="/settings/project" class="auth-form">
        {_csrf_field(token)}
        <label>New project in current workspace
          <input type="text" name="name" maxlength="80" placeholder="Staging">
        </label>
        <button class="button button-quiet" type="submit">Create project</button>
      </form>
      <h2>Provider credentials</h2>
      <form method="post" action="/settings/provider" class="auth-form">
        {_csrf_field(token)}
        <label>Provider
          <select name="provider"><option value="openai">OpenAI</option><option value="anthropic">Anthropic</option></select>
        </label>
        <label>API key <input type="password" name="api_key" required minlength="20" maxlength="256" autocomplete="off"></label>
        <label>Account alias <input type="text" name="account" value="default" maxlength="64"></label>
        <button class="button button-white" type="submit">Save</button>
      </form>
      <ul class="key-list">{cred_rows}</ul>
      <h2>LWS API keys</h2>
      <form method="post" action="/settings/gateway-key" class="auth-form">
        {_csrf_field(token)}
        <label>Label <input type="text" name="label" value="default" maxlength="64"></label>
        <button class="button button-white" type="submit">Mint key</button>
      </form>
      <ul class="key-list">{key_rows}</ul>
      <h2>Billing scopes</h2>
      <p class="tip">Map an OpenAI project or Anthropic workspace ID so Reconciliation can import daily bills for this project.</p>
      <form method="post" action="/settings/billing" class="auth-form">
        {_csrf_field(token)}
        <label>Provider
          <select name="provider"><option value="openai">OpenAI</option><option value="anthropic">Anthropic</option></select>
        </label>
        <label>Scope ID <input type="text" name="scope_id" required maxlength="135" placeholder="proj_… or workspace id"></label>
        <button class="button button-white" type="submit">Save mapping</button>
      </form>
      <ul class="key-list">{billing_rows}</ul>
      <p class="tip">Gateway base URL: <code>{escape(public_api_base())}</code></p>
      <a class="button button-quiet" href="/console?view=requests">Back to Calls</a>
    </section>
    """
    return _shell("Settings · LWS", body, account=account, csrf=token)


@router.post("/settings/workspace")
def settings_workspace(request: Request, name: str = Form(""), csrf_token: str = Form("")):
    account = require_account(request)
    require_csrf(request, csrf_token)
    created = create_workspace(account["account_id"], name)
    response = RedirectResponse("/settings?notice=Workspace%20created", status_code=303)
    set_session(response, {**account, **created})
    return response


@router.post("/settings/project")
def settings_project(request: Request, name: str = Form(""), csrf_token: str = Form("")):
    account = require_account(request)
    require_csrf(request, csrf_token)
    created = create_project(account["account_id"], account["workspace_id"], name)
    response = RedirectResponse("/settings?notice=Project%20created", status_code=303)
    set_session(response, {**account, "project_id": created["project_id"]})
    return response


@router.post("/settings/provider")
def settings_provider(
    request: Request,
    provider: str = Form(...),
    api_key: str = Form(...),
    account: str = Form("default"),
    csrf_token: str = Form(""),
):
    session = require_account(request)
    require_csrf(request, csrf_token)
    try:
        save_provider_credential(session["project_id"], provider, api_key, account)
    except Exception as exc:
        return RedirectResponse(f"/settings?error={quote(_detail(exc))}", status_code=303)
    return RedirectResponse("/settings?notice=Provider%20key%20saved", status_code=303)


@router.post("/settings/provider/delete")
def settings_provider_delete(request: Request, provider: str = Form(...), csrf_token: str = Form("")):
    session = require_account(request)
    require_csrf(request, csrf_token)
    delete_provider_credential(session["project_id"], provider)
    return RedirectResponse("/settings?notice=Provider%20key%20removed", status_code=303)


@router.post("/settings/gateway-key")
def settings_gateway_key(request: Request, label: str = Form("default"), csrf_token: str = Form("")):
    session = require_account(request)
    require_csrf(request, csrf_token)
    try:
        minted = mint_gateway_key(session["project_id"], label)
    except Exception as exc:
        return RedirectResponse(f"/settings?error={quote(_detail(exc))}", status_code=303)
    response = RedirectResponse("/onboarding", status_code=303)
    set_flash(response, minted["secret"])
    return response


@router.post("/settings/gateway-key/revoke")
def settings_gateway_revoke(request: Request, key_id: str = Form(...), csrf_token: str = Form("")):
    session = require_account(request)
    require_csrf(request, csrf_token)
    try:
        revoke_gateway_key(session["project_id"], key_id)
    except Exception as exc:
        return RedirectResponse(f"/settings?error={quote(_detail(exc))}", status_code=303)
    return RedirectResponse("/settings?notice=Key%20revoked", status_code=303)


@router.post("/settings/billing")
def settings_billing(
    request: Request,
    provider: str = Form(...),
    scope_id: str = Form(...),
    csrf_token: str = Form(""),
):
    session = require_account(request)
    require_csrf(request, csrf_token)
    try:
        upsert_billing_scope(session["project_id"], provider, scope_id)
    except Exception as exc:
        return RedirectResponse(f"/settings?error={quote(_detail(exc))}", status_code=303)
    return RedirectResponse("/settings?notice=Billing%20scope%20saved", status_code=303)


@router.post("/settings/billing/delete")
def settings_billing_delete(
    request: Request,
    provider: str = Form(...),
    scope_id: str = Form(...),
    csrf_token: str = Form(""),
):
    session = require_account(request)
    require_csrf(request, csrf_token)
    delete_billing_scope(session["project_id"], provider, scope_id)
    return RedirectResponse("/settings?notice=Billing%20scope%20removed", status_code=303)
