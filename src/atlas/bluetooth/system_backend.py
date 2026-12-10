"""Cross-platform system Bluetooth backend for Atlas OS.

Provides real OS-level Bluetooth inspection and control during PC development
or when ``dbus-next`` is not available:
- Linux fallback: ``bluetoothctl`` CLI (full adapter + device control).
- Windows: built-in PowerShell + WinRT (``Windows.Devices.Radios`` /
  ``Windows.Devices.Bluetooth`` / ``Windows.Devices.Enumeration``).
- macOS: ``system_profiler`` + optional ``blueutil`` CLI.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import platform
import re
import shutil
from typing import Any

from atlas.bluetooth.backend import BluetoothBackend
from atlas.bluetooth.errors import (
    BluetoothOperationError,
    BluetoothUnavailableError,
    DeviceNotFoundError,
)
from atlas.bluetooth.models import AdapterStatus, BluetoothDevice, normalize_mac

logger = logging.getLogger(__name__)

_MAC_IN_LINE_RE = re.compile(r"([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})")
_AEP_MAC_RE = re.compile(r"([0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5})")


async def _exec(cmd: list[str], *, wait_seconds: float = 15.0) -> tuple[int, str, str]:
    """Run an external command cleanly without invoking a shell."""
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=wait_seconds)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return -1, "", "command timed out"
    return (
        proc.returncode if proc.returncode is not None else -1,
        out_b.decode("utf-8", errors="replace"),
        err_b.decode("utf-8", errors="replace"),
    )


def _encode_ps(script: str) -> str:
    return base64.b64encode(script.encode("utf-16le")).decode("ascii")


def _parse_bluetoothctl_show(output: str) -> AdapterStatus:
    """Parse ``bluetoothctl show`` output into ``AdapterStatus``."""
    lower = output.lower()
    if "no default controller available" in lower or not output.strip():
        return AdapterStatus(available=False, powered=False, backend="bluetoothctl")

    addr_match = re.search(r"Controller\s+([0-9A-Fa-f:]{17})", output)
    name: str | None = None
    alias: str | None = None
    powered = False
    discovering = False
    discoverable = False
    pairable = True
    for line in output.splitlines():
        s = line.strip()
        if s.startswith("Name:"):
            name = s.split(":", 1)[1].strip()
        elif s.startswith("Alias:"):
            alias = s.split(":", 1)[1].strip()
        elif s.startswith("Powered:"):
            powered = s.split(":", 1)[1].strip().lower() == "yes"
        elif s.startswith("Discovering:"):
            discovering = s.split(":", 1)[1].strip().lower() == "yes"
        elif s.startswith("Discoverable:"):
            discoverable = s.split(":", 1)[1].strip().lower() == "yes"
        elif s.startswith("Pairable:"):
            pairable = s.split(":", 1)[1].strip().lower() == "yes"

    return AdapterStatus(
        available=bool(addr_match),
        powered=powered,
        discovering=discovering,
        discoverable=discoverable,
        pairable=pairable,
        address=addr_match.group(1).upper() if addr_match else None,
        name=name,
        alias=alias,
        backend="bluetoothctl",
    )


def _parse_bluetoothctl_info(address: str, output: str) -> BluetoothDevice:
    """Parse ``bluetoothctl info <MAC>`` output into ``BluetoothDevice``."""
    name = ""
    alias = ""
    paired = False
    connected = False
    trusted = False
    blocked = False
    icon = ""
    device_class: int | None = None
    rssi: int | None = None
    uuids: list[str] = []

    for line in output.splitlines():
        s = line.strip()
        if s.startswith("Name:"):
            name = s.split(":", 1)[1].strip()
        elif s.startswith("Alias:"):
            alias = s.split(":", 1)[1].strip()
        elif s.startswith("Paired:"):
            paired = s.split(":", 1)[1].strip().lower() == "yes"
        elif s.startswith("Connected:"):
            connected = s.split(":", 1)[1].strip().lower() == "yes"
        elif s.startswith("Trusted:"):
            trusted = s.split(":", 1)[1].strip().lower() == "yes"
        elif s.startswith("Blocked:"):
            blocked = s.split(":", 1)[1].strip().lower() == "yes"
        elif s.startswith("Icon:"):
            icon = s.split(":", 1)[1].strip()
        elif s.startswith("Class:"):
            val = s.split(":", 1)[1].strip().split()[0]
            try:
                device_class = int(val, 16)
            except ValueError:
                pass
        elif s.startswith("RSSI:"):
            m = re.search(r"(-?\d+)", s)
            if m:
                rssi = int(m.group(1))
        elif s.startswith("UUID:"):
            m = re.search(r"\(([0-9a-fA-F-]+)\)", s)
            if m:
                uuids.append(m.group(1).lower())

    return BluetoothDevice(
        address=address,
        name=name,
        alias=alias,
        paired=paired,
        connected=connected,
        trusted=trusted,
        blocked=blocked,
        rssi=rssi,
        icon=icon,
        device_class=device_class,
        uuids=uuids,
    )


def _parse_bluetoothctl_devices(output: str) -> list[tuple[str, str]]:
    """Extract ``(address, name)`` pairs from ``bluetoothctl devices``."""
    results: list[tuple[str, str]] = []
    for line in output.splitlines():
        m = re.match(r"^\s*Device\s+([0-9A-Fa-f:]{17})\s*(.*)$", line)
        if m:
            results.append((m.group(1).upper(), m.group(2).strip()))
    return results


def _winrt_header() -> str:
    return (
        "Add-Type -AssemblyName System.Runtime.WindowsRuntime\n"
        "$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { "
        "$_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and "
        "$_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]\n"
        "function Await-WinRT($op, $t) { "
        "$task = $asTask.MakeGenericMethod($t).Invoke($null, @($op)); "
        "$task.Wait(); return $task.Result }\n"
    )


class SystemBluetoothBackend(BluetoothBackend):
    """Cross-platform Bluetooth backend (``bluetoothctl`` / Windows WinRT / macOS)."""

    def __init__(self, runner: Any = None, system_name: str | None = None) -> None:
        self._runner = runner or _exec
        self._system = (system_name or platform.system()).lower()

    async def is_available(self) -> bool:
        st = await self.status()
        return st.available

    async def status(self) -> AdapterStatus:
        if self._system == "linux":
            return await self._linux_status()
        if self._system == "windows":
            return await self._win_status()
        if self._system == "darwin":
            return await self._mac_status()
        return AdapterStatus(available=False, powered=False, backend="unsupported")

    async def set_power(self, on: bool) -> AdapterStatus:
        if self._system == "linux":
            return await self._linux_set_power(on)
        if self._system == "windows":
            return await self._win_set_power(on)
        if self._system == "darwin":
            return await self._mac_set_power(on)
        raise BluetoothUnavailableError(f"Unsupported platform: {self._system}")

    async def list_devices(self, paired_only: bool = False) -> list[BluetoothDevice]:
        if self._system == "linux":
            return await self._linux_list_devices(paired_only=paired_only)
        if self._system == "windows":
            return await self._win_list_devices(paired_only=paired_only)
        if self._system == "darwin":
            return await self._mac_list_devices(paired_only=paired_only)
        raise BluetoothUnavailableError(f"Unsupported platform: {self._system}")

    async def scan(self, duration: int = 8) -> list[BluetoothDevice]:
        if self._system == "linux":
            return await self._linux_scan(duration)
        if self._system == "windows":
            return await self._win_scan(duration)
        if self._system == "darwin":
            return await self._mac_scan(duration)
        raise BluetoothUnavailableError(f"Unsupported platform: {self._system}")

    async def pair(self, address: str) -> BluetoothDevice:
        addr = normalize_mac(address)
        if self._system == "linux":
            return await self._linux_device_cmd("pair", addr)
        if self._system == "windows":
            return await self._win_pair(addr)
        if self._system == "darwin":
            return await self._mac_device_cmd("pair", addr)
        raise BluetoothUnavailableError(f"Unsupported platform: {self._system}")

    async def connect(self, address: str) -> BluetoothDevice:
        addr = normalize_mac(address)
        if self._system == "linux":
            return await self._linux_device_cmd("connect", addr)
        if self._system == "windows":
            return await self._win_connect(addr)
        if self._system == "darwin":
            return await self._mac_device_cmd("connect", addr)
        raise BluetoothUnavailableError(f"Unsupported platform: {self._system}")

    async def disconnect(self, address: str) -> BluetoothDevice:
        addr = normalize_mac(address)
        if self._system == "linux":
            return await self._linux_device_cmd("disconnect", addr)
        if self._system == "windows":
            raise BluetoothOperationError(
                "Windows WinRT does not expose programmatic Classic disconnect; use Windows Bluetooth settings or unpair"
            )
        if self._system == "darwin":
            return await self._mac_device_cmd("disconnect", addr)
        raise BluetoothUnavailableError(f"Unsupported platform: {self._system}")

    async def trust(self, address: str, trusted: bool = True) -> BluetoothDevice:
        addr = normalize_mac(address)
        if self._system == "linux":
            return await self._linux_device_cmd("trust" if trusted else "untrust", addr)
        if self._system in ("windows", "darwin"):
            devices = await self.list_devices()
            for dev in devices:
                if dev.address == addr:
                    dev.trusted = trusted if dev.paired else False
                    return dev
            raise DeviceNotFoundError(f"Bluetooth device {addr} not found")
        raise BluetoothUnavailableError(f"Unsupported platform: {self._system}")

    async def remove(self, address: str) -> None:
        addr = normalize_mac(address)
        if self._system == "linux":
            await self._linux_device_cmd("remove", addr, return_device=False)
            return
        if self._system == "windows":
            await self._win_remove(addr)
            return
        if self._system == "darwin":
            await self._mac_device_cmd("unpair", addr, return_device=False)
            return
        raise BluetoothUnavailableError(f"Unsupported platform: {self._system}")

    # ------------------------------------------------------------------
    # Linux bluetoothctl implementation
    # ------------------------------------------------------------------

    def _require_bluetoothctl(self) -> str:
        exe = shutil.which("bluetoothctl") if self._runner is _exec else "bluetoothctl"
        if not exe:
            raise BluetoothUnavailableError("Neither BlueZ D-Bus nor bluetoothctl is available")
        return exe

    async def _linux_status(self) -> AdapterStatus:
        if self._runner is _exec and not shutil.which("bluetoothctl"):
            return AdapterStatus(available=False, powered=False, backend="bluetoothctl")
        rc, out, _ = await self._runner(["bluetoothctl", "show"], wait_seconds=5.0)
        if rc != 0 and not out:
            return AdapterStatus(available=False, powered=False, backend="bluetoothctl")
        return _parse_bluetoothctl_show(out)

    async def _linux_set_power(self, on: bool) -> AdapterStatus:
        self._require_bluetoothctl()
        st = await self._linux_status()
        if not st.available:
            raise BluetoothUnavailableError("No Bluetooth controller available")
        rc, out, err = await self._runner(["bluetoothctl", "power", "on" if on else "off"], wait_seconds=6.0)
        if rc != 0:
            raise BluetoothOperationError(err.strip() or out.strip() or "Failed to set adapter power")
        return await self._linux_status()

    async def _linux_list_devices(self, *, paired_only: bool = False) -> list[BluetoothDevice]:
        self._require_bluetoothctl()
        st = await self._linux_status()
        if not st.available:
            raise BluetoothUnavailableError("No Bluetooth controller available")
        cmd = ["bluetoothctl", "devices", "Paired"] if paired_only else ["bluetoothctl", "devices"]
        rc, out, err = await self._runner(cmd, wait_seconds=5.0)
        if rc != 0 and paired_only:
            # Older bluetoothctl uses `paired-devices`
            rc, out, err = await self._runner(["bluetoothctl", "paired-devices"], wait_seconds=5.0)
        if rc != 0:
            raise BluetoothOperationError(err.strip() or out.strip() or "Failed to list devices")
        devices: list[BluetoothDevice] = []
        for addr, name in _parse_bluetoothctl_devices(out):
            irc, iout, _ = await self._runner(["bluetoothctl", "info", addr], wait_seconds=4.0)
            if irc == 0 and iout.strip():
                dev = _parse_bluetoothctl_info(addr, iout)
            else:
                dev = BluetoothDevice(address=addr, name=name)
            if paired_only and not dev.paired:
                continue
            devices.append(dev)
        return devices

    async def _linux_scan(self, duration: int) -> list[BluetoothDevice]:
        self._require_bluetoothctl()
        st = await self._linux_status()
        if not st.available:
            raise BluetoothUnavailableError("No Bluetooth controller available")
        if not st.powered:
            raise BluetoothOperationError("Bluetooth adapter is powered off")
        sec = max(1, duration)
        await self._runner(["bluetoothctl", "--timeout", str(sec), "scan", "on"], wait_seconds=sec + 5.0)
        return await self._linux_list_devices(paired_only=False)

    async def _linux_device_cmd(
        self, verb: str, addr: str, *, return_device: bool = True
    ) -> BluetoothDevice:
        self._require_bluetoothctl()
        st = await self._linux_status()
        if not st.available:
            raise BluetoothUnavailableError("No Bluetooth controller available")
        rc, out, err = await self._runner(["bluetoothctl", verb, addr], wait_seconds=25.0)
        combined = f"{out}\n{err}".lower()
        if "not available" in combined and "device" in combined:
            raise DeviceNotFoundError(f"Bluetooth device {addr} not found")
        if rc != 0:
            raise BluetoothOperationError(err.strip() or out.strip() or f"bluetoothctl {verb} failed")
        if not return_device:
            return BluetoothDevice(address=addr)
        irc, iout, _ = await self._runner(["bluetoothctl", "info", addr], wait_seconds=4.0)
        if irc == 0 and iout.strip():
            return _parse_bluetoothctl_info(addr, iout)
        return BluetoothDevice(address=addr)

    # ------------------------------------------------------------------
    # Windows WinRT implementation (real OS hardware queries)
    # ------------------------------------------------------------------

    async def _run_ps(self, script: str, *, wait_seconds: float = 15.0) -> tuple[int, str, str]:
        return await self._runner(
            ["powershell", "-NoProfile", "-EncodedCommand", _encode_ps(script)],
            wait_seconds=wait_seconds,
        )

    async def _win_status(self) -> AdapterStatus:
        ps = (
            _winrt_header()
            + """
$radios = Await-WinRT ([Windows.Devices.Radios.Radio, Windows.System.Devices, ContentType=WindowsRuntime]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
$bt = @($radios | Where-Object { $_.Kind -eq 'Bluetooth' })
$adapter = Await-WinRT ([Windows.Devices.Bluetooth.BluetoothAdapter, Windows.Devices.Bluetooth, ContentType=WindowsRuntime]::GetDefaultAsync()) ([Windows.Devices.Bluetooth.BluetoothAdapter])
if ($bt.Count -eq 0 -and $null -eq $adapter) {
    @{ available = $false; powered = $false } | ConvertTo-Json -Compress
    exit 0
}
$r = $bt | Select-Object -First 1
$addrHex = if ($adapter -and $adapter.BluetoothAddress) { ('{0:X12}' -f $adapter.BluetoothAddress) -replace '..(?!$)', '$0:' } else { $null }
@{
    available = $true
    powered = if ($r) { ($r.State -eq 'On') } else { $true }
    address = $addrHex
    name = if ($r) { $r.Name } else { $env:COMPUTERNAME }
    alias = if ($r) { $r.Name } else { $env:COMPUTERNAME }
} | ConvertTo-Json -Compress
"""
        )
        rc, out, _ = await self._run_ps(ps, wait_seconds=10.0)
        if rc != 0 or not out.strip():
            return AdapterStatus(available=False, powered=False, backend="windows-winrt")
        try:
            data = json.loads(out.strip().splitlines()[-1])
        except json.JSONDecodeError:
            return AdapterStatus(available=False, powered=False, backend="windows-winrt")
        return AdapterStatus(
            available=bool(data.get("available", False)),
            powered=bool(data.get("powered", False)),
            address=data.get("address") or None,
            name=data.get("name") or None,
            alias=data.get("alias") or None,
            backend="windows-winrt",
        )

    async def _win_set_power(self, on: bool) -> AdapterStatus:
        target = "On" if on else "Off"
        ps = (
            _winrt_header()
            + f"""
$radios = Await-WinRT ([Windows.Devices.Radios.Radio, Windows.System.Devices, ContentType=WindowsRuntime]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
$bt = $radios | Where-Object {{ $_.Kind -eq 'Bluetooth' }} | Select-Object -First 1
if ($null -eq $bt) {{ Write-Error 'NO_ADAPTER'; exit 2 }}
$state = [Windows.Devices.Radios.RadioState]::{target}
$res = Await-WinRT ($bt.SetStateAsync($state)) ([Windows.Devices.Radios.RadioAccessStatus])
if ($res -ne 'Allowed') {{ Write-Error ("ACCESS_" + $res); exit 3 }}
Write-Output 'OK'
"""
        )
        rc, _out, err = await self._run_ps(ps, wait_seconds=10.0)
        if rc == 2 or "NO_ADAPTER" in err:
            raise BluetoothUnavailableError("No Bluetooth radio found on Windows host")
        if rc != 0:
            raise BluetoothOperationError(err.strip() or f"Failed to set Windows Bluetooth power={on}")
        return await self._win_status()

    async def _win_query_devices(self, paired: bool) -> list[BluetoothDevice]:
        flag = "$true" if paired else "$false"
        ps = (
            _winrt_header()
            + f"""
$sel = [Windows.Devices.Bluetooth.BluetoothDevice, Windows.Devices.Bluetooth, ContentType=WindowsRuntime]::GetDeviceSelectorFromPairingState({flag})
$infos = Await-WinRT ([Windows.Devices.Enumeration.DeviceInformation, Windows.Devices.Enumeration, ContentType=WindowsRuntime]::FindAllAsync($sel)) ([Windows.Devices.Enumeration.DeviceInformationCollection])
$items = @()
foreach ($info in $infos) {{
    $btDev = $null
    try {{
        $btDev = Await-WinRT ([Windows.Devices.Bluetooth.BluetoothDevice]::FromIdAsync($info.Id)) ([Windows.Devices.Bluetooth.BluetoothDevice])
    }} catch {{}}
    $addr = ''
    $conn = $false
    $cls = $null
    $isAudio = $false
    if ($btDev) {{
        if ($btDev.BluetoothAddress) {{
            $addr = ('{{0:X12}}' -f $btDev.BluetoothAddress) -replace '..(?!$)', '$0:'
        }}
        $conn = ($btDev.ConnectionStatus -eq 'Connected')
        if ($btDev.ClassOfDevice) {{
            $cls = [int]$btDev.ClassOfDevice.RawValue
            if ($btDev.ClassOfDevice.MajorClass -eq 'AudioVideo') {{ $isAudio = $true }}
        }}
    }}
    if (-not $addr -and $info.Id -match '([0-9a-fA-F]{{2}}:[0-9a-fA-F]{{2}}:[0-9a-fA-F]{{2}}:[0-9a-fA-F]{{2}}:[0-9a-fA-F]{{2}}:[0-9a-fA-F]{{2}})') {{
        $addr = $matches[1].ToUpper()
    }}
    if ($addr) {{
        $items += [pscustomobject]@{{
            id = $info.Id
            address = $addr
            name = $info.Name
            paired = [bool]$info.Pairing.IsPaired
            connected = [bool]$conn
            device_class = $cls
            is_audio = [bool]$isAudio
        }}
    }}
}}
$items | ConvertTo-Json -Compress
"""
        )
        rc, out, _ = await self._run_ps(ps, wait_seconds=20.0)
        if rc != 0 or not out.strip():
            return []
        try:
            parsed = json.loads(out.strip())
        except json.JSONDecodeError:
            return []
        rows = parsed if isinstance(parsed, list) else [parsed]
        devices: list[BluetoothDevice] = []
        seen: set[str] = set()
        for row in rows:
            addr = normalize_mac(str(row.get("address", "")))
            if not addr or addr in seen:
                continue
            seen.add(addr)
            devices.append(
                BluetoothDevice(
                    address=addr,
                    name=str(row.get("name") or addr),
                    paired=bool(row.get("paired", paired)),
                    connected=bool(row.get("connected", False)),
                    trusted=bool(row.get("paired", paired)),
                    device_class=row.get("device_class"),
                    is_audio=True if row.get("is_audio") else None,
                )
            )
        return devices

    async def _win_list_devices(self, *, paired_only: bool = False) -> list[BluetoothDevice]:
        st = await self._win_status()
        if not st.available:
            raise BluetoothUnavailableError("No Bluetooth adapter available on Windows host")
        paired = await self._win_query_devices(paired=True)
        if paired_only:
            return paired
        unpaired = await self._win_query_devices(paired=False)
        by_addr = {d.address: d for d in unpaired}
        for d in paired:
            by_addr[d.address] = d
        return list(by_addr.values())

    async def _win_scan(self, duration: int) -> list[BluetoothDevice]:
        st = await self._win_status()
        if not st.available:
            raise BluetoothUnavailableError("No Bluetooth adapter available on Windows host")
        if not st.powered:
            raise BluetoothOperationError("Bluetooth adapter is powered off")
        await asyncio.sleep(min(2, max(1, duration)))
        return await self._win_list_devices(paired_only=False)

    async def _win_pair(self, addr: str) -> BluetoothDevice:
        st = await self._win_status()
        if not st.available:
            raise BluetoothUnavailableError("No Bluetooth adapter available on Windows host")
        ps = (
            _winrt_header()
            + f"""
$target = '{addr}'
$pairedSel = [Windows.Devices.Bluetooth.BluetoothDevice, Windows.Devices.Bluetooth, ContentType=WindowsRuntime]::GetDeviceSelectorFromPairingState($true)
$unpairedSel = [Windows.Devices.Bluetooth.BluetoothDevice]::GetDeviceSelectorFromPairingState($false)
$all = @()
$all += Await-WinRT ([Windows.Devices.Enumeration.DeviceInformation, Windows.Devices.Enumeration, ContentType=WindowsRuntime]::FindAllAsync($pairedSel)) ([Windows.Devices.Enumeration.DeviceInformationCollection])
$all += Await-WinRT ([Windows.Devices.Enumeration.DeviceInformation]::FindAllAsync($unpairedSel)) ([Windows.Devices.Enumeration.DeviceInformationCollection])
$match = $null
foreach ($d in $all) {{
    $bt = Await-WinRT ([Windows.Devices.Bluetooth.BluetoothDevice]::FromIdAsync($d.Id)) ([Windows.Devices.Bluetooth.BluetoothDevice])
    if ($bt -and $bt.BluetoothAddress) {{
        $a = (('{{0:X12}}' -f $bt.BluetoothAddress) -replace '..(?!$)', '$0:').ToUpper()
        if ($a -eq $target) {{ $match = $d; break }}
    }}
}}
if ($null -eq $match) {{ Write-Error 'NOT_FOUND'; exit 4 }}
if (-not $match.Pairing.IsPaired) {{
    $res = Await-WinRT ($match.Pairing.PairAsync()) ([Windows.Devices.Enumeration.DevicePairingResult])
    if ($res.Status -ne 'Paired' -and $res.Status -ne 'AlreadyPaired') {{
        Write-Error ("PAIR_" + $res.Status); exit 5
    }}
}}
Write-Output 'PAIRED'
"""
        )
        rc, _out, err = await self._run_ps(ps, wait_seconds=25.0)
        if rc == 4 or "NOT_FOUND" in err:
            raise DeviceNotFoundError(f"Bluetooth device {addr} not found")
        if rc != 0:
            raise BluetoothOperationError(err.strip() or f"Pairing with {addr} failed")
        for dev in await self._win_list_devices(paired_only=True):
            if dev.address == addr:
                return dev
        return BluetoothDevice(address=addr, paired=True)

    async def _win_connect(self, addr: str) -> BluetoothDevice:
        devices = await self._win_list_devices(paired_only=False)
        for dev in devices:
            if dev.address == addr:
                if dev.connected:
                    return dev
                if not dev.paired:
                    return await self._win_pair(addr)
                raise BluetoothOperationError(
                    f"Device {addr} is paired on Windows; connect audio from Windows Bluetooth settings or audio output tray"
                )
        raise DeviceNotFoundError(f"Bluetooth device {addr} not found")

    async def _win_remove(self, addr: str) -> None:
        st = await self._win_status()
        if not st.available:
            raise BluetoothUnavailableError("No Bluetooth adapter available on Windows host")
        ps = (
            _winrt_header()
            + f"""
$target = '{addr}'
$sel = [Windows.Devices.Bluetooth.BluetoothDevice, Windows.Devices.Bluetooth, ContentType=WindowsRuntime]::GetDeviceSelectorFromPairingState($true)
$infos = Await-WinRT ([Windows.Devices.Enumeration.DeviceInformation, Windows.Devices.Enumeration, ContentType=WindowsRuntime]::FindAllAsync($sel)) ([Windows.Devices.Enumeration.DeviceInformationCollection])
$match = $null
foreach ($d in $infos) {{
    $bt = Await-WinRT ([Windows.Devices.Bluetooth.BluetoothDevice]::FromIdAsync($d.Id)) ([Windows.Devices.Bluetooth.BluetoothDevice])
    if ($bt -and $bt.BluetoothAddress) {{
        $a = (('{{0:X12}}' -f $bt.BluetoothAddress) -replace '..(?!$)', '$0:').ToUpper()
        if ($a -eq $target) {{ $match = $d; break }}
    }}
}}
if ($null -eq $match) {{ Write-Error 'NOT_FOUND'; exit 4 }}
$res = Await-WinRT ($match.Pairing.UnpairAsync()) ([Windows.Devices.Enumeration.DeviceUnpairingResult])
if ($res.Status -ne 'Unpaired' -and $res.Status -ne 'AlreadyUnpaired') {{
    Write-Error ("UNPAIR_" + $res.Status); exit 5
}}
"""
        )
        rc, _out, err = await self._run_ps(ps, wait_seconds=20.0)
        if rc == 4 or "NOT_FOUND" in err:
            raise DeviceNotFoundError(f"Bluetooth device {addr} not found")
        if rc != 0:
            raise BluetoothOperationError(err.strip() or f"Removing {addr} failed")

    # ------------------------------------------------------------------
    # macOS system_profiler / blueutil implementation
    # ------------------------------------------------------------------

    async def _mac_status(self) -> AdapterStatus:
        rc, out, _ = await self._runner(["system_profiler", "SPBluetoothDataType", "-json"], wait_seconds=8.0)
        if rc != 0 or not out.strip():
            return AdapterStatus(available=False, powered=False, backend="macos")
        try:
            payload = json.loads(out)
            entries = payload.get("SPBluetoothDataType", [])
            ctrl = entries[0].get("controller_properties", {}) if entries else {}
            state_str = str(ctrl.get("controller_state", "")).lower()
            powered = "on" in state_str or state_str == "attrib_on"
            return AdapterStatus(
                available=bool(ctrl),
                powered=powered,
                address=str(ctrl.get("controller_address", "")).upper() or None,
                name="macOS Bluetooth",
                backend="macos",
            )
        except Exception:
            return AdapterStatus(available=False, powered=False, backend="macos")

    async def _mac_set_power(self, on: bool) -> AdapterStatus:
        if self._runner is _exec and not shutil.which("blueutil"):
            raise BluetoothOperationError("Install blueutil on macOS to toggle Bluetooth power")
        rc, _out, err = await self._runner(["blueutil", "--power", "1" if on else "0"], wait_seconds=5.0)
        if rc != 0:
            raise BluetoothOperationError(err.strip() or "blueutil --power failed")
        return await self._mac_status()

    async def _mac_list_devices(self, *, paired_only: bool = False) -> list[BluetoothDevice]:
        if self._runner is _exec and shutil.which("blueutil"):
            rc, out, _ = await self._runner(["blueutil", "--paired", "--format", "json"], wait_seconds=5.0)
            if rc == 0 and out.strip():
                try:
                    rows = json.loads(out)
                    return [
                        BluetoothDevice(
                            address=str(r.get("address", "")),
                            name=str(r.get("name", "")),
                            paired=bool(r.get("paired", True)),
                            connected=bool(r.get("connected", False)),
                        )
                        for r in rows
                        if r.get("address")
                    ]
                except Exception:
                    pass
        rc, out, _ = await self._runner(["system_profiler", "SPBluetoothDataType", "-json"], wait_seconds=8.0)
        if rc != 0 or not out.strip():
            return []
        devices: list[BluetoothDevice] = []
        try:
            data = json.loads(out).get("SPBluetoothDataType", [{}])[0]
            for key, connected_flag in (("device_connected", True), ("device_not_connected", False)):
                for item in data.get(key, []) or []:
                    for name, info in item.items():
                        addr = str(info.get("device_address", ""))
                        if addr:
                            devices.append(
                                BluetoothDevice(
                                    address=addr,
                                    name=name,
                                    paired=True,
                                    connected=connected_flag,
                                )
                            )
        except Exception:
            return []
        return [d for d in devices if not paired_only or d.paired]

    async def _mac_scan(self, duration: int) -> list[BluetoothDevice]:
        if self._runner is _exec and not shutil.which("blueutil"):
            return await self._mac_list_devices(paired_only=False)
        rc, out, err = await self._runner(
            ["blueutil", "--inquiry", str(max(1, duration)), "--format", "json"],
            wait_seconds=duration + 5.0,
        )
        if rc != 0:
            raise BluetoothOperationError(err.strip() or "blueutil --inquiry failed")
        try:
            rows = json.loads(out or "[]")
            return [
                BluetoothDevice(
                    address=str(r.get("address", "")),
                    name=str(r.get("name", "")),
                    paired=bool(r.get("paired", False)),
                    connected=bool(r.get("connected", False)),
                )
                for r in rows
                if r.get("address")
            ]
        except Exception:
            return []

    async def _mac_device_cmd(
        self, verb: str, addr: str, *, return_device: bool = True
    ) -> BluetoothDevice:
        if self._runner is _exec and not shutil.which("blueutil"):
            raise BluetoothOperationError("Install blueutil on macOS for Bluetooth device operations")
        rc, _out, err = await self._runner(["blueutil", f"--{verb}", addr], wait_seconds=15.0)
        if rc != 0:
            raise BluetoothOperationError(err.strip() or f"blueutil --{verb} failed")
        if not return_device:
            return BluetoothDevice(address=addr)
        for d in await self._mac_list_devices():
            if d.address == addr:
                return d
        return BluetoothDevice(address=addr, paired=(verb == "pair"), connected=(verb == "connect"))
