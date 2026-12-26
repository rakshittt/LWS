"""JSON APIs for workspace/project scope switching."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .saas import (
    assert_project_access,
    create_project,
    create_workspace,
    list_account_scopes,
    saas_mode,
    pilot_mode,
)
from .session_auth import require_account, require_csrf, set_session

router = APIRouter(prefix="/api")


class ScopeBody(BaseModel):
    workspace_id: str = Field(min_length=2, max_length=64)
    project_id: str = Field(min_length=2, max_length=64)


class WorkspaceBody(BaseModel):
    name: str = Field("", max_length=80)


class ProjectBody(BaseModel):
    name: str = Field("", max_length=80)


@router.get("/session/scopes")
def session_scopes(request: Request):
    if not saas_mode() or pilot_mode():
        return JSONResponse({"status": "unsupported"}, status_code=404)
    account = require_account(request)
    rows = list_account_scopes(account["account_id"])
    return {"status": "ok", "scopes": rows, "current": {
        "workspace_id": account["workspace_id"], "project_id": account["project_id"],
    }}


@router.post("/session/scope")
def switch_scope(request: Request, body: ScopeBody):
    if not saas_mode() or pilot_mode():
        return JSONResponse({"status": "unsupported"}, status_code=404)
    account = require_account(request)
    require_csrf(request)
    assert_project_access(account["account_id"], body.workspace_id, body.project_id)
    account = {**account, "workspace_id": body.workspace_id, "project_id": body.project_id}
    response = JSONResponse({"status": "ok", "scope": {
        "workspace_id": body.workspace_id, "project_id": body.project_id,
    }})
    set_session(response, account)
    return response


@router.post("/workspaces")
def new_workspace(request: Request, body: WorkspaceBody):
    if not saas_mode() or pilot_mode():
        return JSONResponse({"status": "unsupported"}, status_code=404)
    account = require_account(request)
    require_csrf(request)
    created = create_workspace(account["account_id"], body.name)
    account = {**account, "workspace_id": created["workspace_id"], "project_id": created["project_id"]}
    response = JSONResponse({"status": "ok", **created})
    set_session(response, account)
    return response


@router.post("/workspaces/{workspace_id}/projects")
def new_project(request: Request, workspace_id: str, body: ProjectBody):
    if not saas_mode() or pilot_mode():
        return JSONResponse({"status": "unsupported"}, status_code=404)
    account = require_account(request)
    require_csrf(request)
    created = create_project(account["account_id"], workspace_id, body.name)
    account = {**account, "workspace_id": created["workspace_id"], "project_id": created["project_id"]}
    response = JSONResponse({"status": "ok", **created})
    set_session(response, account)
    return response
