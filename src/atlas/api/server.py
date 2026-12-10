"""Run Atlas OS API server."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import uvicorn

from atlas.api import create_api_app
from atlas.config.loader import load_config
from atlas.runtime.application import AtlasApplication


def main() -> None:
    config_file = Path(os.environ.get("ATLAS_CONFIG_PATH", "configs/atlas.yaml"))
    config = load_config(config_file if config_file.exists() else None)
    app = AtlasApplication(config)
    api_app = create_api_app(app)

    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    kwargs: dict[str, object] = {
        "host": config.api.host,
        "port": config.api.port,
        "loop": "asyncio",
    }
    if config.api.tls_enabled and config.api.tls_certfile and config.api.tls_keyfile:
        kwargs["ssl_certfile"] = config.api.tls_certfile
        kwargs["ssl_keyfile"] = config.api.tls_keyfile

    uvicorn.run(api_app, **kwargs)  # type: ignore[arg-type]


if __name__ == "__main__":
    main()
