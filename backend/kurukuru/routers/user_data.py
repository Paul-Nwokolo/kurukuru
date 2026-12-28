"""
Checking a cloud-config without launching anything.

A POST because the document is the request's body and can hold passwords, which
do not belong in a URL or an access log. It changes nothing, and is still closed
to viewers: they cannot launch, so there is nothing for them to check.
"""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from kurukuru.user_data_check import check_user_data, rules_version

router = APIRouter(prefix="/user-data", tags=["user-data"])


class UserDataCheckRequest(BaseModel):
    user_data: str


class UserDataProblem(BaseModel):
    message: str
    #: Counted from 1. None when the problem has no one place.
    line: int | None
    #: Such as ``write_files[0].permissions``. Empty for the document itself.
    path: str
    #: Whether a launch with this document would be refused.
    blocks_launch: bool


class UserDataCheck(BaseModel):
    problems: list[UserDataProblem]
    #: The cloud-init release whose rules were used. The guest's may differ.
    cloud_init_version: str


@router.post("/check", response_model=UserDataCheck, summary="Look for mistakes in user-data")
def check(payload: UserDataCheckRequest) -> UserDataCheck:
    """List the mistakes that can be found without a VM.

    Always 200, with an empty list when nothing was found. That is not a promise
    that the document works.
    """
    return UserDataCheck(
        problems=[
            UserDataProblem(
                message=p.message, line=p.line, path=p.path, blocks_launch=p.blocks_launch
            )
            for p in check_user_data(payload.user_data)
        ],
        cloud_init_version=rules_version(),
    )
