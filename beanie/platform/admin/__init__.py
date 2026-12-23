"""
The Beanie admin panel: browse, look into and change a MongoDB database in a
browser. Install with `pip install beanie[admin]`, start with `beanie admin`.
"""

from beanie._optional import missing

try:
    from beanie._modes import NotebookMode
    from beanie.notebook._container.executor import (
        Channel,
        ContainerInfo,
        Executor,
    )
    from beanie.notebook._container.profile import ContainerSpec
    from beanie.platform.admin._action_pages import ActionContext
    from beanie.platform.admin._app import (
        AdminConfig,
        admin_lifespan,
        create_admin_app,
        new_key,
    )
    from beanie.platform.admin._models import ModelAdmin
    from beanie.platform.admin._panel_sessions import (
        SessionSettings,
    )
    from beanie.platform.admin._runner_api import run_notebook_runner
    from beanie.platform.admin.embedded import (
        end_panel_session,
        end_panel_sessions,
    )
except ModuleNotFoundError as error:
    raise missing(error) from error

__all__ = [
    "ActionContext",
    "AdminConfig",
    "Channel",
    "ContainerInfo",
    "ContainerSpec",
    "Executor",
    "ModelAdmin",
    "NotebookMode",
    "SessionSettings",
    "admin_lifespan",
    "create_admin_app",
    "end_panel_session",
    "end_panel_sessions",
    "new_key",
    "run_notebook_runner",
]
