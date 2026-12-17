from __future__ import annotations

import os
from pathlib import Path

from app.api import create_app

if __name__ == "__main__":
    base_dir = Path(__file__).resolve().parent
    db_path = os.getenv("ORDER_ROUTING_DB", str(base_dir / "order_routing.db"))
    port = int(os.getenv("PORT", "5000"))
    app = create_app(data_dir=base_dir / "data", db_path=db_path)
    app.run(host="0.0.0.0", port=port, debug=False)
