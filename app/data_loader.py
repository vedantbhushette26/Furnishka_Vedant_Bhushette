from __future__ import annotations

import csv
from dataclasses import dataclass
import logging
from pathlib import Path

from app.models import (
    DEPOTS,
    Driver,
    MAX_DRIVER_HOURS_PER_DAY,
    Truck,
    VALID_DUTY_STATUSES,
    VALID_LICENCE_CLASSES,
    VALID_TRUCK_STATUSES,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DataLoadResult:
    drivers: list[Driver]
    trucks: list[Truck]
    warnings: list[str]


def _parse_bool(raw: str | None) -> bool | None:
    if raw is None:
        return None
    normalized = raw.strip().lower()
    if normalized in ("true", "1", "yes"):
        return True
    if normalized in ("false", "0", "no"):
        return False
    return None


def _parse_float(raw: str | None) -> float | None:
    if raw is None or not raw.strip():
        return None
    try:
        return float(raw.strip())
    except ValueError:
        return None


def load_drivers_csv(path: Path) -> tuple[list[Driver], list[str]]:
    """Load drivers from CSV, skipping malformed or untrusted rows with warnings."""
    drivers: list[Driver] = []
    warnings: list[str] = []
    seen_ids: set[str] = set()

    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for line_no, row in enumerate(reader, start=2):
            driver_id = (row.get("driver_id") or "").strip()
            name = (row.get("name") or "").strip()
            licence_class = (row.get("licence_class") or "").strip().upper()
            hazmat_certified = _parse_bool(row.get("hazmat_certified"))
            depot = (row.get("depot") or "").strip()
            hours_driven = _parse_float(row.get("hours_driven_today"))
            duty_status = (row.get("duty_status") or "").strip().lower()
            rating = _parse_float(row.get("rating"))

            if not driver_id or not name:
                warnings.append(f"drivers.csv line {line_no}: missing driver_id or name; skipped.")
                continue
            if driver_id in seen_ids:
                warnings.append(f"drivers.csv line {line_no}: duplicate driver_id '{driver_id}'; skipped.")
                continue
            if depot not in DEPOTS:
                warnings.append(f"drivers.csv line {line_no} ({driver_id}): unknown depot '{depot}'; skipped.")
                continue
            if licence_class not in VALID_LICENCE_CLASSES:
                warnings.append(f"drivers.csv line {line_no} ({driver_id}): invalid licence_class '{licence_class}'; skipped.")
                continue
            if hazmat_certified is None:
                warnings.append(f"drivers.csv line {line_no} ({driver_id}): invalid hazmat_certified; skipped.")
                continue
            if hours_driven is None or not (0.0 <= hours_driven <= MAX_DRIVER_HOURS_PER_DAY):
                warnings.append(
                    f"drivers.csv line {line_no} ({driver_id}): hours_driven_today '{row.get('hours_driven_today')}' out of [0, {MAX_DRIVER_HOURS_PER_DAY}]; skipped."
                )
                continue
            if duty_status not in VALID_DUTY_STATUSES:
                warnings.append(f"drivers.csv line {line_no} ({driver_id}): invalid duty_status '{duty_status}'; skipped.")
                continue
            if rating is None or not (1.0 <= rating <= 5.0):
                warnings.append(f"drivers.csv line {line_no} ({driver_id}): rating '{row.get('rating')}' out of [1, 5]; skipped.")
                continue

            seen_ids.add(driver_id)
            drivers.append(
                Driver(
                    driver_id=driver_id,
                    name=name,
                    licence_class=licence_class,
                    hazmat_certified=hazmat_certified,
                    depot=depot,
                    hours_driven_today=hours_driven,
                    duty_status=duty_status,
                    rating=rating,
                )
            )

    for w in warnings:
        logger.warning(w)
    return drivers, warnings


def load_trucks_csv(path: Path) -> tuple[list[Truck], list[str]]:
    """Load trucks from CSV, skipping malformed or untrusted rows with warnings."""
    trucks: list[Truck] = []
    warnings: list[str] = []
    seen_ids: set[str] = set()

    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for line_no, row in enumerate(reader, start=2):
            truck_id = (row.get("truck_id") or "").strip()
            truck_type = (row.get("truck_type") or "").strip()
            capacity_kg = _parse_float(row.get("capacity_kg"))
            capacity_m3 = _parse_float(row.get("capacity_m3"))
            gvw_kg = _parse_float(row.get("gvw_kg"))
            refrigerated = _parse_bool(row.get("refrigerated"))
            hazmat_approved = _parse_bool(row.get("hazmat_approved"))
            depot = (row.get("depot") or "").strip()
            status = (row.get("status") or "").strip().lower()

            if not truck_id or not truck_type:
                warnings.append(f"trucks.csv line {line_no}: missing truck_id or truck_type; skipped.")
                continue
            if truck_id in seen_ids:
                warnings.append(f"trucks.csv line {line_no}: duplicate truck_id '{truck_id}'; skipped.")
                continue
            if depot not in DEPOTS:
                warnings.append(f"trucks.csv line {line_no} ({truck_id}): unknown depot '{depot}'; skipped.")
                continue
            if capacity_kg is None or capacity_kg <= 0:
                warnings.append(f"trucks.csv line {line_no} ({truck_id}): invalid capacity_kg '{row.get('capacity_kg')}'; skipped.")
                continue
            if capacity_m3 is None or capacity_m3 <= 0:
                warnings.append(f"trucks.csv line {line_no} ({truck_id}): invalid capacity_m3 '{row.get('capacity_m3')}'; skipped.")
                continue
            if gvw_kg is None or gvw_kg <= 0:
                warnings.append(f"trucks.csv line {line_no} ({truck_id}): invalid gvw_kg '{row.get('gvw_kg')}'; skipped.")
                continue
            if refrigerated is None or hazmat_approved is None:
                warnings.append(f"trucks.csv line {line_no} ({truck_id}): invalid boolean flag; skipped.")
                continue
            if status not in VALID_TRUCK_STATUSES:
                warnings.append(f"trucks.csv line {line_no} ({truck_id}): invalid status '{status}'; skipped.")
                continue

            seen_ids.add(truck_id)
            trucks.append(
                Truck(
                    truck_id=truck_id,
                    truck_type=truck_type,
                    capacity_kg=capacity_kg,
                    capacity_m3=capacity_m3,
                    gvw_kg=gvw_kg,
                    refrigerated=refrigerated,
                    hazmat_approved=hazmat_approved,
                    depot=depot,
                    status=status,
                )
            )

    for w in warnings:
        logger.warning(w)
    return trucks, warnings


def load_fleet_data(data_dir: Path) -> DataLoadResult:
    """Load both drivers and trucks from data_dir."""
    drivers, driver_warnings = load_drivers_csv(data_dir / "drivers.csv")
    trucks, truck_warnings = load_trucks_csv(data_dir / "trucks.csv")
    return DataLoadResult(
        drivers=drivers,
        trucks=trucks,
        warnings=driver_warnings + truck_warnings,
    )
