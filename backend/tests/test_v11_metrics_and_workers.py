import re
import types
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from app.core.config import Settings
from app.core.telemetry import PROMETHEUS_CONTENT_TYPE, configure_telemetry
from app.main import create_app

_METRIC_LINE_RE = re.compile(
    r"^[a-zA-Z_:][a-zA-Z0-9_:]*(\{[a-zA-Z_][a-zA-Z0-9_]*=\"(?:\\.|[^\"\\])*\""
    r"(,[a-zA-Z_][a-zA-Z0-9_]*=\"(?:\\.|[^\"\\])*\")*\})?\s+-?\d+(?:\.\d+)?$"
)


def _assert_valid_prometheus_exposition(body: str) -> dict[str, str]:
    """Validate Prometheus text exposition format 0.0.4 and return sample map."""
    assert body.endswith("\n")
    samples: dict[str, str] = {}
    seen_help: set[str] = set()
    seen_type: set[str] = set()

    for raw_line in body.splitlines():
        line = raw_line.strip()
        assert line, "Prometheus exposition should not contain empty lines"
        if line.startswith("# HELP "):
            parts = line.split(" ", 3)
            assert len(parts) == 4
            assert parts[2] not in seen_help
            seen_help.add(parts[2])
        elif line.startswith("# TYPE "):
            parts = line.split(" ", 3)
            assert len(parts) == 4
            assert parts[3] in {"counter", "gauge", "histogram", "summary", "untyped"}
            assert parts[2] not in seen_type
            seen_type.add(parts[2])
        else:
            assert _METRIC_LINE_RE.match(line), f"Invalid Prometheus metric line: {line}"
            metric_key, value = line.rsplit(" ", 1)
            samples[metric_key] = value

    assert seen_help == seen_type
    return samples


@pytest.mark.asyncio
async def test_root_metrics_exposition_format_and_domain_gauges(tmp_path: Path) -> None:
    app = create_app(
        Settings(
            app_env="test",
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'metrics.db').as_posix()}",
            auth_enabled=False,
            rate_limit_enabled=False,
        )
    )
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            seed_res = await ac.post("/api/v1/demo/seed")
            assert seed_res.status_code == 200

            metrics_res = await ac.get("/metrics")
            assert metrics_res.status_code == 200
            assert metrics_res.headers["content-type"].startswith(PROMETHEUS_CONTENT_TYPE)

            samples = _assert_valid_prometheus_exposition(metrics_res.text)
            assert (
                'ai_logistics_app_info{service="ai-logistics-coordinator",'
                'version="1.1.0",environment="test",llm_provider="mock",'
                'task_execution_mode="inline"}'
            ) in samples
            assert samples["ai_logistics_audit_chain_valid"] == "1"
            assert int(samples["ai_logistics_audit_chain_entries_total"]) >= 1
            assert samples["ai_logistics_worker_celery_mode"] == "0"
            assert int(samples["ai_logistics_worker_beat_schedules"]) >= 1
            assert int(samples["ai_logistics_shipments_total"]) >= 5
            assert int(samples["ai_logistics_tracking_exceptions_open"]) >= 1
            assert int(samples["ai_logistics_comms_pending_approval"]) >= 1
            post_200 = 'ai_logistics_http_requests_total{method="POST",status_code="200"}'
            assert int(samples[post_200]) >= 1
    finally:
        await app.state.engine.dispose()


@pytest.mark.asyncio
async def test_metrics_exempt_from_rate_limit_and_open_when_auth_enabled(tmp_path: Path) -> None:
    app = create_app(
        Settings(
            app_env="test",
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'metrics_rl.db').as_posix()}",
            auth_enabled=True,
            rate_limit_enabled=True,
            rate_limit_requests_per_minute=2,
            auth_secret_key="test-secret-key-at-least-thirty-two-bytes-long",
        )
    )
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            # Exhaust per-IP rate limit on protected API route (401 responses still count)
            assert (await ac.get("/api/v1/tracking/shipments")).status_code == 401
            assert (await ac.get("/api/v1/tracking/shipments")).status_code == 401
            assert (await ac.get("/api/v1/tracking/shipments")).status_code == 429

            # /metrics stays exempt from rate limiting and does not require auth
            for _ in range(3):
                res = await ac.get("/metrics")
                assert res.status_code == 200
                assert "ai_logistics_audit_chain_valid 1" in res.text
                assert "x-ratelimit-limit" not in res.headers
    finally:
        await app.state.engine.dispose()


@pytest.mark.asyncio
async def test_metrics_audit_chain_gauge_detects_tampering(tmp_path: Path) -> None:
    app = create_app(
        Settings(
            app_env="test",
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'metrics_tamper.db').as_posix()}",
            auth_enabled=False,
            rate_limit_enabled=False,
        )
    )
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
            await ac.post("/api/v1/demo/seed")
            ok_samples = _assert_valid_prometheus_exposition((await ac.get("/metrics")).text)
            assert ok_samples["ai_logistics_audit_chain_valid"] == "1"

            # Directly tamper with an immutable audit entry in SQLite
            async with app.state.session_factory() as session:
                await session.execute(
                    text("UPDATE audit_logs SET actor = 'tampered-actor' WHERE sequence_number = 1")
                )
                await session.commit()

            broken_samples = _assert_valid_prometheus_exposition((await ac.get("/metrics")).text)
            assert broken_samples["ai_logistics_audit_chain_valid"] == "0"
    finally:
        await app.state.engine.dispose()


@pytest.mark.asyncio
async def test_worker_metrics_track_inline_and_celery_dispatches(tmp_path: Path) -> None:
    inline_app = create_app(
        Settings(
            app_env="test",
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'worker_inline.db').as_posix()}",
            auth_enabled=False,
            rate_limit_enabled=False,
            task_execution_mode="inline",
        )
    )
    try:
        async with AsyncClient(
            transport=ASGITransport(app=inline_app), base_url="http://test"
        ) as ac:
            past_eta = (datetime.now(UTC) - timedelta(hours=4)).isoformat()
            ship_res = await ac.post(
                "/api/v1/tracking/shipments",
                json={
                    "reference_number": "SHP-MWRK-1",
                    "bol_number": "BOL-MWRK-1",
                    "pro_number": "PRO-MWRK-1",
                    "carrier_scac": "SEFL",
                    "carrier_name": "Southeastern Freight",
                    "origin": "Savannah, GA",
                    "destination": "Atlanta, GA",
                    "sla_eta": past_eta,
                    "current_eta": past_eta,
                },
            )
            assert ship_res.status_code == 201

            sweep_res = await ac.post("/api/v1/workers/sla-sweep")
            assert sweep_res.status_code == 200
            assert sweep_res.json()["execution_mode"] == "inline"

            batch_res = await ac.post(
                "/api/v1/workers/edi214-batch",
                json={
                    "payloads": [
                        "B10*PRO-MWRK-1*BOL-MWRK-1*SEFL~AT7*AF*NS***20261227*1000~MS1*MACON*GA*US~",
                        "MALFORMED*PAYLOAD",
                    ]
                },
            )
            assert batch_res.status_code == 200

            samples = _assert_valid_prometheus_exposition((await ac.get("/metrics")).text)
            assert samples["ai_logistics_worker_celery_mode"] == "0"
            assert int(samples["ai_logistics_worker_sla_sweeps_completed_total"]) == 1
            assert samples['ai_logistics_worker_edi214_batches_total{mode="inline"}'] == "1"
            assert samples['ai_logistics_worker_edi214_items_total{outcome="succeeded"}'] == "1"
            assert samples['ai_logistics_worker_edi214_items_total{outcome="failed"}'] == "1"
    finally:
        await inline_app.state.engine.dispose()

    celery_app_inst = create_app(
        Settings(
            app_env="test",
            database_url=f"sqlite+aiosqlite:///{(tmp_path / 'worker_celery.db').as_posix()}",
            auth_enabled=False,
            rate_limit_enabled=False,
            task_execution_mode="celery",
        )
    )
    try:
        async with AsyncClient(
            transport=ASGITransport(app=celery_app_inst), base_url="http://test"
        ) as ac:
            fake_sla_result = MagicMock(id="celery-sla-job-1")
            fake_edi_result = MagicMock(id="celery-edi-job-2")
            with (
                patch(
                    "app.api.v1.workers.sweep_sla_breaches_task.delay",
                    return_value=fake_sla_result,
                ),
                patch(
                    "app.api.v1.workers.ingest_edi214_batch_task.delay",
                    return_value=fake_edi_result,
                ),
            ):
                sla_res = await ac.post("/api/v1/workers/sla-sweep")
                assert sla_res.status_code == 200
                assert sla_res.json()["queued"] is True
                assert sla_res.json()["task_id"] == "celery-sla-job-1"

                edi_res = await ac.post(
                    "/api/v1/workers/edi214-batch",
                    json={"payloads": ["B10*PRO-1*BOL-1*CRST~AT7*AF*NS***20261227*1000~"]},
                )
                assert edi_res.status_code == 200
                assert edi_res.json()["queued"] is True
                assert edi_res.json()["task_id"] == "celery-edi-job-2"

            samples = _assert_valid_prometheus_exposition((await ac.get("/metrics")).text)
            assert samples["ai_logistics_worker_celery_mode"] == "1"
            assert samples["ai_logistics_worker_sla_sweeps_queued_total"] == "1"
            assert samples['ai_logistics_worker_edi214_batches_total{mode="celery"}'] == "1"
    finally:
        await celery_app_inst.state.engine.dispose()


def test_configure_telemetry_handles_disabled_missing_and_present_otel_sdk() -> None:
    dummy_app = MagicMock()
    assert configure_telemetry(dummy_app, Settings(otel_enabled=False)) is False

    with patch("app.core.telemetry.importlib.import_module", side_effect=ImportError("no otel")):
        assert configure_telemetry(dummy_app, Settings(otel_enabled=True)) is False

    fake_instrumentor = MagicMock()
    fake_mod = types.SimpleNamespace(FastAPIInstrumentor=fake_instrumentor)
    with patch("app.core.telemetry.importlib.import_module", return_value=fake_mod):
        assert configure_telemetry(dummy_app, Settings(otel_enabled=True)) is True
        fake_instrumentor.instrument_app.assert_called_once_with(dummy_app)
