"""Private account archives and irreversible retirement; thin transport DTOs."""

from typing import Literal

from core.auth.errors import AuthError
from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from apps.web_api.auth_cookie import COOKIE_NAME
from apps.web_api.auth_deps import push_auth_revoked, require_user
from apps.web_api.routes.auth_email import _error


def private_response(response: Response):
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(
    prefix="/api/auth/account", tags=["account-data"], dependencies=[Depends(private_response)]
)


class ProofBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reauth_token: str = Field(min_length=1, max_length=128, repr=False)


class DeletionBody(ProofBody):
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirmation: str = Field(min_length=1, max_length=100)
    acknowledge_irreversible: Literal[True]


@router.get("/exports")
async def exports(request: Request, ctx=Depends(require_user)):
    return await request.app.state.container.account_exports.list(ctx[1].id)


@router.post("/exports")
async def create_export(request: Request, ctx=Depends(require_user)):
    try:
        return await request.app.state.container.account_exports.create(ctx[1].id, str(ctx[0]))
    except AuthError as exc:
        raise _error(exc) from exc


@router.post("/exports/{identifier}/download")
async def download(identifier: str, request: Request, ctx=Depends(require_user)):
    service = request.app.state.container.account_exports
    try:
        await service.authorize_download(ctx[1].id, str(ctx[0]), identifier)
        stream = service.stream(ctx[1].id, str(ctx[0]), identifier)
        first = await anext(stream)

        async def chunks():
            try:
                yield first
                async for chunk in stream:
                    yield chunk
            finally:
                await stream.aclose()

        return StreamingResponse(
            chunks(),
            media_type="application/zip",
            headers={
                "Content-Disposition": 'attachment; filename="atlas-account.zip"',
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )
    except AuthError as exc:
        raise _error(exc) from exc


@router.delete("/exports/{identifier}")
async def remove_export(identifier: str, request: Request, ctx=Depends(require_user)):
    try:
        await request.app.state.container.account_exports.remove(ctx[1].id, identifier)
        return {"status": "ok"}
    except AuthError as exc:
        raise _error(exc) from exc


@router.get("/deletion-preview")
async def deletion_preview(request: Request, ctx=Depends(require_user)):
    try:
        return await request.app.state.container.account_retirement.preview(ctx[1].id)
    except AuthError as exc:
        raise _error(exc) from exc


@router.post("/deletion")
async def deletion(
    body: DeletionBody,
    request: Request,
    response: Response,
    tasks: BackgroundTasks,
    ctx=Depends(require_user),
):
    service = request.app.state.container.account_retirement
    try:
        revoked = await service.begin(
            ctx[1].id,
            str(ctx[0]),
            token=body.reauth_token,
            **body.model_dump(exclude={"reauth_token"}),
        )
    except AuthError as exc:
        raise _error(exc) from exc
    response.delete_cookie(COOKIE_NAME, path="/")
    await push_auth_revoked(request, revoked, "account_disabled")
    tasks.add_task(service.run, ctx[1].id)
    return {"status": "deleting", "reauth_required": True}
