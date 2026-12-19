# QueueSense — Smart Clinic Queue Manager

QueueSense is a clinic queue management web application with ML-assisted waiting-time prediction, dynamic priority queues, QR check-in, multilingual patient portal, staff operations dashboard, analytics, and a public waiting room display.

## Quick Start (Demo Mode)

### Option A: Single Combined Server (Port 5000)
```bash
pip install -r requirements.txt
python app.py
```

### Option B: Separate Patient Server & Clinic Server
Run each in its own terminal (they share `demo_db.json` or Cloud Firestore):
```bash
# Terminal 1 — Patient Portal & Waiting Room Display (http://127.0.0.1:5001)
python patient_server.py

# Terminal 2 — Clinic Staff & Analytics Server (http://127.0.0.1:5002)
python clinic_server.py
```

Open `http://localhost:5000` in your browser.

When Firebase credentials are not configured, QueueSense automatically starts in **Demo Mode** using a local JSON adapter (`demo_db.json`) seeded with synthetic clinic data:
- 3 doctors across 3 departments (General Medicine, Dermatology, Pediatrics)
- 48 synthetic historical consultations (labeled `is_synthetic: true`)
- Active waiting tokens, 1 ongoing consultation, and 1 No Show token

### Demo Staff Credentials (`/login`)
Demo login buttons are available on `/login` **only when Demo Mode is active**:
- **Admin**: `admin@queuesense.demo` (Dr. Kavita Menon)
- **Clinical Staff**: `nurse@queuesense.demo` (Ananya Iyer — can assign `Urgent` priority)
- **Front Desk Staff**: `staff@queuesense.demo` (Rohan Deshmukh)

## Firebase Setup (Production Mode)

1. Create a Firebase project on the Spark (free) plan and enable **Cloud Firestore** and **Firebase Authentication** (Email/Password).
2. Generate a Firebase Admin SDK service account JSON key (`serviceAccountKey.json`) and place it in the project root (never commit it to Git).
3. Copy `.env.example` to `.env` and set `QUEUESENSE_MODE=firebase`, `FIREBASE_CREDENTIALS_PATH=serviceAccountKey.json`, and your `FIREBASE_*` web config variables.
4. Deploy `firestore.rules` to your Firebase project:
   ```bash
   firebase deploy --only firestore:rules
   ```
5. Create staff/admin user documents in the `users/{uid}` Firestore collection with `role` set to `admin`, `clinical_staff`, or `staff`.

## Key URLs

- `/` — Patient Registration & Clinic QR
- `/track/<tracking_id>` — Patient Live Queue Tracking Portal
- `/login` — Staff & Admin Sign In
- `/staff` — Staff Operations Dashboard
- `/doctors` — Doctors & Clinic Settings
- `/analytics` — Chart.js Operations Analytics & CSV Export
- `/display` — Public Waiting Room TV Display (zero PII)

## Limitations

- Automated SMS (Twilio) and WhatsApp Business API require external credentials in `.env`; by default, QueueSense provides in-app alerts, browser notifications, and WhatsApp click-to-chat links.
- In Demo Mode, data is persisted locally to `demo_db.json` instead of Cloud Firestore.
