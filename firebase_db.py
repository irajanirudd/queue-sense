"""Database adapter for QueueSense supporting Cloud Firestore and Demo Mode."""

import copy
import json
import os
import threading
import uuid
from datetime import datetime, timezone

try:
    import firebase_admin
    from firebase_admin import auth as fb_auth
    from firebase_admin import credentials, firestore
    FIREBASE_SDK_AVAILABLE = True
except ImportError:
    FIREBASE_SDK_AVAILABLE = False
    firebase_admin = None
    fb_auth = None
    credentials = None
    firestore = None


COLLECTIONS = (
    "users",
    "doctors",
    "tokens",
    "counters",
    "consultations",
    "announcements",
    "settings",
    "audit_logs",
)


def utc_now_iso():
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def _serialize_value(val):
    """Convert Firestore DatetimeWithNanoseconds or datetime objects to ISO strings."""
    if hasattr(val, "isoformat"):
        return val.isoformat()
    if isinstance(val, dict):
        return {k: _serialize_value(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_serialize_value(v) for v in val]
    return val


class _LocalTxOps:
    """Transactional operations wrapper for LocalJsonAdapter."""

    def __init__(self, adapter):
        self._adapter = adapter

    def get(self, collection, doc_id):
        col = self._adapter._data.setdefault(collection, {})
        doc = col.get(doc_id)
        if doc is None:
            return None
        res = copy.deepcopy(doc)
        res["id"] = doc_id
        return res

    def set(self, collection, doc_id, data, merge=False):
        col = self._adapter._data.setdefault(collection, {})
        clean = self._adapter._resolve_timestamps(copy.deepcopy(data))
        clean.pop("id", None)
        if merge and doc_id in col:
            col[doc_id].update(clean)
        else:
            col[doc_id] = clean

    def update(self, collection, doc_id, data):
        col = self._adapter._data.setdefault(collection, {})
        if doc_id not in col:
            raise KeyError(f"Document {collection}/{doc_id} not found")
        clean = self._adapter._resolve_timestamps(copy.deepcopy(data))
        clean.pop("id", None)
        col[doc_id].update(clean)


class LocalJsonAdapter:
    """Thread-safe in-memory + JSON-backed database adapter for Demo Mode."""

    def __init__(self, db_path="demo_db.json"):
        self.mode = "demo"
        self.is_connected = True
        self.firebase_error = None
        self.db_path = db_path
        self._lock = threading.RLock()
        self._last_mtime = 0.0
        self._data = {c: {} for c in COLLECTIONS}
        self._load()

    def server_timestamp(self):
        return "__SERVER_TIMESTAMP__"

    def _resolve_timestamps(self, obj):
        if obj == "__SERVER_TIMESTAMP__":
            return utc_now_iso()
        if isinstance(obj, dict):
            return {k: self._resolve_timestamps(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self._resolve_timestamps(v) for v in obj]
        return obj

    def _load(self):
        if os.path.exists(self.db_path):
            try:
                mtime = os.path.getmtime(self.db_path)
                if mtime == self._last_mtime:
                    return
                with open(self.db_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                for c in COLLECTIONS:
                    self._data[c] = loaded.get(c, {})
                self._last_mtime = mtime
            except (OSError, json.JSONDecodeError):
                pass

    def _save(self):
        tmp_path = f"{self.db_path}.{os.getpid()}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(self._data, f, indent=2, ensure_ascii=False)
        os.replace(tmp_path, self.db_path)
        try:
            self._last_mtime = os.path.getmtime(self.db_path)
        except OSError:
            pass

    def reset_all(self):
        with self._lock:
            self._data = {c: {} for c in COLLECTIONS}
            self._save()

    def get_doc(self, collection, doc_id):
        with self._lock:
            self._load()
            doc = self._data.get(collection, {}).get(doc_id)
            if doc is None:
                return None
            res = copy.deepcopy(doc)
            res["id"] = doc_id
            return res

    def set_doc(self, collection, doc_id, data, merge=False):
        with self._lock:
            self._load()
            col = self._data.setdefault(collection, {})
            clean = self._resolve_timestamps(copy.deepcopy(data))
            clean.pop("id", None)
            if merge and doc_id in col:
                col[doc_id].update(clean)
            else:
                col[doc_id] = clean
            self._save()

    def add_doc(self, collection, data):
        doc_id = uuid.uuid4().hex[:20]
        self.set_doc(collection, doc_id, data)
        return doc_id

    def update_doc(self, collection, doc_id, data):
        with self._lock:
            self._load()
            col = self._data.setdefault(collection, {})
            if doc_id not in col:
                raise KeyError(f"Document {collection}/{doc_id} not found")
            clean = self._resolve_timestamps(copy.deepcopy(data))
            clean.pop("id", None)
            col[doc_id].update(clean)
            self._save()

    def delete_doc(self, collection, doc_id):
        with self._lock:
            col = self._data.get(collection, {})
            col.pop(doc_id, None)
            self._save()

    def query_docs(self, collection, filters=None, order_by=None, limit=None):
        with self._lock:
            self._load()
            col = self._data.get(collection, {})
            results = []
            for doc_id, doc in col.items():
                if filters:
                    match = True
                    for field, op, value in filters:
                        doc_val = doc.get(field)
                        if op == "==" and doc_val != value:
                            match = False
                            break
                        elif op == "!=" and doc_val == value:
                            match = False
                            break
                        elif op == "in" and doc_val not in value:
                            match = False
                            break
                        elif op == ">=" and (doc_val is None or doc_val < value):
                            match = False
                            break
                        elif op == "<=" and (doc_val is None or doc_val > value):
                            match = False
                            break
                    if not match:
                        continue
                item = copy.deepcopy(doc)
                item["id"] = doc_id
                results.append(item)

            if order_by:
                desc = order_by.startswith("-")
                key = order_by[1:] if desc else order_by
                results.sort(key=lambda d: (d.get(key) is None, d.get(key, "")), reverse=desc)

            if limit is not None:
                results = results[:limit]
            return results

    def run_transaction(self, callback):
        with self._lock:
            self._load()
            tx_ops = _LocalTxOps(self)
            result = callback(tx_ops)
            self._save()
            return result


class _FirestoreTxOps:
    """Transactional operations wrapper for FirestoreAdapter."""

    def __init__(self, db, transaction):
        self._db = db
        self._tx = transaction

    def get(self, collection, doc_id):
        ref = self._db.collection(collection).document(doc_id)
        snap = ref.get(transaction=self._tx)
        if not snap.exists:
            return None
        data = _serialize_value(snap.to_dict() or {})
        data["id"] = snap.id
        return data

    def set(self, collection, doc_id, data, merge=False):
        ref = self._db.collection(collection).document(doc_id)
        clean = dict(data)
        clean.pop("id", None)
        self._tx.set(ref, clean, merge=merge)

    def update(self, collection, doc_id, data):
        ref = self._db.collection(collection).document(doc_id)
        clean = dict(data)
        clean.pop("id", None)
        self._tx.update(ref, clean)


class FirestoreAdapter:
    """Production Cloud Firestore adapter using Firebase Admin SDK."""

    def __init__(self, cred_path=None, cred_json=None):
        self.mode = "firebase"
        self.firebase_error = None
        self.is_connected = False
        self._db = None

        if not FIREBASE_SDK_AVAILABLE:
            raise RuntimeError("firebase-admin package is not installed")

        if not firebase_admin._apps:
            if cred_json:
                info = json.loads(cred_json)
                cred = credentials.Certificate(info)
                firebase_admin.initialize_app(cred)
            elif cred_path and os.path.exists(cred_path):
                cred = credentials.Certificate(cred_path)
                firebase_admin.initialize_app(cred)
            else:
                raise FileNotFoundError("Firebase service account credentials not found")

        self._db = firestore.client()
        self.is_connected = True

    def server_timestamp(self):
        return firestore.SERVER_TIMESTAMP

    def get_doc(self, collection, doc_id):
        snap = self._db.collection(collection).document(doc_id).get()
        if not snap.exists:
            return None
        data = _serialize_value(snap.to_dict() or {})
        data["id"] = snap.id
        return data

    def set_doc(self, collection, doc_id, data, merge=False):
        clean = dict(data)
        clean.pop("id", None)
        self._db.collection(collection).document(doc_id).set(clean, merge=merge)

    def add_doc(self, collection, data):
        clean = dict(data)
        clean.pop("id", None)
        _, ref = self._db.collection(collection).add(clean)
        return ref.id

    def update_doc(self, collection, doc_id, data):
        clean = dict(data)
        clean.pop("id", None)
        self._db.collection(collection).document(doc_id).update(clean)

    def delete_doc(self, collection, doc_id):
        self._db.collection(collection).document(doc_id).delete()

    def query_docs(self, collection, filters=None, order_by=None, limit=None):
        ref = self._db.collection(collection)
        if filters:
            for field, op, value in filters:
                ref = ref.where(field, op, value)
        if order_by:
            desc = order_by.startswith("-")
            key = order_by[1:] if desc else order_by
            direction = firestore.Query.DESCENDING if desc else firestore.Query.ASCENDING
            ref = ref.order_by(key, direction=direction)
        if limit is not None:
            ref = ref.limit(limit)

        results = []
        for snap in ref.stream(timeout=10.0):
            data = _serialize_value(snap.to_dict() or {})
            data["id"] = snap.id
            results.append(data)
        return results

    def run_transaction(self, callback):
        tx = self._db.transaction()

        @firestore.transactional
        def _txn(transaction):
            tx_ops = _FirestoreTxOps(self._db, transaction)
            return callback(tx_ops)

        return _txn(tx)

    def verify_id_token(self, id_token):
        return fb_auth.verify_id_token(id_token)


def create_database_adapter():
    """Create the appropriate database adapter based on environment configuration."""
    mode = os.getenv("QUEUESENSE_MODE", "auto").strip().lower()
    cred_path = os.getenv("FIREBASE_CREDENTIALS_PATH", "serviceAccountKey.json").strip()
    cred_json = os.getenv("FIREBASE_CREDENTIALS_JSON", "").strip()
    demo_db_path = os.getenv("DEMO_DB_PATH", "demo_db.json").strip()

    if mode == "demo":
        return LocalJsonAdapter(db_path=demo_db_path)

    has_creds = bool(cred_json) or (bool(cred_path) and os.path.exists(cred_path))
    if mode == "firebase" or (mode == "auto" and has_creds):
        try:
            return FirestoreAdapter(cred_path=cred_path, cred_json=cred_json)
        except Exception as exc:
            if mode == "firebase":
                adapter = LocalJsonAdapter(db_path=demo_db_path)
                adapter.is_connected = False
                adapter.firebase_error = str(exc)
                return adapter
            adapter = LocalJsonAdapter(db_path=demo_db_path)
            adapter.firebase_error = f"Firebase unavailable ({exc}); running in Demo Mode."
            return adapter

    adapter = LocalJsonAdapter(db_path=demo_db_path)
    adapter.firebase_error = "No Firebase credentials configured; running in Demo Mode."
    return adapter
