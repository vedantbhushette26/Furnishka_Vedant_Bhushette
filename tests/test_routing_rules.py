import unittest
from pathlib import Path

from app.data_loader import load_fleet_data
from app.models import DEPOTS, Driver, Order, Truck
from app.router import evaluate_hard_rules, select_best_assignment, sort_batch_orders


def _make_driver(**overrides) -> Driver:
    defaults = dict(
        driver_id="D1",
        name="Test Driver",
        licence_class="HMV",
        hazmat_certified=True,
        depot="Delhi",
        hours_driven_today=0.0,
        duty_status="on_duty",
        rating=4.5,
    )
    defaults.update(overrides)
    return Driver(**defaults)


def _make_truck(**overrides) -> Truck:
    defaults = dict(
        truck_id="T1",
        truck_type="medium_truck",
        capacity_kg=5000.0,
        capacity_m3=20.0,
        gvw_kg=10000.0,
        refrigerated=True,
        hazmat_approved=True,
        depot="Delhi",
        status="available",
    )
    defaults.update(overrides)
    return Truck(**defaults)


def _make_order(**overrides) -> Order:
    d_lat, d_lon = DEPOTS["Delhi"]
    defaults = dict(
        order_id="ORD-1",
        pickup_lat=d_lat + 0.02,
        pickup_lon=d_lon + 0.02,
        drop_lat=d_lat + 0.1,
        drop_lon=d_lon + 0.1,
        weight_kg=500.0,
        volume_m3=2.0,
        temp_controlled=False,
        hazmat=False,
        priority="standard",
    )
    defaults.update(overrides)
    return Order(**defaults)


class TestHardRules(unittest.TestCase):
    def test_rule_1_truck_not_available_and_driver_off_duty(self):
        d = _make_driver(duty_status="off_duty")
        t = _make_truck(status="maintenance")
        failures, _ = evaluate_hard_rules(d, t, _make_order(), set(), set())
        rule_ids = {r for r, _ in failures}
        self.assertIn("rule_1_availability", rule_ids)

    def test_rule_1_already_assigned_open_order(self):
        d = _make_driver()
        t = _make_truck()
        failures, _ = evaluate_hard_rules(d, t, _make_order(), {"D1"}, {"T1"})
        rule_ids = {r for r, _ in failures}
        self.assertIn("rule_1_availability", rule_ids)

    def test_rule_2_capacity_weight_and_volume(self):
        d = _make_driver()
        t = _make_truck(capacity_kg=400.0, capacity_m3=1.5)
        failures, _ = evaluate_hard_rules(d, t, _make_order(weight_kg=500.0, volume_m3=2.0), set(), set())
        rule_ids = {r for r, _ in failures}
        self.assertIn("rule_2_capacity", rule_ids)

    def test_rule_3_temp_controlled_requires_refrigerated(self):
        d = _make_driver()
        t = _make_truck(refrigerated=False)
        failures, _ = evaluate_hard_rules(d, t, _make_order(temp_controlled=True), set(), set())
        self.assertEqual([r for r, _ in failures], ["rule_3_temp_control"])

    def test_rule_4_hazmat_requires_both_truck_and_driver(self):
        d = _make_driver(hazmat_certified=False)
        t = _make_truck(hazmat_approved=False)
        failures, _ = evaluate_hard_rules(d, t, _make_order(hazmat=True), set(), set())
        self.assertEqual(len(failures), 2)
        self.assertTrue(all(r == "rule_4_hazmat" for r, _ in failures))

    def test_rule_5_heavy_truck_requires_hmv_licence(self):
        d = _make_driver(licence_class="LMV")
        t = _make_truck(gvw_kg=7501.0)
        failures, _ = evaluate_hard_rules(d, t, _make_order(), set(), set())
        self.assertEqual([r for r, _ in failures], ["rule_5_hmv_licence"])

    def test_rule_6_same_depot_required(self):
        d = _make_driver(depot="Delhi")
        t = _make_truck(depot="Mumbai")
        failures, metrics = evaluate_hard_rules(d, t, _make_order(), set(), set())
        self.assertIsNone(metrics)
        self.assertEqual([r for r, _ in failures], ["rule_6_same_depot"])

    def test_rule_7_driver_9_hour_limit(self):
        d = _make_driver(hours_driven_today=8.6)
        t = _make_truck()
        failures, _ = evaluate_hard_rules(d, t, _make_order(), set(), set())
        self.assertEqual([r for r, _ in failures], ["rule_7_driver_hours"])

    def test_rule_8_pickup_within_100_km_of_depot(self):
        d = _make_driver(depot="Delhi")
        t = _make_truck(depot="Delhi")
        # Jaipur coordinates (~240 km from Delhi)
        order = _make_order(pickup_lat=26.9124, pickup_lon=75.7873)
        failures, _ = evaluate_hard_rules(d, t, order, set(), set())
        self.assertIn("rule_8_pickup_radius", [r for r, _ in failures])


class TestScoringAndBatchOrder(unittest.TestCase):
    def test_prefers_right_sized_non_specialist_truck_for_small_parcel(self):
        driver = _make_driver(driver_id="D-LMV", licence_class="LMV", hazmat_certified=False)
        small_van = _make_truck(
            truck_id="T-VAN",
            truck_type="van",
            capacity_kg=800.0,
            capacity_m3=4.5,
            gvw_kg=3200.0,
            refrigerated=False,
            hazmat_approved=False,
        )
        big_reefer = _make_truck(
            truck_id="T-BIG",
            truck_type="heavy_truck",
            capacity_kg=10000.0,
            capacity_m3=40.0,
            gvw_kg=16000.0,
            refrigerated=True,
            hazmat_approved=True,
        )
        # Make an HMV hazmat driver too so big_reefer is also valid
        hmv_driver = _make_driver(driver_id="D-HMV", licence_class="HMV", hazmat_certified=True)

        outcome = select_best_assignment(
            _make_order(weight_kg=300.0, volume_m3=1.5),
            [driver, hmv_driver],
            [small_van, big_reefer],
            set(),
            set(),
        )
        self.assertIsNotNone(outcome.matched)
        self.assertEqual(outcome.matched.truck.truck_id, "T-VAN")
        self.assertEqual(outcome.matched.driver.driver_id, "D-LMV")

    def test_express_order_prefers_highest_rated_driver(self):
        d_low = _make_driver(driver_id="D-LOW", rating=3.8, hours_driven_today=0.0, licence_class="LMV", hazmat_certified=False)
        d_high = _make_driver(driver_id="D-HIGH", rating=4.9, hours_driven_today=1.0, licence_class="LMV", hazmat_certified=False)
        van = _make_truck(
            truck_id="T-VAN",
            truck_type="van",
            capacity_kg=800.0,
            capacity_m3=4.5,
            gvw_kg=3200.0,
            refrigerated=False,
            hazmat_approved=False,
        )
        outcome = select_best_assignment(
            _make_order(priority="express"),
            [d_low, d_high],
            [van],
            set(),
            set(),
        )
        self.assertIsNotNone(outcome.matched)
        self.assertEqual(outcome.matched.driver.driver_id, "D-HIGH")

    def test_batch_sort_prioritizes_express_and_constrained_orders(self):
        orders = [
            _make_order(order_id="O-ECO", priority="economy", weight_kg=100.0),
            _make_order(order_id="O-STD", priority="standard", hazmat=False),
            _make_order(order_id="O-STD-HAZ", priority="standard", hazmat=True),
            _make_order(order_id="O-EXP", priority="express", weight_kg=200.0),
        ]
        sorted_ids = [o.order_id for o in sort_batch_orders(orders)]
        self.assertEqual(sorted_ids, ["O-EXP", "O-STD-HAZ", "O-STD", "O-ECO"])

    def test_dirty_csv_rows_are_skipped_safely(self):
        data_dir = Path(__file__).resolve().parent.parent / "data"
        result = load_fleet_data(data_dir)
        self.assertEqual(len(result.drivers), 12)
        self.assertEqual(len(result.trucks), 12)
        self.assertGreaterEqual(len(result.warnings), 5)


if __name__ == "__main__":
    unittest.main()
