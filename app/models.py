from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math
from typing import Any

DEPOTS: dict[str, tuple[float, float]] = {
    "Delhi": (28.6139, 77.2090),
    "Mumbai": (19.0760, 72.8777),
    "Bengaluru": (12.9716, 77.5946),
    "Hyderabad": (17.3850, 78.4867),
}

VALID_PRIORITIES: tuple[str, ...] = ("express", "standard", "economy")
VALID_LICENCE_CLASSES: tuple[str, ...] = ("LMV", "HMV")
VALID_DUTY_STATUSES: tuple[str, ...] = ("on_duty", "off_duty")
VALID_TRUCK_STATUSES: tuple[str, ...] = ("available", "maintenance")

MAX_DRIVER_HOURS_PER_DAY = 9.0
MAX_DEPOT_TO_PICKUP_KM = 100.0
AVERAGE_SPEED_KMH = 40.0
HANDLING_HOURS = 0.5
HMV_GVW_THRESHOLD_KG = 7500.0


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Return great-circle distance in kilometers between two WGS84 points."""
    earth_radius_km = 6371.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)

    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return earth_radius_km * c


@dataclass
class Driver:
    driver_id: str
    name: str
    licence_class: str
    hazmat_certified: bool
    depot: str
    hours_driven_today: float
    duty_status: str
    rating: float

    def to_dict(self, assigned_order_id: str | None = None) -> dict[str, Any]:
        data = asdict(self)
        data["assigned_order_id"] = assigned_order_id
        data["is_available"] = (
            self.duty_status == "on_duty"
            and assigned_order_id is None
            and self.hours_driven_today < MAX_DRIVER_HOURS_PER_DAY
        )
        return data


@dataclass
class Truck:
    truck_id: str
    truck_type: str
    capacity_kg: float
    capacity_m3: float
    gvw_kg: float
    refrigerated: bool
    hazmat_approved: bool
    depot: str
    status: str

    def to_dict(self, assigned_order_id: str | None = None) -> dict[str, Any]:
        data = asdict(self)
        data["assigned_order_id"] = assigned_order_id
        data["is_available"] = self.status == "available" and assigned_order_id is None
        return data


@dataclass(frozen=True)
class Order:
    order_id: str
    pickup_lat: float
    pickup_lon: float
    drop_lat: float
    drop_lon: float
    weight_kg: float
    volume_m3: float
    temp_controlled: bool
    hazmat: bool
    priority: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def fingerprint(self) -> str:
        """Stable hash of order attributes for idempotency conflict detection."""
        canonical = json.dumps(self.to_dict(), sort_keys=True)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _parse_strict_float(value: Any, field: str, errors: dict[str, str]) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        errors[field] = "Must be a finite number."
        return None
    num = float(value)
    if not math.isfinite(num):
        errors[field] = "Must be a finite number."
        return None
    return num


def _parse_strict_bool(value: Any, field: str, errors: dict[str, str]) -> bool | None:
    if not isinstance(value, bool):
        errors[field] = "Must be a boolean (true or false)."
        return None
    return value


def validate_order_payload(payload: Any) -> tuple[Order | None, dict[str, str]]:
    """Validate an incoming order JSON object and return (Order, errors)."""
    if not isinstance(payload, dict):
        return None, {"body": "Request body must be a JSON object."}

    required_fields = (
        "order_id",
        "pickup_lat",
        "pickup_lon",
        "drop_lat",
        "drop_lon",
        "weight_kg",
        "volume_m3",
        "temp_controlled",
        "hazmat",
        "priority",
    )
    errors: dict[str, str] = {}
    for field in required_fields:
        if field not in payload or payload[field] is None:
            errors[field] = "Field is required."

    order_id = payload.get("order_id")
    if "order_id" not in errors:
        if not isinstance(order_id, str) or not order_id.strip():
            errors["order_id"] = "Must be a non-empty string."
        else:
            order_id = order_id.strip()

    pickup_lat = _parse_strict_float(payload.get("pickup_lat"), "pickup_lat", errors) if "pickup_lat" not in errors else None
    pickup_lon = _parse_strict_float(payload.get("pickup_lon"), "pickup_lon", errors) if "pickup_lon" not in errors else None
    drop_lat = _parse_strict_float(payload.get("drop_lat"), "drop_lat", errors) if "drop_lat" not in errors else None
    drop_lon = _parse_strict_float(payload.get("drop_lon"), "drop_lon", errors) if "drop_lon" not in errors else None

    if pickup_lat is not None and not (-90.0 <= pickup_lat <= 90.0):
        errors["pickup_lat"] = "Latitude must be between -90 and 90."
    if drop_lat is not None and not (-90.0 <= drop_lat <= 90.0):
        errors["drop_lat"] = "Latitude must be between -90 and 90."
    if pickup_lon is not None and not (-180.0 <= pickup_lon <= 180.0):
        errors["pickup_lon"] = "Longitude must be between -180 and 180."
    if drop_lon is not None and not (-180.0 <= drop_lon <= 180.0):
        errors["drop_lon"] = "Longitude must be between -180 and 180."

    weight_kg = _parse_strict_float(payload.get("weight_kg"), "weight_kg", errors) if "weight_kg" not in errors else None
    if weight_kg is not None and weight_kg <= 0.0:
        errors["weight_kg"] = "Weight must be greater than 0."

    volume_m3 = _parse_strict_float(payload.get("volume_m3"), "volume_m3", errors) if "volume_m3" not in errors else None
    if volume_m3 is not None and volume_m3 <= 0.0:
        errors["volume_m3"] = "Volume must be greater than 0."

    temp_controlled = _parse_strict_bool(payload.get("temp_controlled"), "temp_controlled", errors) if "temp_controlled" not in errors else None
    hazmat = _parse_strict_bool(payload.get("hazmat"), "hazmat", errors) if "hazmat" not in errors else None

    priority = payload.get("priority")
    if "priority" not in errors:
        if not isinstance(priority, str) or priority.strip().lower() not in VALID_PRIORITIES:
            errors["priority"] = f"Priority must be one of: {', '.join(VALID_PRIORITIES)}."
        else:
            priority = priority.strip().lower()

    if errors:
        return None, errors

    return (
        Order(
            order_id=order_id,  # type: ignore[arg-type]
            pickup_lat=pickup_lat,  # type: ignore[arg-type]
            pickup_lon=pickup_lon,  # type: ignore[arg-type]
            drop_lat=drop_lat,  # type: ignore[arg-type]
            drop_lon=drop_lon,  # type: ignore[arg-type]
            weight_kg=weight_kg,  # type: ignore[arg-type]
            volume_m3=volume_m3,  # type: ignore[arg-type]
            temp_controlled=temp_controlled,  # type: ignore[arg-type]
            hazmat=hazmat,  # type: ignore[arg-type]
            priority=priority,  # type: ignore[arg-type]
        ),
        {},
    )
