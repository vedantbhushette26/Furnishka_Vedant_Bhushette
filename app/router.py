from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from app.models import (
    AVERAGE_SPEED_KMH,
    DEPOTS,
    Driver,
    HANDLING_HOURS,
    HMV_GVW_THRESHOLD_KG,
    MAX_DEPOT_TO_PICKUP_KM,
    MAX_DRIVER_HOURS_PER_DAY,
    Order,
    Truck,
    haversine_km,
)

PRIORITY_RANK: dict[str, int] = {
    "express": 0,
    "standard": 1,
    "economy": 2,
}


@dataclass(frozen=True)
class CandidateEvaluation:
    driver: Driver
    truck: Truck
    depot_to_pickup_km: float
    pickup_to_drop_km: float
    total_distance_km: float
    estimated_hours: float
    score: float
    reason: str


@dataclass(frozen=True)
class RoutingOutcome:
    matched: CandidateEvaluation | None
    blocking_reasons: list[dict[str, object]]


def compute_trip_metrics(depot: str, order: Order) -> tuple[float, float, float, float]:
    """Return (depot_to_pickup_km, pickup_to_drop_km, total_km, estimated_hours)."""
    depot_lat, depot_lon = DEPOTS[depot]
    depot_to_pickup_km = haversine_km(depot_lat, depot_lon, order.pickup_lat, order.pickup_lon)
    pickup_to_drop_km = haversine_km(
        order.pickup_lat, order.pickup_lon, order.drop_lat, order.drop_lon
    )
    total_km = depot_to_pickup_km + pickup_to_drop_km
    estimated_hours = (total_km / AVERAGE_SPEED_KMH) + HANDLING_HOURS
    return depot_to_pickup_km, pickup_to_drop_km, total_km, estimated_hours


def evaluate_hard_rules(
    driver: Driver,
    truck: Truck,
    order: Order,
    busy_driver_ids: set[str],
    busy_truck_ids: set[str],
) -> tuple[list[tuple[str, str]], tuple[float, float, float, float] | None]:
    """Evaluate all 8 hard rules for a (driver, truck, order) combination.

    Returns (failures, trip_metrics). `failures` is a list of (rule_id, message).
    """
    failures: list[tuple[str, str]] = []

    # Rule 1: Truck available, driver on_duty, neither assigned to an open order.
    if truck.status != "available":
        failures.append(("rule_1_availability", f"Truck {truck.truck_id} status is '{truck.status}' (must be 'available')."))
    if truck.truck_id in busy_truck_ids:
        failures.append(("rule_1_availability", f"Truck {truck.truck_id} is already assigned to an open order."))
    if driver.duty_status != "on_duty":
        failures.append(("rule_1_availability", f"Driver {driver.driver_id} duty_status is '{driver.duty_status}' (must be 'on_duty')."))
    if driver.driver_id in busy_driver_ids:
        failures.append(("rule_1_availability", f"Driver {driver.driver_id} is already assigned to an open order."))

    # Rule 2: Truck carries the order weight and volume.
    if truck.capacity_kg < order.weight_kg:
        failures.append(
            ("rule_2_capacity", f"Truck {truck.truck_id} capacity_kg ({truck.capacity_kg}) < order weight_kg ({order.weight_kg}).")
        )
    if truck.capacity_m3 < order.volume_m3:
        failures.append(
            ("rule_2_capacity", f"Truck {truck.truck_id} capacity_m3 ({truck.capacity_m3}) < order volume_m3 ({order.volume_m3}).")
        )

    # Rule 3: Temperature control.
    if order.temp_controlled and not truck.refrigerated:
        failures.append(
            ("rule_3_temp_control", f"Order requires temperature control, but truck {truck.truck_id} is not refrigerated.")
        )

    # Rule 4: Hazmat requires both hazmat-approved truck and hazmat-certified driver.
    if order.hazmat:
        if not truck.hazmat_approved:
            failures.append(
                ("rule_4_hazmat", f"Order is hazmat, but truck {truck.truck_id} is not hazmat_approved.")
            )
        if not driver.hazmat_certified:
            failures.append(
                ("rule_4_hazmat", f"Order is hazmat, but driver {driver.driver_id} is not hazmat_certified.")
            )

    # Rule 5: Heavy trucks (> 7,500 kg GVW) require HMV licence.
    if truck.gvw_kg > HMV_GVW_THRESHOLD_KG and driver.licence_class != "HMV":
        failures.append(
            ("rule_5_hmv_licence", f"Truck {truck.truck_id} GVW ({truck.gvw_kg} kg) > {HMV_GVW_THRESHOLD_KG} kg requires HMV licence (driver has {driver.licence_class}).")
        )

    # Rule 6: Driver and truck must be at the same depot.
    if driver.depot != truck.depot:
        failures.append(
            ("rule_6_same_depot", f"Driver depot ({driver.depot}) != truck depot ({truck.depot}).")
        )
        return failures, None

    # Rules 7 & 8 depend on the shared depot coordinates.
    depot_to_pickup_km, pickup_to_drop_km, total_km, estimated_hours = compute_trip_metrics(
        driver.depot, order
    )

    # Rule 8: Pickup must be within 100 km of depot.
    if depot_to_pickup_km > MAX_DEPOT_TO_PICKUP_KM:
        failures.append(
            ("rule_8_pickup_radius", f"Pickup is {depot_to_pickup_km:.1f} km from {driver.depot} depot (limit {MAX_DEPOT_TO_PICKUP_KM} km).")
        )

    # Rule 7: Driver total hours today must not exceed 9 hours.
    projected_hours = driver.hours_driven_today + estimated_hours
    if projected_hours > MAX_DRIVER_HOURS_PER_DAY:
        failures.append(
            ("rule_7_driver_hours", f"Driver {driver.driver_id} projected hours ({driver.hours_driven_today:.2f} + {estimated_hours:.2f} = {projected_hours:.2f}h) exceed {MAX_DRIVER_HOURS_PER_DAY}h.")
        )

    return failures, (depot_to_pickup_km, pickup_to_drop_km, total_km, estimated_hours)


def score_candidate(
    driver: Driver,
    truck: Truck,
    order: Order,
    depot_to_pickup_km: float,
    estimated_hours: float,
) -> tuple[float, str]:
    """Compute a deterministic dispatcher score (higher is better) and a human-readable reason.

    Scoring components:
    1. Capacity fit (0 to +35): rewards high weight & volume utilization so large trucks aren't wasted on small parcels.
    2. Specialist preservation (0 to -30): penalizes using hazmat-certified drivers, hazmat trucks,
       refrigerated trucks, or HMV drivers when the order/truck does not require them.
    3. Proximity & trip efficiency (0 to -20): penalizes deadhead distance from depot to pickup.
    4. Driver rating & workload (+rating * weight - hours_penalty): express orders weight driver rating
       much more heavily (x10 vs x4) so top-rated drivers are prioritized for express deliveries.
    """
    weight_util = order.weight_kg / truck.capacity_kg
    volume_util = order.volume_m3 / truck.capacity_m3
    avg_util = (weight_util + volume_util) / 2.0
    capacity_score = 35.0 * avg_util

    specialist_penalty = 0.0
    preserved_notes: list[str] = []
    if not order.hazmat:
        if driver.hazmat_certified:
            specialist_penalty += 12.0
        if truck.hazmat_approved:
            specialist_penalty += 8.0
    if not order.temp_controlled and truck.refrigerated:
        specialist_penalty += 10.0
    if truck.gvw_kg <= HMV_GVW_THRESHOLD_KG and driver.licence_class == "HMV":
        specialist_penalty += 5.0

    if specialist_penalty == 0.0:
        preserved_notes.append("no specialist resources wasted")

    proximity_penalty = (depot_to_pickup_km / MAX_DEPOT_TO_PICKUP_KM) * 15.0 + estimated_hours * 1.0

    rating_weight = 10.0 if order.priority == "express" else (5.0 if order.priority == "standard" else 3.0)
    driver_score = driver.rating * rating_weight - (driver.hours_driven_today * 0.5)

    total_score = capacity_score - specialist_penalty - proximity_penalty + driver_score

    reason_parts = [
        f"Matched from {driver.depot} depot ({depot_to_pickup_km:.1f} km to pickup, {estimated_hours:.2f}h est.)",
        f"truck {truck.truck_id} ({truck.truck_type}) at {weight_util * 100:.0f}% weight / {volume_util * 100:.0f}% volume utilization",
        f"driver {driver.driver_id} (rating {driver.rating:.1f}, {driver.hours_driven_today:.1f}h driven today)",
    ]
    if preserved_notes:
        reason_parts.append("; ".join(preserved_notes))

    return round(total_score, 4), "; ".join(reason_parts) + "."


def select_best_assignment(
    order: Order,
    drivers: Iterable[Driver],
    trucks: Iterable[Truck],
    busy_driver_ids: set[str],
    busy_truck_ids: set[str],
) -> RoutingOutcome:
    """Evaluate all same-depot (driver, truck) pairs and return the highest-scoring valid match or block reasons."""
    driver_list = list(drivers)
    truck_list = list(trucks)

    best: CandidateEvaluation | None = None
    rule_failure_counts: dict[str, int] = {}
    rule_sample_messages: dict[str, str] = {}

    for driver in driver_list:
        for truck in truck_list:
            # Skip cross-depot noise in blocking summaries unless no same-depot pairs exist.
            if driver.depot != truck.depot:
                continue

            failures, metrics = evaluate_hard_rules(
                driver=driver,
                truck=truck,
                order=order,
                busy_driver_ids=busy_driver_ids,
                busy_truck_ids=busy_truck_ids,
            )
            if failures:
                for rule_id, message in failures:
                    rule_failure_counts[rule_id] = rule_failure_counts.get(rule_id, 0) + 1
                    rule_sample_messages.setdefault(rule_id, message)
                continue

            assert metrics is not None
            depot_to_pickup_km, pickup_to_drop_km, total_km, estimated_hours = metrics
            score, reason = score_candidate(
                driver=driver,
                truck=truck,
                order=order,
                depot_to_pickup_km=depot_to_pickup_km,
                estimated_hours=estimated_hours,
            )
            candidate = CandidateEvaluation(
                driver=driver,
                truck=truck,
                depot_to_pickup_km=round(depot_to_pickup_km, 2),
                pickup_to_drop_km=round(pickup_to_drop_km, 2),
                total_distance_km=round(total_km, 2),
                estimated_hours=round(estimated_hours, 2),
                score=score,
                reason=reason,
            )
            if best is None or (
                candidate.score,
                candidate.driver.rating,
                -candidate.estimated_hours,
            ) > (
                best.score,
                best.driver.rating,
                -best.estimated_hours,
            ):
                best = candidate

    if best is not None:
        return RoutingOutcome(matched=best, blocking_reasons=[])

    if not rule_failure_counts:
        return RoutingOutcome(
            matched=None,
            blocking_reasons=[
                {
                    "rule": "rule_6_same_depot",
                    "blocked_pairs": 0,
                    "detail": "No driver and truck share the same depot.",
                }
            ],
        )

    blocking_reasons = [
        {
            "rule": rule_id,
            "blocked_pairs": count,
            "detail": rule_sample_messages[rule_id],
        }
        for rule_id, count in sorted(
            rule_failure_counts.items(), key=lambda item: (-item[1], item[0])
        )
    ]
    return RoutingOutcome(matched=None, blocking_reasons=blocking_reasons)


def sort_batch_orders(orders: list[Order]) -> list[Order]:
    """Order batch items so express and tightly constrained orders claim best resources first."""
    return sorted(
        orders,
        key=lambda o: (
            PRIORITY_RANK.get(o.priority, 99),
            not o.hazmat,
            not o.temp_controlled,
            -o.weight_kg,
            -o.volume_m3,
            o.order_id,
        ),
    )
