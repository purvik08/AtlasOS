"""Plugin management commands for Atlas OS CLI."""

from __future__ import annotations

import click
from rich.console import Console
from rich.table import Table

from atlas.plugins.core import PluginManager

console = Console()


@click.group(name="plugins")
def plugins_group():
    """Manage Atlas OS plugins."""
    pass


@plugins_group.command(name="list")
@click.pass_context
def plugin_list(ctx):
    """List real discovered plugins in plugins_dir (M-04)."""
    app = ctx.obj.get("app") if ctx.obj else None
    plugins_dir = getattr(getattr(app, "config", None), "plugins_dir", "./plugins")
    pm = PluginManager(plugins_dir=plugins_dir)
    discovered = pm.discover()

    if not discovered:
        console.print(f"[dim]No plugins installed in {plugins_dir}.[/]")
        return

    table = Table(title=f"Installed Plugins ({len(discovered)})")
    table.add_column("Name", style="cyan")
    table.add_column("Version", style="green")
    table.add_column("Status", style="yellow")
    table.add_column("Trusted", style="white")
    for p in discovered.values():
        table.add_row(
            p.manifest.name,
            p.manifest.version,
            "enabled" if p.enabled else "disabled",
            "yes" if p.manifest.trusted else "no",
        )
    console.print(table)
