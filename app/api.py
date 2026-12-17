from __future__ import annotations

from pathlib import Path
from typing import Any

from flask import Flask, jsonify, request
from werkzeug.exceptions import BadRequest

from app.models import Order, validate_order_payload
from app.router import sort_batch_orders
from app.store import (
    AssignmentNotFoundError,
    RoutingConflictError,
    RoutingStore,
    UnroutableOrderError,
)


def _parse_bool_query(value: str | None) -> bool:
    if value is None:
        return False
    return value.strip().lower() in ("true", "1", "yes")


def create_app(
    data_dir: str | Path | None = None,
    db_path: str | Path = "order_routing.db",
) -> Flask:
    """Create and configure the Flask Order Routing API application."""
    base_dir = Path(__file__).resolve().parent.parent
    resolved_data_dir = Path(data_dir) if data_dir is not None else base_dir / "data"

    app = Flask(__name__)
    store = RoutingStore(data_dir=resolved_data_dir, db_path=db_path)
    app.extensions["routing_store"] = store

    @app.errorhandler(BadRequest)
    def handle_bad_request(exc: BadRequest) -> tuple[Any, int]:
        return (
            jsonify(
                {
                    "error": "invalid_json",
                    "message": "Request body must be valid JSON.",
                    "detail": str(exc.description),
                }
            ),
            400,
        )

    @app.get("/health")
    def health() -> tuple[Any, int]:
        return jsonify(store.get_health_stats()), 200

    @app.get("/drivers")
    def get_drivers() -> tuple[Any, int]:
        available_only = _parse_bool_query(
            request.args.get("available") or request.args.get("available_only")
        )
        drivers = store.list_drivers(available_only=available_only)
        return jsonify({"count": len(drivers), "drivers": drivers}), 200

    @app.get("/trucks")
    def get_trucks() -> tuple[Any, int]:
        available_only = _parse_bool_query(
            request.args.get("available") or request.args.get("available_only")
        )
        trucks = store.list_trucks(available_only=available_only)
        return jsonify({"count": len(trucks), "trucks": trucks}), 200

    @app.post("/orders/route")
    def route_single_order() -> tuple[Any, int]:
        payload = request.get_json(silent=False)
        order, errors = validate_order_payload(payload)
        if errors or order is None:
            return (
                jsonify(
                    {
                        "error": "validation_error",
                        "message": "Order input failed validation.",
                        "fields": errors,
                    }
                ),
                400,
            )

        try:
            assignment, is_replay = store.route_order(order)
        except RoutingConflictError as exc:
            return (
                jsonify({"error": "conflict", "message": str(exc)}),
                409,
            )
        except UnroutableOrderError as exc:
            return (
                jsonify(
                    {
                        "error": "unroutable_order",
                        "order_id": exc.order_id,
                        "message": str(exc),
                        "blocking_reasons": exc.blocking_reasons,
                    }
                ),
                422,
            )

        response_body = dict(assignment)
        response_body["idempotent_replay"] = is_replay
        return jsonify(response_body), (200 if is_replay else 201)

    @app.post("/orders/route-batch")
    def route_batch_orders() -> tuple[Any, int]:
        payload = request.get_json(silent=False)
        if isinstance(payload, dict) and "orders" in payload:
            raw_orders = payload["orders"]
        else:
            raw_orders = payload

        if not isinstance(raw_orders, list) or not raw_orders:
            return (
                jsonify(
                    {
                        "error": "validation_error",
                        "message": "Request body must be a non-empty JSON array of orders or {'orders': [...]}.",
                    }
                ),
                400,
            )

        valid_orders: list[Order] = []
        invalid_results: list[dict[str, Any]] = []
        for idx, item in enumerate(raw_orders):
            order, errors = validate_order_payload(item)
            if errors or order is None:
                invalid_results.append(
                    {
                        "index": idx,
                        "order_id": item.get("order_id") if isinstance(item, dict) else None,
                        "status": "invalid",
                        "fields": errors,
                    }
                )
            else:
                valid_orders.append(order)

        ordered_batch = sort_batch_orders(valid_orders)
        results: list[dict[str, Any]] = []
        routed_count = 0
        unroutable_count = 0
        conflict_count = 0

        for order in ordered_batch:
            try:
                assignment, is_replay = store.route_order(order)
                routed_count += 1
                results.append(
                    {
                        "order_id": order.order_id,
                        "status": "routed",
                        "idempotent_replay": is_replay,
                        "assignment": assignment,
                    }
                )
            except RoutingConflictError as exc:
                conflict_count += 1
                results.append(
                    {
                        "order_id": order.order_id,
                        "status": "conflict",
                        "message": str(exc),
                    }
                )
            except UnroutableOrderError as exc:
                unroutable_count += 1
                results.append(
                    {
                        "order_id": order.order_id,
                        "status": "unroutable",
                        "blocking_reasons": exc.blocking_reasons,
                    }
                )

        return (
            jsonify(
                {
                    "summary": {
                        "total": len(raw_orders),
                        "routed": routed_count,
                        "unroutable": unroutable_count,
                        "conflicts": conflict_count,
                        "invalid": len(invalid_results),
                    },
                    "processing_order": [o.order_id for o in ordered_batch],
                    "results": results + invalid_results,
                }
            ),
            200,
        )

    @app.get("/assignments")
    def get_assignments() -> tuple[Any, int]:
        status_filter = request.args.get("status")
        if status_filter is not None and status_filter not in ("open", "completed", "cancelled"):
            return (
                jsonify(
                    {
                        "error": "validation_error",
                        "message": "status filter must be one of: open, completed, cancelled.",
                    }
                ),
                400,
            )
        items = store.list_assignments(status_filter=status_filter)
        return jsonify({"count": len(items), "assignments": items}), 200

    @app.get("/assignments/<order_id>")
    def get_assignment(order_id: str) -> tuple[Any, int]:
        try:
            assignment = store.get_assignment(order_id)
            return jsonify(assignment), 200
        except AssignmentNotFoundError as exc:
            return jsonify({"error": "not_found", "message": str(exc)}), 404

    @app.delete("/assignments/<order_id>")
    def delete_assignment(order_id: str) -> tuple[Any, int]:
        try:
            assignment = store.cancel_assignment(order_id)
            return jsonify(assignment), 200
        except AssignmentNotFoundError as exc:
            return jsonify({"error": "not_found", "message": str(exc)}), 404
        except RoutingConflictError as exc:
            return jsonify({"error": "conflict", "message": str(exc)}), 409

    @app.post("/assignments/<order_id>/complete")
    def complete_assignment(order_id: str) -> tuple[Any, int]:
        try:
            assignment = store.complete_assignment(order_id)
            return jsonify(assignment), 200
        except AssignmentNotFoundError as exc:
            return jsonify({"error": "not_found", "message": str(exc)}), 404
        except RoutingConflictError as exc:
            return jsonify({"error": "conflict", "message": str(exc)}), 409

    return app
