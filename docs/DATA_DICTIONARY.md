# Data Dictionary

## Depots
Fixed hub coordinates used for distance and proximity calculations:
- `Delhi`: `(28.6139, 77.2090)`
- `Mumbai`: `(19.0760, 72.8777)`
- `Bengaluru`: `(12.9716, 77.5946)`
- `Hyderabad`: `(17.3850, 78.4867)`

## `drivers.csv`
| Column | Type | Description |
|---|---|---|
| `driver_id` | string | Unique driver identifier (e.g., `DRV-001`) |
| `name` | string | Driver full name |
| `licence_class` | enum | `LMV` (light motor vehicle) or `HMV` (heavy motor vehicle, required for `gvw_kg > 7500`) |
| `hazmat_certified` | bool | `true`/`false` — whether driver is certified for hazardous materials |
| `depot` | string | Home depot (`Delhi`, `Mumbai`, `Bengaluru`, `Hyderabad`) |
| `hours_driven_today` | float | Hours already driven today (`0.0` to `9.0`) |
| `duty_status` | enum | `on_duty` or `off_duty` |
| `rating` | float | Driver performance rating (`1.0` to `5.0`) |

## `trucks.csv`
| Column | Type | Description |
|---|---|---|
| `truck_id` | string | Unique truck identifier (e.g., `TRK-001`) |
| `truck_type` | string | Vehicle category (e.g., `van`, `light_truck`, `medium_truck`, `heavy_truck`, `reefer`) |
| `capacity_kg` | float | Maximum payload weight in kg (`> 0`) |
| `capacity_m3` | float | Maximum cargo volume in cubic meters (`> 0`) |
| `gvw_kg` | float | Gross vehicle weight in kg (`> 0`; `> 7500` requires `HMV` licence) |
| `refrigerated` | bool | `true`/`false` — whether truck supports temperature-controlled cargo |
| `hazmat_approved` | bool | `true`/`false` — whether truck is approved for hazardous materials |
| `depot` | string | Home depot (`Delhi`, `Mumbai`, `Bengaluru`, `Hyderabad`) |
| `status` | enum | `available` or `maintenance` |

## `orders.csv`
| Column | Type | Description |
|---|---|---|
| `order_id` | string | Unique order identifier (e.g., `ORD-101`) |
| `pickup_lat` | float | Pickup latitude (`-90` to `90`) |
| `pickup_lon` | float | Pickup longitude (`-180` to `180`) |
| `drop_lat` | float | Drop-off latitude (`-90` to `90`) |
| `drop_lon` | float | Drop-off longitude (`-180` to `180`) |
| `weight_kg` | float | Order weight in kg (`> 0`) |
| `volume_m3` | float | Order volume in cubic meters (`> 0`) |
| `temp_controlled` | bool | `true`/`false` — requires refrigerated truck |
| `hazmat` | bool | `true`/`false` — requires hazmat-approved truck and hazmat-certified driver |
| `priority` | enum | `express`, `standard`, or `economy` |
