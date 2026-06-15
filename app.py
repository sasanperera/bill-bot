import os
import json
import base64
import re
import requests
from flask import Flask, request, jsonify
import google.generativeai as genai
import gspread
from google.oauth2.service_account import Credentials
from datetime import datetime

app = Flask(__name__)

# ── Gemini (free tier) ────────────────────────────────────
genai.configure(api_key=os.environ["GEMINI_API_KEY"])
model = genai.GenerativeModel("gemini-1.5-flash")   # free, fast, handles images

# ── Google Sheets ─────────────────────────────────────────
SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
creds  = Credentials.from_service_account_file("google_creds.json", scopes=SCOPES)
gc     = gspread.authorize(creds)
sheet  = gc.open_by_key(os.environ["GOOGLE_SHEET_ID"]).sheet1

# ── WhatsApp ──────────────────────────────────────────────
WA_TOKEN    = os.environ["WHATSAPP_TOKEN"]
WA_PHONE_ID = os.environ["WHATSAPP_PHONE_ID"]
VERIFY_TOKEN = os.environ["VERIFY_TOKEN"]


# ── Webhook verification ──────────────────────────────────
@app.route("/webhook", methods=["GET"])
def verify():
    if request.args.get("hub.verify_token") == VERIFY_TOKEN:
        return request.args.get("hub.challenge"), 200
    return "Invalid token", 403


# ── Receive WhatsApp messages ─────────────────────────────
@app.route("/webhook", methods=["POST"])
def webhook():
    data = request.get_json()
    try:
        msg    = data["entry"][0]["changes"][0]["value"]["messages"][0]
        sender = msg["from"]
        if msg["type"] == "image":
            process_bill(sender, msg["image"]["id"])
        else:
            send_whatsapp(sender, "👋 Send me a photo of any bill and I'll record it!")
    except (KeyError, IndexError):
        pass
    return jsonify({"status": "ok"}), 200


# ── Core logic ────────────────────────────────────────────
def process_bill(sender: str, image_id: str):
    # 1. Get image download URL from WhatsApp
    meta_resp = requests.get(
        f"https://graph.facebook.com/v19.0/{image_id}",
        headers={"Authorization": f"Bearer {WA_TOKEN}"}
    )
    image_url = meta_resp.json()["url"]

    # 2. Download image bytes
    img_resp  = requests.get(image_url, headers={"Authorization": f"Bearer {WA_TOKEN}"})
    image_b64 = base64.standard_b64encode(img_resp.content).decode("utf-8")
    mime_type = img_resp.headers.get("Content-Type", "image/jpeg")

    # 3. Send to Gemini (free) to extract bill data
    image_part = {"mime_type": mime_type, "data": image_b64}
    prompt = (
        "Extract bill/receipt details from this image. "
        "Return ONLY a raw JSON object (no markdown, no backticks) with these keys: "
        "date (YYYY-MM-DD), vendor, category (Food/Transport/Utilities/Shopping/Medical/Other), "
        "amount (number only), currency, items (short comma-separated list), notes. "
        "Use null for any field not found."
    )

    response = model.generate_content([prompt, image_part])
    raw = response.text.strip()

    # 4. Parse JSON safely
    try:
        bill = json.loads(raw)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        bill  = json.loads(match.group()) if match else {}

    today = datetime.now().strftime("%Y-%m-%d")
    row = [
        bill.get("date")     or today,
        bill.get("vendor")   or "Unknown",
        bill.get("category") or "Other",
        bill.get("amount")   or "",
        bill.get("currency") or "INR",
        bill.get("items")    or "",
        bill.get("notes")    or "",
    ]

    # 5. Append row to Google Sheets
    sheet.append_row(row)

    # 6. Confirm back on WhatsApp
    send_whatsapp(
        sender,
        f"✅ *Bill recorded!*\n\n"
        f"🏪 *Vendor:* {bill.get('vendor', 'Unknown')}\n"
        f"💰 *Amount:* {bill.get('currency', 'INR')} {bill.get('amount', '?')}\n"
        f"📂 *Category:* {bill.get('category', 'Other')}\n"
        f"📅 *Date:* {bill.get('date', today)}"
    )


def send_whatsapp(to: str, message: str):
    requests.post(
        f"https://graph.facebook.com/v19.0/{WA_PHONE_ID}/messages",
        headers={
            "Authorization": f"Bearer {WA_TOKEN}",
            "Content-Type": "application/json"
        },
        json={
            "messaging_product": "whatsapp",
            "to": to,
            "type": "text",
            "text": {"body": message}
        }
    )


if __name__ == "__main__":
    app.run(port=5000, debug=False)
