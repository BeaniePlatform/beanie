"""
Container mode of the notebook: the pieces that need no Docker.

The runner owns the session table and the fixed profile of a container; an
`Executor` plugin (Docker or Podman, or the fake one of the tests) does the
engine calls. Nothing here is public: users reach it through the setting
`notebook = "container"` of the panel.
"""
