"""Network management commands and interface helpers for Atlas OS CLI."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

import click
import psutil
from rich.console import Console
from rich.table import Table

from atlas.network import NetworkService

console = Console()


@dataclass
class WifiScanEntry:
    """Parsed Wi-Fi scan result."""

    ssid: str
    bssid: str = ""
    signal_dbm: int = -100
    channel: int = 0
    security: str = "Open"
    frequency_mhz: int = 0


def _parse_netsh_scan(output: str) -> list[WifiScanEntry]:
    """Parse Windows ``netsh wlan show networks mode=bssid`` output."""
    entries: list[WifiScanEntry] = []
    current_ssid = ""
    current_auth = "Open"
    current_bssid = ""
    current_signal = -100
    current_channel = 0

    def _flush() -> None:
        if current_ssid and current_bssid:
            entries.append(
                WifiScanEntry(
                    ssid=current_ssid,
                    bssid=current_bssid,
                    signal_dbm=current_signal,
                    channel=current_channel,
                    security=current_auth,
                )
            )

    for raw in output.splitlines():
        line = raw.strip()
        if line.startswith("SSID ") and ":" in line:
            _flush()
            current_ssid = line.split(":", 1)[1].strip()
            current_auth = "Open"
            current_bssid = ""
            current_signal = -100
            current_channel = 0
        elif line.startswith("Authentication") and ":" in line:
            current_auth = line.split(":", 1)[1].strip()
        elif line.startswith("BSSID ") and ":" in line:
            _flush()
            current_bssid = line.split(":", 1)[1].strip()
            current_signal = -100
            current_channel = 0
        elif line.startswith("Signal") and ":" in line:
            pct_str = line.split(":", 1)[1].strip().rstrip("%")
            if pct_str.isdigit():
                current_signal = -100 + int(pct_str)
        elif line.startswith("Channel") and ":" in line:
            ch_str = line.split(":", 1)[1].strip()
            if ch_str.isdigit():
                current_channel = int(ch_str)
    _flush()
    return entries


@dataclass
class NetworkInterfaceInfo:
    """System network interface details returned by :func:`get_network_interfaces`."""

    name: str
    is_up: bool
    ipv4: str = ""
    ipv6: str = ""
    mac: str = ""
    speed: int = 0


def get_network_interfaces() -> list[NetworkInterfaceInfo]:
    """Return real local network interfaces using ``psutil``."""
    addrs = psutil.net_if_addrs()
    stats = psutil.net_if_stats()
    result: list[NetworkInterfaceInfo] = []
    for iface, addr_list in sorted(addrs.items()):
        st = stats.get(iface)
        is_up = bool(st.isup) if st else False
        speed = int(st.speed) if st else 0
        ipv4 = ""
        ipv6 = ""
        mac = ""
        for a in addr_list:
            fam = getattr(a.family, "name", str(a.family))
            if fam == "AF_INET" and not ipv4:
                ipv4 = a.address
            elif fam == "AF_INET6" and not ipv6:
                ipv6 = a.address
            elif fam in {"AF_LINK", "AF_PACKET"} and not mac:
                mac = a.address
        result.append(
            NetworkInterfaceInfo(
                name=iface,
                is_up=is_up,
                ipv4=ipv4,
                ipv6=ipv6,
                mac=mac,
                speed=speed,
            )
        )
    return result


async def scan_wifi_networks(iface: str | None = None) -> list[object]:
    """Scan Wi-Fi networks using :class:`NetworkService` when available."""
    svc = NetworkService()
    if not await svc.is_available():
        return []
    return list(await svc.scan_wifi(iface))


@click.group(name="network")
def network_group() -> None:
    """Manage network configuration."""
    pass


@network_group.command(name="status")
def network_status() -> None:
    """Show real network interface and connectivity status (M-04)."""
    svc = NetworkService()
    status = asyncio.run(svc.connection_status())
    console.print(
        f"[bold]Connectivity:[/] {status.connectivity} "
        f"(connected={status.connected}, primary={status.primary_device or 'none'})"
    )

    ifaces = get_network_interfaces()
    table = Table(title="Network Interfaces")
    table.add_column("Interface", style="cyan")
    table.add_column("State", style="green")
    table.add_column("IPv4", style="white")
    table.add_column("MAC", style="dim")

    for iface in ifaces:
        table.add_row(iface.name, "UP" if iface.is_up else "DOWN", iface.ipv4 or "-", iface.mac or "-")
    console.print(table)


@network_group.command(name="scan")
def network_scan() -> None:
    """Scan for available Wi-Fi networks."""
    svc = NetworkService()

    async def _scan():
        if not await svc.is_available():
            return None
        return await svc.scan_wifi()

    networks = asyncio.run(_scan())
    if networks is None:
        console.print("[yellow]Wi-Fi scan unavailable: no supported network backend active.[/]")
        return
    if not networks:
        console.print("[dim]No Wi-Fi networks found.[/]")
        return

    table = Table(title="Discovered Wi-Fi Networks")
    table.add_column("SSID", style="cyan")
    table.add_column("Signal", style="green")
    table.add_column("Security", style="yellow")
    for net in networks:
        table.add_row(net.ssid or "<hidden>", f"{net.signal_strength}%", net.security or "open")
    console.print(table)
