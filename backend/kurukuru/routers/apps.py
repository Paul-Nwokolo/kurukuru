"""Ready-made apps: what there is, and how to use one an instance has."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlmodel import Session, select

from kurukuru.apps import APPS, get_app
from kurukuru.cli.naming import CLI_NAME
from kurukuru.database import get_session
from kurukuru.models import Instance, PortForward

router = APIRouter(tags=["apps"])


class AppRead(BaseModel):
    id: str
    name: str
    summary: str
    #: Used when a launch gives no size, and the least it may give.
    cpus: int
    memory_mb: int
    disk_gb: int


class AppStep(BaseModel):
    label: str
    text: str


class InstanceApp(BaseModel):
    id: str
    name: str
    #: ``installing``, ``ready`` or ``failed``.
    state: str
    #: How to use it, with this instance's own name and ports filled in.
    steps: list[AppStep]


@router.get("/apps", response_model=list[AppRead], summary="Apps an instance can be launched with")
def list_apps() -> list[AppRead]:
    return [
        AppRead(id=a.id, name=a.name, summary=a.summary, cpus=a.cpus,
                memory_mb=a.memory_mb, disk_gb=a.disk_gb)
        for a in APPS
    ]


@router.get(
    "/instances/{instance_id}/app",
    response_model=InstanceApp,
    summary="This instance's app, and how to use it",
)
def instance_app(instance_id: str, session: Session = Depends(get_session)) -> InstanceApp:
    instance = session.get(Instance, instance_id)
    if instance is None:
        raise HTTPException(status_code=404, detail=f"Instance '{instance_id}' not found")
    app = get_app(instance.app) if instance.app else None
    if app is None:
        raise HTTPException(status_code=404, detail=f"'{instance.name}' has no ready-made app")
    ports = {
        f"port_{f.guest_port}": f.host_port
        for f in session.exec(
            select(PortForward).where(PortForward.instance_id == instance_id)
        ).all()
    }
    values = {"cli": CLI_NAME, "name": instance.name, **{f"port_{p.guest}": "(not forwarded)" for p in app.ports}, **ports}
    return InstanceApp(
        id=app.id,
        name=app.name,
        state=instance.app_state or "installing",
        steps=[AppStep(label=label, text=text.format(**values)) for label, text in app.steps],
    )
