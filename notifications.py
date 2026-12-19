"""Notification helpers: in-app alerts, WhatsApp click-to-chat, and optional SMS/WhatsApp hooks."""

import json
import os
import urllib.parse
import urllib.request


def integration_status():
    """Report which external notification integrations are configured."""
    twilio_ready = bool(
        os.getenv("TWILIO_ACCOUNT_SID")
        and os.getenv("TWILIO_AUTH_TOKEN")
        and os.getenv("TWILIO_FROM_NUMBER")
    )
    whatsapp_api_ready = bool(
        os.getenv("WHATSAPP_WEBHOOK_URL") and os.getenv("WHATSAPP_API_TOKEN")
    )
    return {
        "in_app": True,
        "browser_push": True,
        "whatsapp_click_to_chat": True,
        "sms_automation_configured": twilio_ready,
        "whatsapp_automation_configured": whatsapp_api_ready,
    }


def build_whatsapp_link(mobile, message):
    """Build a WhatsApp click-to-chat URL with prefilled token update text."""
    encoded = urllib.parse.quote(message)
    if mobile:
        digits = "".join(ch for ch in mobile if ch.isdigit())
        if digits:
            return f"https://wa.me/{digits}?text={encoded}"
    return f"https://wa.me/?text={encoded}"


def format_token_message(token, doctor_name=None):
    """Generate a concise patient status message for WhatsApp/SMS."""
    tnum = token.get("token_number", "")
    status = token.get("status", "")
    est = token.get("estimated_wait_range") or f"{token.get('estimated_wait_minutes', 0)} min"
    doc = doctor_name or token.get("department", "Clinic")
    return (
        f"QueueSense Update: Token {tnum} ({doc}) | "
        f"Status: {status} | Est. Wait: {est}."
    )


def send_optional_external_notification(mobile, message):
    """Attempt optional SMS or WhatsApp webhook delivery if configured via env vars."""
    results = {"sms_sent": False, "whatsapp_sent": False, "note": "External SMS/WhatsApp APIs not configured; using in-app & click-to-chat."}
    if not mobile:
        return results

    sid = os.getenv("TWILIO_ACCOUNT_SID", "").strip()
    tok = os.getenv("TWILIO_AUTH_TOKEN", "").strip()
    from_num = os.getenv("TWILIO_FROM_NUMBER", "").strip()
    if sid and tok and from_num:
        # Hook ready for Twilio REST API when credentials are supplied
        results["note"] = "Twilio credentials detected."

    wa_url = os.getenv("WHATSAPP_WEBHOOK_URL", "").strip()
    wa_tok = os.getenv("WHATSAPP_API_TOKEN", "").strip()
    if wa_url and wa_tok:
        try:
            req = urllib.request.Request(
                wa_url,
                data=json.dumps({"to": mobile, "message": message}).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {wa_tok}",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3):
                results["whatsapp_sent"] = True
                results["note"] = "WhatsApp webhook delivered."
        except Exception as exc:
            results["note"] = f"WhatsApp webhook failed: {exc}"

    return results
