"""Registers the KubeDeploy daily backup Windows Scheduled Task in DISABLED state.

Uses native Windows ScheduledTasks PowerShell cmdlets cleanly without extra containers,
third-party schedulers, or stored passwords. Remains disabled until explicitly enabled.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Callable, Optional, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TASK_NAME = "KubeDeploy-Daily-Backup"
DEFAULT_BACKUP_ROOT = Path(r"G:\KubeDeploy-Backups")
DEFAULT_TRIGGER_TIME = "02:00"
DEFAULT_PYTHON_EXE = REPO_ROOT / "backend" / "venv" / "Scripts" / "python.exe"
DEFAULT_BACKUP_SCRIPT = REPO_ROOT / "scripts" / "backup_platform.py"


@dataclass(frozen=True)
class ScheduledTaskSpec:
    task_name: str
    execute: str
    arguments: str
    working_directory: str
    user_id: str
    logon_type: str
    trigger_time: str
    keep_daily: int
    keep_weekly: int
    enabled: bool
    multiple_instances: str


def resolve_current_windows_user(
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> str:
    if os.name != "nt":
        return "local-user"
    proc = runner(["whoami"], capture_output=True, check=True)
    user = proc.stdout.decode("utf-8", errors="replace").strip()
    if not user or any(ch in user for ch in ("\r", "\n", '"', "'", "&", "|", ";")):
        raise RuntimeError(f"Unsafe Windows user identity: {user!r}")
    return user


def build_task_spec(
    *,
    task_name: str = DEFAULT_TASK_NAME,
    backup_root: Path = DEFAULT_BACKUP_ROOT,
    trigger_time: str = DEFAULT_TRIGGER_TIME,
    keep_daily: int = 7,
    keep_weekly: int = 4,
    user_id: Optional[str] = None,
    enabled: bool = False,
) -> ScheduledTaskSpec:
    """Builds a validated disabled Windows Scheduled Task definition."""
    if enabled:
        raise ValueError("Refusing to create enabled scheduled task automatically; keep enabled=False.")
    resolved_user = user_id or resolve_current_windows_user()
    arguments = (
        f'"{DEFAULT_BACKUP_SCRIPT}" --backup-root "{backup_root}" '
        f"--keep-daily {keep_daily} --keep-weekly {keep_weekly}"
    )
    return ScheduledTaskSpec(
        task_name=task_name,
        execute=str(DEFAULT_PYTHON_EXE),
        arguments=arguments,
        working_directory=str(REPO_ROOT),
        user_id=resolved_user,
        logon_type="Interactive",
        trigger_time=trigger_time,
        keep_daily=keep_daily,
        keep_weekly=keep_weekly,
        enabled=False,
        multiple_instances="IgnoreNew",
    )


def build_powershell_registration_script(spec: ScheduledTaskSpec) -> str:
    """Renders deterministic PowerShell ScheduledTasks registration script (Disabled state)."""
    if spec.enabled:
        raise ValueError("Task specification must remain disabled on creation.")
    return (
        f"$action = New-ScheduledTaskAction -Execute '{spec.execute}' "
        f"-Argument '{spec.arguments.replace(chr(39), chr(39)*2)}' "
        f"-WorkingDirectory '{spec.working_directory}'; "
        f"$trigger = New-ScheduledTaskTrigger -Daily -At '{spec.trigger_time}'; "
        f"$principal = New-ScheduledTaskPrincipal -UserId '{spec.user_id}' "
        f"-LogonType {spec.logon_type} -RunLevel Limited; "
        f"$settings = New-ScheduledTaskSettingsSet -MultipleInstances {spec.multiple_instances} "
        f"-AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable "
        f"-ExecutionTimeLimit (New-TimeSpan -Hours 1); "
        f"$task = Register-ScheduledTask -TaskName '{spec.task_name}' -Action $action "
        f"-Trigger $trigger -Principal $principal -Settings $settings "
        f"-Description 'KubeDeploy Phase 6D verified daily off-repo backup (7 daily / 4 weekly)' -Force; "
        f"Disable-ScheduledTask -TaskName '{spec.task_name}' | Out-Null; "
        f"Get-ScheduledTask -TaskName '{spec.task_name}' | "
        f"Select-Object TaskName, State, @{{N='UserId';E={{$_.Principal.UserId}}}}, "
        f"@{{N='LogonType';E={{$_.Principal.LogonType}}}}, "
        f"@{{N='MultipleInstances';E={{$_.Settings.MultipleInstances}}}}, "
        f"@{{N='Execute';E={{$_.Actions[0].Execute}}}}, "
        f"@{{N='Arguments';E={{$_.Actions[0].Arguments}}}}, "
        f"@{{N='WorkingDirectory';E={{$_.Actions[0].WorkingDirectory}}}} | ConvertTo-Json -Depth 3"
    )


def register_disabled_backup_task(
    spec: ScheduledTaskSpec,
    *,
    runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> dict[str, Any]:
    if os.name != "nt":
        raise RuntimeError("Windows Task Scheduler registration is supported only on Windows.")
    ps_script = build_powershell_registration_script(spec)
    proc = runner(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_script],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"Failed to register scheduled task '{spec.task_name}': {err}")
    return json.loads(proc.stdout.decode("utf-8", errors="replace"))


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Register KubeDeploy daily backup Windows Scheduled Task in Disabled state."
    )
    parser.add_argument("--task-name", default=DEFAULT_TASK_NAME)
    parser.add_argument("--backup-root", type=Path, default=DEFAULT_BACKUP_ROOT)
    parser.add_argument("--trigger-time", default=DEFAULT_TRIGGER_TIME)
    parser.add_argument("--keep-daily", type=int, default=7)
    parser.add_argument("--keep-weekly", type=int, default=4)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    spec = build_task_spec(
        task_name=args.task_name,
        backup_root=args.backup_root,
        trigger_time=args.trigger_time,
        keep_daily=args.keep_daily,
        keep_weekly=args.keep_weekly,
        enabled=False,
    )
    if args.dry_run:
        print(json.dumps(asdict(spec), indent=2))
        return 0

    registered = register_disabled_backup_task(spec)
    print(json.dumps(registered, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
