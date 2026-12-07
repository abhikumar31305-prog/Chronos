import signal
import sys

import app.supervisor as supervisor


class FakeProcess:
    def __init__(self, returncode=None, name="child", events=None) -> None:
        self.returncode = returncode
        self.name = name
        self.events = events
        self.terminate_calls = 0
        self.kill_calls = 0

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminate_calls += 1
        if self.events is not None:
            self.events.append(self.name)
        self.returncode = 0

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.kill_calls += 1
        self.returncode = -signal.SIGKILL


def test_build_process_commands_uses_render_port_and_single_worker(monkeypatch) -> None:
    monkeypatch.setenv("PORT", "4317")

    commands = supervisor.build_process_commands()

    assert [name for name, _ in commands] == ["api", "worker"]
    api_command = commands[0][1]
    assert api_command[api_command.index("--host") + 1] == "0.0.0.0"
    assert api_command[api_command.index("--port") + 1] == "4317"
    assert commands[1][1][-2:] == ("-m", "app.worker")


def test_unexpected_child_exit_fails_supervisor_and_stops_peer(
    monkeypatch,
) -> None:
    api_process = FakeProcess(returncode=2)
    worker_process = FakeProcess()
    processes = iter((api_process, worker_process))
    monkeypatch.setattr(
        supervisor.subprocess,
        "Popen",
        lambda *_args, **_kwargs: next(processes),
    )

    result = supervisor.run_supervisor(
        (("api", ("api-command",)), ("worker", ("worker-command",)))
    )

    assert result == 1
    assert worker_process.terminate_calls == 1


def test_supervisor_starts_real_children_and_detects_exit() -> None:
    result = supervisor.run_supervisor(
        (
            ("api", (sys.executable, "-c", "raise SystemExit(4)")),
            ("worker", (sys.executable, "-c", "import time; time.sleep(30)")),
        )
    )

    assert result == 1


def test_sigterm_stops_api_then_worker_cleanly(monkeypatch) -> None:
    termination_order = []
    api_process = FakeProcess(name="api", events=termination_order)
    worker_process = FakeProcess(name="worker", events=termination_order)
    processes = iter((api_process, worker_process))
    monkeypatch.setattr(
        supervisor.subprocess,
        "Popen",
        lambda *_args, **_kwargs: next(processes),
    )

    handlers = {}

    def record_signal(signum, handler):
        previous = handlers.get(signum, signal.SIG_DFL)
        handlers[signum] = handler
        return previous

    monkeypatch.setattr(supervisor.signal, "signal", record_signal)
    signal_sent = False

    def send_sigterm(_delay):
        nonlocal signal_sent
        if not signal_sent:
            signal_sent = True
            handlers[signal.SIGTERM](signal.SIGTERM, None)

    monkeypatch.setattr(supervisor.time, "sleep", send_sigterm)

    result = supervisor.run_supervisor(
        (("api", ("api-command",)), ("worker", ("worker-command",)))
    )

    assert result == 0
    assert api_process.terminate_calls == 1
    assert worker_process.terminate_calls == 1
    assert termination_order == ["api", "worker"]


def test_startup_failure_stops_already_started_child(monkeypatch) -> None:
    api_process = FakeProcess()
    popen_results = iter((api_process, OSError("worker could not start")))

    def start_child(*_args, **_kwargs):
        result = next(popen_results)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(supervisor.subprocess, "Popen", start_child)

    result = supervisor.run_supervisor(
        (("api", ("api-command",)), ("worker", ("worker-command",)))
    )

    assert result == 1
    assert api_process.terminate_calls == 1


def test_worker_uses_shared_analysis_queue(monkeypatch, tmp_path) -> None:
    import rq
    import app.worker as worker
    from app.job_service import QUEUE_NAME

    queue_names = []
    worker_calls = []

    class FakeQueue:
        def __init__(self, name, connection):
            self.name = name
            queue_names.append(name)

    class FakeWorker:
        def __init__(self, queues, connection, worker_ttl):
            worker_calls.append((queues, connection, worker_ttl))

        def work(self, with_scheduler=False):
            worker_calls.append(with_scheduler)

    monkeypatch.setenv("CHRONOS_WORKER_TEMP_DIR", str(tmp_path))
    monkeypatch.setenv("CHRONOS_RQ_WORKER_TTL_SECONDS", "250")
    monkeypatch.setattr(worker.tempfile, "tempdir", None)
    monkeypatch.setattr(worker, "rq_redis_connection", lambda: "redis")
    monkeypatch.setattr(rq, "Queue", FakeQueue)
    monkeypatch.setattr(rq, "Worker", FakeWorker)

    worker.run_worker()

    assert queue_names == [QUEUE_NAME]
    assert worker_calls[0][1] == "redis"
    assert worker_calls[0][0][0].name == QUEUE_NAME
    assert worker_calls[0][2] == 250
    assert worker_calls[1] is True


def test_api_and_worker_redis_clients_use_the_same_configured_url(monkeypatch) -> None:
    from dataclasses import replace

    import app.job_service as job_service
    import app.worker as worker

    calls = []

    def create_client(url, **_kwargs):
        calls.append(url)
        return url

    monkeypatch.setattr(
        job_service,
        "settings",
        replace(job_service.settings, redis_url="rediss://fixture.invalid"),
    )
    monkeypatch.setattr(
        job_service.Redis,
        "from_url",
        staticmethod(create_client),
    )

    assert job_service.redis_connection() == "rediss://fixture.invalid"
    assert worker.rq_redis_connection() == "rediss://fixture.invalid"
    assert calls == ["rediss://fixture.invalid", "rediss://fixture.invalid"]
