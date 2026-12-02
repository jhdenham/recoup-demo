from fastapi import APIRouter, Depends

from recoup_shared import api_models

from ..auth import CurrentUser, authorize

router = APIRouter(dependencies=[Depends(authorize)])


@router.get("/v1/me")
def get_me(user: CurrentUser) -> api_models.Me:
    return user.me()
