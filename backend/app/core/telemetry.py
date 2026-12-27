import importlib
import time
from collections import defaultdict
from dataclasses import dataclass, field

from fastapi import FastAPI
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import __version__
from app.comms.models import CarrierCommunication
from app.core.audit import verify_audit_chain
from app.core.config import Settings
from app.core.logging import get_logger
from app.core.models import AuditLog
from app.db.session import ensure_db_initialized
from app.inventory.models import InventoryAlert
from app.memory.models import OperationalMemory
from app.routing.models import DisruptionAlert, RouteRecommendation
from app.tracking.models import Shipment, TrackingException
from app.workers.celery_app import celery_app

logger = get_logger(__name__)

PROMETHEUS_CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


def _escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _format_labels(labels: dict[str, str]) -> str:
    if not labels:
        return ""
    pairs = [f'{key}="{_escape_label(val)}"' for key, val in labels.items()]
    return "{" + ",".join(pairs) + "}"


@dataclass
class MetricsState:
    """In-process telemetry counters attached to FastAPI application state."""

    started_at: float = field(default_factory=time.monotonic)
    http_requests: dict[tuple[str, str], int] = field(default_factory=lambda: defaultdict(int))
    worker_sla_sweeps_queued: int = 0
    worker_edi214_batches_inline: int = 0
    worker_edi214_batches_queued: int = 0
    worker_edi214_items_succeeded: int = 0
    worker_edi214_items_failed: int = 0

    def record_http_request(self, method: str, status_code: int) -> None:
        self.http_requests[(method.upper(), str(status_code))] += 1

    def record_sla_sweep_queued(self) -> None:
        self.worker_sla_sweeps_queued += 1

    def record_edi214_batch(
        self,
        *,
        queued: bool,
        succeeded: int = 0,
        failed: int = 0,
    ) -> None:
        if queued:
            self.worker_edi214_batches_queued += 1
        else:
            self.worker_edi214_batches_inline += 1
            self.worker_edi214_items_succeeded += max(0, succeeded)
            self.worker_edi214_items_failed += max(0, failed)


class PrometheusMetricsMiddleware:
    """Pure ASGI middleware counting HTTP requests by method and status code."""

    def __init__(self, app: ASGIApp, metrics: MetricsState) -> None:
        self.app = app
        self.metrics = metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method") or "GET").upper()
        status_code = 500
        recorded = False

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code, recorded
            if message["type"] == "http.response.start":
                status_code = int(message.get("status", 200))
                self.metrics.record_http_request(method, status_code)
                recorded = True
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            if not recorded:
                self.metrics.record_http_request(method, status_code)


async def render_prometheus_metrics(app: FastAPI) -> str:
    """Render live Prometheus exposition metrics covering HTTP, audit chain, workers, and ops."""
    settings: Settings = app.state.settings
    metrics: MetricsState = getattr(app.state, "metrics", MetricsState())

    await ensure_db_initialized(app)
    session_factory: async_sessionmaker[AsyncSession] = app.state.session_factory

    async with session_factory() as session:
        chain_valid, chain_entries, _ = await verify_audit_chain(session)

        total_shipments = int(
            (await session.execute(select(func.count(Shipment.id)))).scalar_one() or 0
        )
        delayed_shipments = int(
            (
                await session.execute(
                    select(func.count(Shipment.id)).where(
                        Shipment.status != "DELIVERED",
                        or_(
                            Shipment.status.in_(["DELAYED", "EXCEPTION"]),
                            Shipment.delay_minutes >= 60,
                        ),
                    )
                )
            ).scalar_one()
            or 0
        )
        open_tracking_exceptions = int(
            (
                await session.execute(
                    select(func.count(TrackingException.id)).where(
                        TrackingException.status != "RESOLVED"
                    )
                )
            ).scalar_one()
            or 0
        )
        active_disruptions = int(
            (
                await session.execute(
                    select(func.count(DisruptionAlert.id)).where(DisruptionAlert.active.is_(True))
                )
            ).scalar_one()
            or 0
        )
        pending_route_recs = int(
            (
                await session.execute(
                    select(func.count(RouteRecommendation.id)).where(
                        RouteRecommendation.status == "PENDING_REVIEW"
                    )
                )
            ).scalar_one()
            or 0
        )
        pending_comm_approvals = int(
            (
                await session.execute(
                    select(func.count(CarrierCommunication.id)).where(
                        CarrierCommunication.status.in_(["DRAFT", "PENDING_APPROVAL"])
                    )
                )
            ).scalar_one()
            or 0
        )
        open_inventory_alerts = int(
            (
                await session.execute(
                    select(func.count(InventoryAlert.id)).where(
                        InventoryAlert.status != "RESOLVED"
                    )
                )
            ).scalar_one()
            or 0
        )
        operational_memories = int(
            (await session.execute(select(func.count(OperationalMemory.id)))).scalar_one() or 0
        )
        sla_sweeps_completed = int(
            (
                await session.execute(
                    select(func.count(AuditLog.id)).where(AuditLog.action == "SLA_SWEEP_COMPLETED")
                )
            ).scalar_one()
            or 0
        )

    uptime_seconds = max(0.0, time.monotonic() - metrics.started_at)
    celery_mode_enabled = 1 if settings.task_execution_mode == "celery" else 0
    beat_schedule_count = len(celery_app.conf.beat_schedule or {})

    lines: list[str] = []

    def _add_metric(
        name: str,
        metric_type: str,
        help_text: str,
        values: list[tuple[dict[str, str], int | float | str]],
    ) -> None:
        lines.append(f"# HELP {name} {help_text}")
        lines.append(f"# TYPE {name} {metric_type}")
        for labels, val in values:
            lines.append(f"{name}{_format_labels(labels)} {val}")

    _add_metric(
        "ai_logistics_app_info",
        "gauge",
        "Build and runtime configuration metadata.",
        [
            (
                {
                    "service": settings.app_slug,
                    "version": __version__,
                    "environment": settings.app_env,
                    "llm_provider": settings.llm_default_provider,
                    "task_execution_mode": settings.task_execution_mode,
                },
                1,
            )
        ],
    )
    _add_metric(
        "ai_logistics_uptime_seconds",
        "gauge",
        "Process uptime in seconds.",
        [({}, f"{uptime_seconds:.3f}")],
    )
    _add_metric(
        "ai_logistics_http_requests_total",
        "counter",
        "Total HTTP requests handled by method and status.",
        [
            ({"method": method, "status_code": status_code}, count)
            for (method, status_code), count in sorted(metrics.http_requests.items())
        ],
    )
    _add_metric(
        "ai_logistics_audit_chain_valid",
        "gauge",
        "Whether the SHA-256 audit hash chain is intact (1=valid, 0=broken).",
        [({}, 1 if chain_valid else 0)],
    )
    _add_metric(
        "ai_logistics_audit_chain_entries_total",
        "gauge",
        "Total entries verified in the audit hash chain.",
        [({}, chain_entries)],
    )
    _add_metric(
        "ai_logistics_worker_celery_mode",
        "gauge",
        "Whether Celery async broker dispatch mode is active (1=celery, 0=inline).",
        [({}, celery_mode_enabled)],
    )
    _add_metric(
        "ai_logistics_worker_beat_schedules",
        "gauge",
        "Number of configured Celery Beat periodic schedules.",
        [({}, beat_schedule_count)],
    )
    _add_metric(
        "ai_logistics_worker_sla_sweeps_completed_total",
        "counter",
        "Total completed SLA breach sweeps recorded in audit logs.",
        [({}, sla_sweeps_completed)],
    )
    _add_metric(
        "ai_logistics_worker_sla_sweeps_queued_total",
        "counter",
        "Total SLA breach sweeps dispatched to Celery.",
        [({}, metrics.worker_sla_sweeps_queued)],
    )
    _add_metric(
        "ai_logistics_worker_edi214_batches_total",
        "counter",
        "Total EDI 214 worker batches processed by execution mode.",
        [
            ({"mode": "inline"}, metrics.worker_edi214_batches_inline),
            ({"mode": "celery"}, metrics.worker_edi214_batches_queued),
        ],
    )
    _add_metric(
        "ai_logistics_worker_edi214_items_total",
        "counter",
        "Total EDI 214 messages processed inline by outcome.",
        [
            ({"outcome": "succeeded"}, metrics.worker_edi214_items_succeeded),
            ({"outcome": "failed"}, metrics.worker_edi214_items_failed),
        ],
    )
    _add_metric(
        "ai_logistics_shipments_total",
        "gauge",
        "Total tracked shipments.",
        [({}, total_shipments)],
    )
    _add_metric(
        "ai_logistics_shipments_delayed",
        "gauge",
        "Active shipments currently delayed or in exception.",
        [({}, delayed_shipments)],
    )
    _add_metric(
        "ai_logistics_tracking_exceptions_open",
        "gauge",
        "Unresolved freight tracking exceptions.",
        [({}, open_tracking_exceptions)],
    )
    _add_metric(
        "ai_logistics_active_disruptions",
        "gauge",
        "Currently active corridor disruption alerts.",
        [({}, active_disruptions)],
    )
    _add_metric(
        "ai_logistics_route_recommendations_pending",
        "gauge",
        "Route recommendations awaiting dispatcher approval.",
        [({}, pending_route_recs)],
    )
    _add_metric(
        "ai_logistics_comms_pending_approval",
        "gauge",
        "Carrier communications awaiting human-in-the-loop approval.",
        [({}, pending_comm_approvals)],
    )
    _add_metric(
        "ai_logistics_inventory_alerts_open",
        "gauge",
        "Unresolved ASN/BOL inventory discrepancy alerts.",
        [({}, open_inventory_alerts)],
    )
    _add_metric(
        "ai_logistics_operational_memories_total",
        "gauge",
        "Indexed operational memory records.",
        [({}, operational_memories)],
    )

    return "\n".join(lines) + "\n"


def configure_telemetry(app: FastAPI, settings: Settings) -> bool:
    """Enable OpenTelemetry FastAPI instrumentation when OTEL_ENABLED=true and SDK is present."""
    if not settings.otel_enabled:
        return False

    try:
        instr_mod = importlib.import_module("opentelemetry.instrumentation.fastapi")
        instrumentor = getattr(instr_mod, "FastAPIInstrumentor", None)
        if instrumentor is None:
            logger.warning("otel_instrumentor_unavailable")
            return False
        instrumentor.instrument_app(app)
        logger.info("otel_enabled", service=settings.app_slug)
        return True
    except ImportError:
        logger.warning(
            "otel_sdk_not_installed",
            detail="Install opentelemetry-instrumentation-fastapi to emit OTLP spans.",
        )
        return False
