from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest

from app.api import create_app


SAMPLE_DELHI_ORDER = {
    "order_id": "ORD-TEST-1",
    "pickup_lat": 28.6304,
    "pickup_lon": 77.2177,
    "drop_lat": 28.4595,
    "drop_lon": 77.0266,
    "weight_kg": 350,
    "volume_m3": 2.0,
    "temp_controlled": False,
    "hazmat": False,
    "priority": "standard",
}


class TestOrderRoutingAPI(unittest.TestCase):
    def setUp(self):
        self.data_dir = Path(__file__).resolve().parent.parent / "data"
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "test_routing.db"
        self.app = create_app(data_dir=self.data_dir, db_path=self.db_path)
        self.client = self.app.test_client()

    def tearDown(self):
        self.app.extensions["routing_store"].close()
        self.tmp_dir.cleanup()

    def test_health_and_fleet_endpoints(self):
        res = self.client.get("/health")
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["drivers_loaded"], 12)
        self.assertEqual(body["trucks_loaded"], 12)

        drv_all = self.client.get("/drivers").get_json()
        drv_avail = self.client.get("/drivers?available=true").get_json()
        self.assertEqual(drv_all["count"], 12)
        self.assertEqual(drv_avail["count"], 11)  # DRV-004 is off_duty

        trk_all = self.client.get("/trucks").get_json()
        trk_avail = self.client.get("/trucks?available=true").get_json()
        self.assertEqual(trk_all["count"], 12)
        self.assertEqual(trk_avail["count"], 11)  # TRK-005 is maintenance

    def test_route_idempotent_retry_and_conflict(self):
        first = self.client.post("/orders/route", json=SAMPLE_DELHI_ORDER)
        self.assertEqual(first.status_code, 201)
        first_data = first.get_json()
        self.assertFalse(first_data["idempotent_replay"])
        self.assertIn("reason", first_data)
        self.assertIn("estimated_hours", first_data)
        self.assertIn("distance", first_data)

        # Exact retry must return 200 with the same driver & truck
        retry = self.client.post("/orders/route", json=SAMPLE_DELHI_ORDER)
        self.assertEqual(retry.status_code, 200)
        retry_data = retry.get_json()
        self.assertTrue(retry_data["idempotent_replay"])
        self.assertEqual(retry_data["driver"]["driver_id"], first_data["driver"]["driver_id"])
        self.assertEqual(retry_data["truck"]["truck_id"], first_data["truck"]["truck_id"])

        # Same order_id with modified payload must return 409 Conflict
        modified = dict(SAMPLE_DELHI_ORDER, weight_kg=400)
        conflict = self.client.post("/orders/route", json=modified)
        self.assertEqual(conflict.status_code, 409)

    def test_cancel_assignment_frees_driver_and_truck(self):
        route_res = self.client.post("/orders/route", json=SAMPLE_DELHI_ORDER)
        self.assertEqual(route_res.status_code, 201)
        assigned = route_res.get_json()
        driver_id = assigned["driver"]["driver_id"]
        truck_id = assigned["truck"]["truck_id"]

        # While open, driver and truck are not available
        avail_drivers = {d["driver_id"] for d in self.client.get("/drivers?available=true").get_json()["drivers"]}
        avail_trucks = {t["truck_id"] for t in self.client.get("/trucks?available=true").get_json()["trucks"]}
        self.assertNotIn(driver_id, avail_drivers)
        self.assertNotIn(truck_id, avail_trucks)

        # Cancel frees both
        del_res = self.client.delete(f"/assignments/{SAMPLE_DELHI_ORDER['order_id']}")
        self.assertEqual(del_res.status_code, 200)
        self.assertEqual(del_res.get_json()["status"], "cancelled")

        avail_drivers_after = {d["driver_id"] for d in self.client.get("/drivers?available=true").get_json()["drivers"]}
        avail_trucks_after = {t["truck_id"] for t in self.client.get("/trucks?available=true").get_json()["trucks"]}
        self.assertIn(driver_id, avail_drivers_after)
        self.assertIn(truck_id, avail_trucks_after)

    def test_complete_assignment_frees_truck_and_adds_hours_to_driver(self):
        route_res = self.client.post("/orders/route", json=SAMPLE_DELHI_ORDER)
        self.assertEqual(route_res.status_code, 201)
        assigned = route_res.get_json()
        driver_id = assigned["driver"]["driver_id"]
        before_hours = assigned["driver"]["hours_driven_today"]
        est_hours = assigned["estimated_hours"]

        comp_res = self.client.post(f"/assignments/{SAMPLE_DELHI_ORDER['order_id']}/complete")
        self.assertEqual(comp_res.status_code, 200)
        comp_data = comp_res.get_json()
        self.assertEqual(comp_data["status"], "completed")
        self.assertAlmostEqual(
            comp_data["driver"]["hours_driven_today"],
            before_hours + est_hours,
            places=3,
        )

    def test_bad_input_returns_400_with_field_errors(self):
        bad_order = {
            "order_id": "",
            "pickup_lat": 120.0,
            "pickup_lon": 77.2,
            "drop_lat": 28.4,
            "drop_lon": 77.0,
            "weight_kg": 0,
            "volume_m3": -1,
            "temp_controlled": "yes",
            "hazmat": False,
            "priority": "super_fast",
        }
        res = self.client.post("/orders/route", json=bad_order)
        self.assertEqual(res.status_code, 400)
        fields = res.get_json()["fields"]
        self.assertIn("order_id", fields)
        self.assertIn("pickup_lat", fields)
        self.assertIn("weight_kg", fields)
        self.assertIn("volume_m3", fields)
        self.assertIn("temp_controlled", fields)
        self.assertIn("priority", fields)

    def test_unroutable_order_returns_422_with_blocking_reasons(self):
        far_order = dict(SAMPLE_DELHI_ORDER, order_id="ORD-FAR", pickup_lat=26.9124, pickup_lon=75.7873)
        res = self.client.post("/orders/route", json=far_order)
        self.assertEqual(res.status_code, 422)
        body = res.get_json()
        self.assertEqual(body["error"], "unroutable_order")
        self.assertTrue(len(body["blocking_reasons"]) >= 1)

    def test_batch_routing_and_persistence_across_restart(self):
        batch = [
            dict(SAMPLE_DELHI_ORDER, order_id="ORD-B-ECO", priority="economy"),
            dict(SAMPLE_DELHI_ORDER, order_id="ORD-B-EXP", priority="express"),
        ]
        res = self.client.post("/orders/route-batch", json=batch)
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(body["processing_order"], ["ORD-B-EXP", "ORD-B-ECO"])
        self.assertEqual(body["summary"]["routed"], 2)

        # Simulate service restart using the same SQLite DB file
        self.app.extensions["routing_store"].close()
        self.app = create_app(data_dir=self.data_dir, db_path=self.db_path)
        self.client = self.app.test_client()
        fetched = self.client.get("/assignments/ORD-B-EXP")
        self.assertEqual(fetched.status_code, 200)
        self.assertEqual(fetched.get_json()["status"], "open")

    def test_concurrent_requests_do_not_double_book(self):
        o1 = dict(SAMPLE_DELHI_ORDER, order_id="ORD-CONC-1")
        o2 = dict(SAMPLE_DELHI_ORDER, order_id="ORD-CONC-2")

        def send_order(payload):
            with self.app.test_client() as c:
                return c.post("/orders/route", json=payload)

        with ThreadPoolExecutor(max_workers=2) as pool:
            r1, r2 = list(pool.map(send_order, [o1, o2]))

        self.assertEqual(r1.status_code, 201)
        self.assertEqual(r2.status_code, 201)
        d1, d2 = r1.get_json(), r2.get_json()
        self.assertNotEqual(d1["driver"]["driver_id"], d2["driver"]["driver_id"])
        self.assertNotEqual(d1["truck"]["truck_id"], d2["truck"]["truck_id"])


if __name__ == "__main__":
    unittest.main()
