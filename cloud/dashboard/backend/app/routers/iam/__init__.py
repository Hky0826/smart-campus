"""Identity & Access Management (IAM) router package.

Composes modular sub-routers onto ``router`` (prefix ``/iam``) and re-exports
public helpers/endpoints for backwards compatibility with existing callers and tests.
"""

from fastapi import APIRouter

from . import biometrics, common, profiles, roles_groups, users
from .common import *  # noqa: F401,F403
from .roles_groups import *  # noqa: F401,F403
from .users import *  # noqa: F401,F403
from .profiles import *  # noqa: F401,F403
from .biometrics import *  # noqa: F401,F403

router = APIRouter(prefix="/iam", tags=["Identity & Access Management"])
router.include_router(roles_groups.router)
router.include_router(users.router)
router.include_router(profiles.router)
router.include_router(biometrics.router)
