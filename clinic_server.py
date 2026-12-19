"""QueueSense Clinic Staff Operations & Analytics Server (Port 5002)."""

import os
from app import create_app

if __name__ == "__main__":
    application = create_app(server_role="clinic")
    port = int(os.getenv("CLINIC_PORT", "5002"))
    debug = os.getenv("FLASK_DEBUG", "true").lower() == "true"
    print(f"Starting QueueSense Clinic Server on http://127.0.0.1:{port}")
    application.run(host="0.0.0.0", port=port, debug=debug)
