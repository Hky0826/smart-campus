"""Infrastructure & Access Control router package.

Composes modular sub-routers onto ``router`` (prefix ``/infra``) and re-exports
public/helper symbols for backwards compatibility with existing callers and tests.
"""

from fastapi import APIRouter

from . import common, devices, logs_compliance, rbac
from .common import *  # noqa: F401,F403
from .devices import *  # noqa: F401,F403
from .rbac import *  # noqa: F401,F403
from .logs_compliance import *  # noqa: F401,F403

router = APIRouter(prefix="/infra", tags=["Infrastructure & Access Control"])
router.include_router(devices.router)
router.include_router(rbac.router)
router.include_router(logs_compliance.router)
