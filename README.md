# Order Routing API

A thread-safe, SQLite-backed Flask web service that routes delivery orders to the best valid `(driver, truck)` pair across four depots (`Delhi`, `Mumbai`, `Bengaluru`, `Hyderabad`), or explains clearly which hard rules blocked an order.

## Setup and Run

Requires Python 3.10+ and `Flask`:

```bash
cd order_routing_api
pip install -r requirements.txt
python run.py
```

By default, the server listens on `http://localhost:5000` and persists state in `order_routing.db` (override via `PORT` and `ORDER_ROUTING_DB` environment variables).

## Running Tests

Run the full automated test suite (21 tests covering all 8 hard rules, scoring preferences, API endpoints, idempotency, concurrency, cancel/complete flows, dirty CSV handling, and restart persistence):

```bash
python -m unittest discover -s tests -v
```

## API Endpoints & Examples

### `GET /health`
```bash
curl http://localhost:5000/health
```

### `GET /drivers` and `GET /trucks`
Optional `?available=true` filter returns only currently unassigned, on-duty/available resources:
```bash
curl "http://localhost:5000/drivers?available=true"
curl "http://localhost:5000/trucks?available=true"
```

### `POST /orders/route`
Routes a single order. Returns `201 Created` on a new assignment, `200 OK` on an identical idempotent retry, `409 Conflict` if the same `order_id` is reused with a different payload, `400 Bad Request` on invalid input, or `422 Unprocessable Entity` with `blocking_reasons` if no valid pair exists.

```bash
curl -X POST http://localhost:5000/orders/route \
  -H "Content-Type: application/json" \
  -d '{
    "order_id": "ORD-101",
    "pickup_lat": 28.6304,
    "pickup_lon": 77.2177,
    "drop_lat": 28.4595,
    "drop_lon": 77.0266,
    "weight_kg": 350,
    "volume_m3": 2.0,
    "temp_controlled": false,
    "hazmat": false,
    "priority": "standard"
  }'
```

### `POST /orders/route-batch`
Routes a list of orders in one call (`[...]` or `{"orders": [...]}`):
```bash
curl -X POST http://localhost:5000/orders/route-batch \
  -H "Content-Type: application/json" \
  -d '[
    {
      "order_id": "ORD-201",
      "pickup_lat": 28.6304,
      "pickup_lon": 77.2177,
      "drop_lat": 28.4595,
      "drop_lon": 77.0266,
      "weight_kg": 350,
      "volume_m3": 2.0,
      "temp_controlled": false,
      "hazmat": false,
      "priority": "economy"
    },
    {
      "order_id": "ORD-202",
      "pickup_lat": 28.7041,
      "pickup_lon": 77.1025,
      "drop_lat": 28.5355,
      "drop_lon": 77.3910,
      "weight_kg": 1800,
      "volume_m3": 8.0,
      "temp_controlled": true,
      "hazmat": false,
      "priority": "express"
    }
  ]'
```

### `GET /assignments` and `GET /assignments/{order_id}`
```bash
curl "http://localhost:5000/assignments?status=open"
curl http://localhost:5000/assignments/ORD-101
```

### `DELETE /assignments/{order_id}`
Cancels an open assignment and frees both the driver and truck:
```bash
curl -X DELETE http://localhost:5000/assignments/ORD-101
```

### `POST /assignments/{order_id}/complete`
Marks an open assignment as `completed`, frees the truck and driver for subsequent orders, and adds `estimated_hours` to the driver's `hours_driven_today`:
```bash
curl -X POST http://localhost:5000/assignments/ORD-101/complete
```

## Scoring Rule & Rationale

Once all 8 hard rules pass, `score_candidate` in `app/router.py` ranks valid `(driver, truck)` pairs using four components:

1. **Capacity Fit (`+35 * avg_utilization`)**: Averages weight and volume utilization so small parcels go into vans instead of wasting heavy trucks.
2. **Specialist Preservation (penalties)**:
   - `-12` for using a `hazmat_certified` driver on a non-hazmat order
   - `-8` for using a `hazmat_approved` truck on a non-hazmat order
   - `-10` for using a `refrigerated` truck on a non-temperature-controlled order
   - `-5` for using an `HMV` driver on a light truck (`gvw_kg <= 7500`)
   This keeps scarce specialist resources available for orders that strictly require them.
3. **Proximity & Trip Efficiency (`-(depot_to_pickup_km / 100) * 15 - estimated_hours`)**: Prefers depots closer to the pickup point to minimize deadhead distance.
4. **Driver Rating & Workload (`+rating * priority_weight - hours_driven_today * 0.5`)**: Uses `priority_weight = 10` for `express`, `5` for `standard`, and `3` for `economy`, so `express` orders get the highest-rated available drivers while balancing daily hours.

## Design Decisions (Part C) & Assumptions

- **Repeated calls (Idempotency)**: `POST /orders/route` hashes the canonical order payload (`order_fingerprint`). Re-submitting the same `order_id` with the same payload returns `200 OK` with `idempotent_replay: true` and the existing assignment without double-booking. Re-submitting the same `order_id` with a different payload returns `409 Conflict`.
- **Two requests at once (Concurrency)**: `RoutingStore` wraps all read-evaluate-assign operations in a `threading.RLock` backed by SQLite commits, preventing two concurrent requests from claiming the same driver or truck.
- **Batch ordering**: `sort_batch_orders` processes `express` -> `standard` -> `economy`, tie-breaking by `hazmat`, `temp_controlled`, and heavier `weight_kg` first so high-priority and tightly constrained orders claim scarce resources before general cargo.
- **Bad input**: `validate_order_payload` enforces strict types (rejecting booleans as numbers or strings as booleans), `weight_kg > 0`, `volume_m3 > 0`, valid lat/lon bounds (`[-90, 90]`, `[-180, 180]`), and known `priority` values, returning `400 Bad Request` with per-field errors.
- **Untrusted CSV data**: `app/data_loader.py` validates every CSV row on load, skipping rows with unknown depots, negative capacities/hours, out-of-range ratings, invalid enums, or duplicate IDs, and logs warnings (surfaced in `/health` via `data_warnings_count`).
- **Restart persistence**: State is persisted in SQLite (`order_routing.db`). On restart, open assignments and updated driver `hours_driven_today` are preserved rather than lost in memory.
- **Assumptions**: Fixed depot coordinates (`Delhi`: `28.6139, 77.2090`; `Mumbai`: `19.0760, 72.8777`; `Bengaluru`: `12.9716, 77.5946`; `Hyderabad`: `17.3850, 78.4867`). Completing an assignment frees both the truck and the driver (if the driver still has hours remaining under 9h/day) so they can take another order.

## What I Would Do Next

- Add multi-stop / milk-run consolidation and return-to-depot hours tracking.
- Replace straight-line haversine estimates with road-network routing (e.g., OSRM) and live traffic ETAs.
- Add database migrations (Alembic) and an explicit `Idempotency-Key` header alongside `order_id` deduplication.
