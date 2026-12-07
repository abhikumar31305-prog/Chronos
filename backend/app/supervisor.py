from __future__ import annotations

from collections.abc import Sequence
import logging
import os
import signal
import subprocess
import sys
import time

logger = logging.getLogger(__name__)

POLL_INTERVAL_SECONDS = 0.2
API_SHUTDOWN_TIMEOUT_SECONDS = 10
WORKER_SHUTDOWN_TIMEOUT_SECONDS = 265
FORCE_KILL_WAIT_SECONDS = 5
SHUTDOWN_ORDER = ("api", "worker")
ProcessCommand = tuple[str, Sequence[str]]


def build_process_commands() -> tuple[ProcessCommand, ...]:
    port = os.getenv("PORT", "10000")
    return (
        (
            "api",
            (
                sys.executable,
                "-m",
                "uvicorn",
                "app.main:app",
                "--host",
                "0.0.0.0",
                "--port",
                port,
                "--timeout-graceful-shutdown",
                str(API_SHUTDOWN_TIMEOUT_SECONDS),
            ),
        ),
        ("worker", (sys.executable, "-m", "app.worker")),
    )


def _force_kill(process: subprocess.Popen) -> None:
    if os.name == "posix":
        try:
            os.killpg(process.pid, signal.SIGKILL)
            return
        except ProcessLookupError:
            return
    process.kill()


def _stop_child(
    name: str, process: subprocess.Popen, timeout_seconds: int
) -> bool:
    if process.poll() is not None:
        return process.returncode == 0

    logger.info("stopping_critical_child name=%s", name)
    try:
        process.terminate()
    except ProcessLookupError:
        pass

    try:
        return_code = process.wait(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        logger.error(
            "critical_child_shutdown_timeout name=%s timeout_seconds=%d",
            name,
            timeout_seconds,
        )
        _force_kill(process)
        try:
            process.wait(timeout=FORCE_KILL_WAIT_SECONDS)
        except subprocess.TimeoutExpired:
            logger.critical("critical_child_did_not_exit name=%s", name)
            return False
        return False

    if return_code != 0:
        logger.error(
            "critical_child_shutdown_failed name=%s return_code=%d",
            name,
            return_code,
        )
        return False
    return True


def _stop_children(children: list[tuple[str, subprocess.Popen]]) -> bool:
    ordered_names = list(SHUTDOWN_ORDER)
    ordered_names.extend(name for name, _ in children if name not in ordered_names)
    all_stopped_cleanly = True
    for name in ordered_names:
        timeout = (
            API_SHUTDOWN_TIMEOUT_SECONDS
            if name == "api"
            else WORKER_SHUTDOWN_TIMEOUT_SECONDS
        )
        for child_name, process in children:
            if child_name == name:
                all_stopped_cleanly = (
                    _stop_child(child_name, process, timeout)
                    and all_stopped_cleanly
                )
    return all_stopped_cleanly


def run_supervisor(
    commands: Sequence[ProcessCommand] | None = None,
) -> int:
    children: list[tuple[str, subprocess.Popen]] = []
    shutdown_signal: int | None = None
    previous_handlers: dict[int, signal.Handlers] = {}
    shutdown_started = False

    def request_shutdown(signum: int, _frame: object) -> None:
        nonlocal shutdown_signal
        if shutdown_signal is None:
            shutdown_signal = signum

    for signum in (signal.SIGTERM, signal.SIGINT):
        previous_handlers[signum] = signal.signal(signum, request_shutdown)

    try:
        process_commands = build_process_commands() if commands is None else commands
        for name, command in process_commands:
            logger.info("starting_critical_child name=%s", name)
            try:
                process = subprocess.Popen(
                    list(command),
                    start_new_session=os.name == "posix",
                )
            except OSError:
                logger.exception("critical_child_start_failed name=%s", name)
                shutdown_started = True
                _stop_children(children)
                return 1
            children.append((name, process))

        while True:
            for name, process in children:
                return_code = process.poll()
                if return_code is not None:
                    logger.critical(
                        "critical_child_exited_unexpectedly name=%s return_code=%d",
                        name,
                        return_code,
                    )
                    shutdown_started = True
                    _stop_children(children)
                    return 1

            if shutdown_signal is not None:
                logger.info("supervisor_shutdown_requested signal=%d", shutdown_signal)
                shutdown_started = True
                return 0 if _stop_children(children) else 1

            time.sleep(POLL_INTERVAL_SECONDS)
    finally:
        if not shutdown_started:
            _stop_children(children)
        for signum, previous_handler in previous_handlers.items():
            signal.signal(signum, previous_handler)


def main() -> None:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    raise SystemExit(run_supervisor())


if __name__ == "__main__":
    main()
