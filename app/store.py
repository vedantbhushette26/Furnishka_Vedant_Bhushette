from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import threading
from typing import Any

from app.data_loader import load_fleet_data
from app.models import Driver, Order, Truck
from app.router import select_best_assignment


class RoutingConflictError(Exception):
    """Raised when an operation conflicts with existing assignment state."""


class AssignmentNotFoundError(Exception):
    """Raised when an assignment order_id does not exist."""


class UnroutableOrderError(Exception):
    """Raised when no valid (driver, truck) pair satisfies all hard rules."""

    def __init__(self, order_id: str, blocking_reasons: list[dict[str, object]]) -> None:
        super().__init__(f"Order {order_id} could not be routed.")
        self.order_id = order_id
        self.blocking_reasons = blocking_reasons


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class RoutingStore:
    """Thread-safe, SQLite-backed store for fleet state and order assignments."""

    def __init__(self, data_dir: Path, db_path: str | Path = "order_routing.db") -> None:
        self._lock = threading.RLock()
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self.data_warnings: list[str] = []
        self._init_schema()
        self._seed_if_empty(data_dir)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS drivers (
                    driver_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    licence_class TEXT NOT NULL,
                    hazmat_certified INTEGER NOT NULL,
                    depot TEXT NOT NULL,
                    hours_driven_today REAL NOT NULL,
                    duty_status TEXT NOT NULL,
                    rating REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS trucks (
                    truck_id TEXT PRIMARY KEY,
                    truck_type TEXT NOT NULL,
                    capacity_kg REAL NOT NULL,
                    capacity_m3 REAL NOT NULL,
                    gvw_kg REAL NOT NULL,
                    refrigerated INTEGER NOT NULL,
                    hazmat_approved INTEGER NOT NULL,
                    depot TEXT NOT NULL,
                    status TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS assignments (
                    order_id TEXT PRIMARY KEY,
                    driver_id TEXT NOT NULL,
                    truck_id TEXT NOT NULL,
                    depot TEXT NOT NULL,
                    status TEXT NOT NULL,
                    estimated_hours REAL NOT NULL,
                    depot_to_pickup_km REAL NOT NULL,
                    pickup_to_drop_km REAL NOT NULL,
                    total_distance_km REAL NOT NULL,
                    score REAL NOT NULL,
                    reason TEXT NOT NULL,
                    order_json TEXT NOT NULL,
                    order_fingerprint TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            self._conn.commit()

    def _seed_if_empty(self, data_dir: Path) -> None:
        with self._lock:
            driver_count = self._conn.execute("SELECT COUNT(*) FROM drivers").fetchone()[0]
            truck_count = self._conn.execute("SELECT COUNT(*) FROM trucks").fetchone()[0]
            load_result = load_fleet_data(data_dir)
            self.data_warnings = load_result.warnings

            if driver_count == 0:
                self._conn.executemany(
                    """
                    INSERT INTO drivers (
                        driver_id, name, licence_class, hazmat_certified,
                        depot, hours_driven_today, duty_status, rating
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            d.driver_id,
                            d.name,
                            d.licence_class,
                            int(d.hazmat_certified),
                            d.depot,
                            d.hours_driven_today,
                            d.duty_status,
                            d.rating,
                        )
                        for d in load_result.drivers
                    ],
                )
            if truck_count == 0:
                self._conn.executemany(
                    """
                    INSERT INTO trucks (
                        truck_id, truck_type, capacity_kg, capacity_m3,
                        gvw_kg, refrigerated, hazmat_approved, depot, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            t.truck_id,
                            t.truck_type,
                            t.capacity_kg,
                            t.capacity_m3,
                            t.gvw_kg,
                            int(t.refrigerated),
                            int(t.hazmat_approved),
                            t.depot,
                            t.status,
                        )
                        for t in load_result.trucks
                    ],
                )
            self._conn.commit()

    def _load_drivers(self) -> list[Driver]:
        rows = self._conn.execute("SELECT * FROM drivers ORDER BY driver_id").fetchall()
        return [
            Driver(
                driver_id=r["driver_id"],
                name=r["name"],
                licence_class=r["licence_class"],
                hazmat_certified=bool(r["hazmat_certified"]),
                depot=r["depot"],
                hours_driven_today=float(r["hours_driven_today"]),
                duty_status=r["duty_status"],
                rating=float(r["rating"]),
            )
            for r in rows
        ]

    def _load_trucks(self) -> list[Truck]:
        rows = self._conn.execute("SELECT * FROM trucks ORDER BY truck_id").fetchall()
        return [
            Truck(
                truck_id=r["truck_id"],
                truck_type=r["truck_type"],
                capacity_kg=float(r["capacity_kg"]),
                capacity_m3=float(r["capacity_m3"]),
                gvw_kg=float(r["gvw_kg"]),
                refrigerated=bool(r["refrigerated"]),
                hazmat_approved=bool(r["hazmat_approved"]),
                depot=r["depot"],
                status=r["status"],
            )
            for r in rows
        ]

    def _open_assignments_maps(self) -> tuple[dict[str, str], dict[str, str]]:
        rows = self._conn.execute(
            "SELECT order_id, driver_id, truck_id FROM assignments WHERE status = 'open'"
        ).fetchall()
        driver_to_order = {r["driver_id"]: r["order_id"] for r in rows}
        truck_to_order = {r["truck_id"]: r["order_id"] for r in rows}
        return driver_to_order, truck_to_order

    def _format_assignment_row(self, row: sqlite3.Row) -> dict[str, Any]:
        driver_row = self._conn.execute(
            "SELECT * FROM drivers WHERE driver_id = ?", (row["driver_id"],)
        ).fetchone()
        truck_row = self._conn.execute(
            "SELECT * FROM trucks WHERE truck_id = ?", (row["truck_id"],)
        ).fetchone()
        return {
            "order_id": row["order_id"],
            "status": row["status"],
            "depot": row["depot"],
            "driver": {
                "driver_id": driver_row["driver_id"],
                "name": driver_row["name"],
                "licence_class": driver_row["licence_class"],
                "hazmat_certified": bool(driver_row["hazmat_certified"]),
                "depot": driver_row["depot"],
                "hours_driven_today": float(driver_row["hours_driven_today"]),
                "rating": float(driver_row["rating"]),
            },
            "truck": {
                "truck_id": truck_row["truck_id"],
                "truck_type": truck_row["truck_type"],
                "capacity_kg": float(truck_row["capacity_kg"]),
                "capacity_m3": float(truck_row["capacity_m3"]),
                "gvw_kg": float(truck_row["gvw_kg"]),
                "refrigerated": bool(truck_row["refrigerated"]),
                "hazmat_approved": bool(truck_row["hazmat_approved"]),
                "depot": truck_row["depot"],
            },
            "estimated_hours": float(row["estimated_hours"]),
            "distance": {
                "depot_to_pickup_km": float(row["depot_to_pickup_km"]),
                "pickup_to_drop_km": float(row["pickup_to_drop_km"]),
                "total_km": float(row["total_distance_km"]),
            },
            "score": float(row["score"]),
            "reason": row["reason"],
            "order": json.loads(row["order_json"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def get_health_stats(self) -> dict[str, Any]:
        with self._lock:
            drivers_total = self._conn.execute("SELECT COUNT(*) FROM drivers").fetchone()[0]
            trucks_total = self._conn.execute("SELECT COUNT(*) FROM trucks").fetchone()[0]
            open_assignments = self._conn.execute(
                "SELECT COUNT(*) FROM assignments WHERE status = 'open'"
            ).fetchone()[0]
            return {
                "status": "ok",
                "drivers_loaded": drivers_total,
                "trucks_loaded": trucks_total,
                "open_assignments": open_assignments,
                "data_warnings_count": len(self.data_warnings),
            }

    def list_drivers(self, available_only: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            driver_to_order, _ = self._open_assignments_maps()
            items = [
                d.to_dict(assigned_order_id=driver_to_order.get(d.driver_id))
                for d in self._load_drivers()
            ]
            if available_only:
                return [item for item in items if item["is_available"]]
            return items

    def list_trucks(self, available_only: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            _, truck_to_order = self._open_assignments_maps()
            items = [
                t.to_dict(assigned_order_id=truck_to_order.get(t.truck_id))
                for t in self._load_trucks()
            ]
            if available_only:
                return [item for item in items if item["is_available"]]
            return items

    def route_order(self, order: Order) -> tuple[dict[str, Any], bool]:
        """Route an order atomically. Returns (assignment_dict, is_idempotent_replay)."""
        with self._lock:
            existing = self._conn.execute(
                "SELECT * FROM assignments WHERE order_id = ?", (order.order_id,)
            ).fetchone()
            if existing is not None:
                if existing["order_fingerprint"] != order.fingerprint():
                    raise RoutingConflictError(
                        f"Order '{order.order_id}' already exists with different payload."
                    )
                if existing["status"] == "cancelled":
                    raise RoutingConflictError(
                        f"Order '{order.order_id}' was previously cancelled and cannot be replayed."
                    )
                return self._format_assignment_row(existing), True

            drivers = self._load_drivers()
            trucks = self._load_trucks()
            driver_to_order, truck_to_order = self._open_assignments_maps()

            outcome = select_best_assignment(
                order=order,
                drivers=drivers,
                trucks=trucks,
                busy_driver_ids=set(driver_to_order.keys()),
                busy_truck_ids=set(truck_to_order.keys()),
            )
            if outcome.matched is None:
                raise UnroutableOrderError(order.order_id, outcome.blocking_reasons)

            match = outcome.matched
            now = _utc_now_iso()
            self._conn.execute(
                """
                INSERT INTO assignments (
                    order_id, driver_id, truck_id, depot, status,
                    estimated_hours, depot_to_pickup_km, pickup_to_drop_km,
                    total_distance_km, score, reason, order_json,
                    order_fingerprint, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'open', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    order.order_id,
                    match.driver.driver_id,
                    match.truck.truck_id,
                    match.driver.depot,
                    match.estimated_hours,
                    match.depot_to_pickup_km,
                    match.pickup_to_drop_km,
                    match.total_distance_km,
                    match.score,
                    match.reason,
                    json.dumps(order.to_dict()),
                    order.fingerprint(),
                    now,
                    now,
                ),
            )
            self._conn.commit()
            created = self._conn.execute(
                "SELECT * FROM assignments WHERE order_id = ?", (order.order_id,)
            ).fetchone()
            return self._format_assignment_row(created), False

    def list_assignments(self, status_filter: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if status_filter:
                rows = self._conn.execute(
                    "SELECT * FROM assignments WHERE status = ? ORDER BY created_at DESC",
                    (status_filter,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM assignments ORDER BY created_at DESC"
                ).fetchall()
            return [self._format_assignment_row(r) for r in rows]

    def get_assignment(self, order_id: str) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM assignments WHERE order_id = ?", (order_id,)
            ).fetchone()
            if row is None:
                raise AssignmentNotFoundError(f"Assignment '{order_id}' not found.")
            return self._format_assignment_row(row)

    def cancel_assignment(self, order_id: str) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM assignments WHERE order_id = ?", (order_id,)
            ).fetchone()
            if row is None:
                raise AssignmentNotFoundError(f"Assignment '{order_id}' not found.")
            if row["status"] != "open":
                raise RoutingConflictError(
                    f"Assignment '{order_id}' is '{row['status']}' and cannot be cancelled."
                )
            now = _utc_now_iso()
            self._conn.execute(
                "UPDATE assignments SET status = 'cancelled', updated_at = ? WHERE order_id = ?",
                (now, order_id),
            )
            self._conn.commit()
            updated = self._conn.execute(
                "SELECT * FROM assignments WHERE order_id = ?", (order_id,)
            ).fetchone()
            return self._format_assignment_row(updated)

    def complete_assignment(self, order_id: str) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM assignments WHERE order_id = ?", (order_id,)
            ).fetchone()
            if row is None:
                raise AssignmentNotFoundError(f"Assignment '{order_id}' not found.")
            if row["status"] != "open":
                raise RoutingConflictError(
                    f"Assignment '{order_id}' is '{row['status']}' and cannot be completed."
                )
            now = _utc_now_iso()
            self._conn.execute(
                """
                UPDATE drivers
                SET hours_driven_today = ROUND(hours_driven_today + ?, 4)
                WHERE driver_id = ?
                """,
                (float(row["estimated_hours"]), row["driver_id"]),
            )
            self._conn.execute(
                "UPDATE assignments SET status = 'completed', updated_at = ? WHERE order_id = ?",
                (now, order_id),
            )
            self._conn.commit()
            updated = self._conn.execute(
                "SELECT * FROM assignments WHERE order_id = ?", (order_id,)
            ).fetchone()
            return self._format_assignment_row(updated)
