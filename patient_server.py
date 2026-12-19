"""QueueSense Patient Portal & Waiting Room Display Server (Port 5001)."""

import os
from app import create_app

if __name__ == "__main__":
    application = create_app(server_role="patient")
    port = int(os.getenv("PATIENT_PORT", "5001"))
    debug = os.getenv("FLASK_DEBUG", "true").lower() == "true"
    print(f"Starting QueueSense Patient Server on http://127.0.0.1:{port}")
    application.run(host="0.0.0.0", port=port, debug=debug)
