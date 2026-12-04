import os
import re
import smtplib
import logging
from email.message import EmailMessage
from email.utils import formataddr

from flask import Flask, request, jsonify, send_from_directory
from flask_cors import CORS
from dotenv import load_dotenv

# Load environment variables from .env file if present
load_dotenv()

logging.basicConfig(level=logging.INFO, format="[%(asctime)s] %(levelname)s in %(module)s: %(message)s")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
INDEX_FILE = "thomas_portfolio.html"

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or os.urandom(24)
# Reject oversized request bodies (the form never needs more than a few KB)
app.config["MAX_CONTENT_LENGTH"] = 32 * 1024

# CORS only matters if the page is hosted on a different domain than this API.
# Set CORS_ORIGINS to a comma-separated list, e.g. "https://thomas.ge,https://www.thomas.ge"
_origins = [o.strip() for o in os.environ.get("CORS_ORIGINS", "*").split(",") if o.strip()]
CORS(app, resources={r"/contact": {"origins": _origins}})


def _env_int(name, default):
    try:
        return int(os.environ.get(name) or default)
    except ValueError:
        app.logger.warning(f"{name} is not a number, using {default}")
        return default


# Email configuration
MAIL_SERVER = os.environ.get("MAIL_SERVER") or "smtp.gmail.com"
MAIL_PORT = _env_int("MAIL_PORT", 587)
MAIL_USERNAME = os.environ.get("MAIL_USERNAME", "").strip()
MAIL_PASSWORD = os.environ.get("MAIL_PASSWORD", "").strip()
MAIL_RECIPIENT = (os.environ.get("MAIL_RECIPIENT") or MAIL_USERNAME).strip()
SMTP_TIMEOUT = 15

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_RE = re.compile(r"^\+?[\d\s()-]{7,20}$")
ALLOWED_NEEDS = {"New website", "Redesign of my site", "Booking or order form", "3D, animation or video", "Not sure yet"}
LIMITS = {"name": 80, "business": 80, "email": 120, "message": 1000}


def _clean_line(value, limit):
    """Single-line field: strip CR/LF (prevents header injection) and cap length."""
    return re.sub(r"[\r\n\t]+", " ", str(value or "")).strip()[:limit]


def _smtp_configured():
    return bool(MAIL_USERNAME and MAIL_PASSWORD and MAIL_RECIPIENT)


@app.route("/")
def index():
    """Serve the portfolio page so the form and the API share one origin."""
    return send_from_directory(BASE_DIR, INDEX_FILE)


@app.route("/screenshots/<path:filename>")
def screenshots(filename):
    """Project preview images. send_from_directory blocks path traversal (../)."""
    return send_from_directory(os.path.join(BASE_DIR, "screenshots"), filename, max_age=86400)


@app.route("/contact", methods=["POST"])
def handle_contact():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"success": False, "error": "Invalid JSON payload."}), 400

    # Honeypot (hidden field that only bots fill in)
    if str(data.get("website") or "").strip():
        app.logger.warning("Bot submission caught by honeypot.")
        return jsonify({"success": True, "message": "Message received."}), 200

    name = _clean_line(data.get("name"), LIMITS["name"])
    business = _clean_line(data.get("business"), LIMITS["business"])
    contact = _clean_line(data.get("email"), LIMITS["email"])
    need = _clean_line(data.get("need"), 60)
    if need not in ALLOWED_NEEDS:
        need = "Not sure yet"
    message = str(data.get("message") or "").replace("\r\n", "\n").strip()

    errors = {}
    if len(name) < 2:
        errors["name"] = "Name must be at least 2 characters long."
    is_email = bool(EMAIL_RE.match(contact))
    if not is_email and not PHONE_RE.match(contact):
        errors["email"] = "Please provide a valid email address or phone number."
    if len(message) < 10:
        errors["message"] = "Message must be at least 10 characters long."
    elif len(message) > LIMITS["message"]:
        errors["message"] = f"Message must be at most {LIMITS['message']} characters."
    if errors:
        return jsonify({"success": False, "error": next(iter(errors.values())), "fields": errors}), 400

    msg = EmailMessage()
    msg["Subject"] = f"New website enquiry from {name}" + (f" ({business})" if business else "")
    msg["From"] = formataddr(("Portfolio contact form", MAIL_USERNAME or "noreply@portfolio.local"))
    msg["To"] = MAIL_RECIPIENT or "admin@portfolio.local"
    if is_email:
        # Hitting "Reply" in your inbox answers the visitor, not yourself
        msg["Reply-To"] = formataddr((name, contact))
    msg.set_content(
        "You have received a new message from your portfolio contact form:\n\n"
        f"Name: {name}\n"
        f"Business: {business or 'Not specified'}\n"
        f"Contact (email/phone): {contact}\n"
        f"Service needed: {need}\n\n"
        f"Message:\n{message}\n"
    )

    if not _smtp_configured():
        app.logger.info("=== CONTACT FORM SUBMISSION (SMTP not configured) ===\n%s", msg.get_content())
        return jsonify({"success": True, "message": "Thank you! Your message has been received."}), 200

    try:
        if MAIL_PORT == 465:
            server = smtplib.SMTP_SSL(MAIL_SERVER, MAIL_PORT, timeout=SMTP_TIMEOUT)
        else:
            server = smtplib.SMTP(MAIL_SERVER, MAIL_PORT, timeout=SMTP_TIMEOUT)
        with server:
            if MAIL_PORT != 465:
                server.starttls()
            server.login(MAIL_USERNAME, MAIL_PASSWORD)
            server.send_message(msg)
        app.logger.info("Contact email sent (from %s)", contact)
    except Exception as smtp_err:
        app.logger.error("SMTP delivery failed: %s", smtp_err)
        return jsonify({"success": False, "error": "Failed to send your message. Please try again later or email me directly."}), 502

    return jsonify({"success": True, "message": "Thank you! Your message has been sent."}), 200


@app.errorhandler(413)
def too_large(_e):
    return jsonify({"success": False, "error": "Message is too large."}), 413


if __name__ == "__main__":
    port = _env_int("PORT", 5000)
    debug = os.environ.get("FLASK_DEBUG", "0").lower() in ("1", "true", "yes")
    # Debug mode only on your own machine; never expose the debugger publicly
    app.run(host="127.0.0.1" if debug else "0.0.0.0", port=port, debug=debug)
