"""Plugin: my-test-plugin"""

from __future__ import annotations

from typing import Any


class Plugin:
    """Plugin entry point for Atlas OS."""

    def __init__(self) -> None:
        self.name = "my-test-plugin"
        self.version = "0.1.0"

    async def initialize(self, app: Any = None) -> None:
        """Initialize the plugin."""
        print(f"Initializing {self.name} plugin")

    async def shutdown(self) -> None:
        """Shutdown the plugin."""
        print(f"Shutting down {self.name} plugin")

    def get_commands(self) -> list:
        """Return Click command groups for CLI integration."""
        return []
