
import os
import logging
import requests
from flask import Flask, request, jsonify

app = Flask(__name__)
logging.basicConfig(level=logging.INFO)

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_CHAT_ID = os.getenv("ADMIN_CHAT_ID", "")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")

API = f"https://api.telegram.org/bot{BOT_TOKEN}"

PRODUCTS = [
    {"id": "1", "name": "Netflix Subscription", "price": "Contact us"},
    {"id": "2", "name": "YouTube Premium", "price": "Contact us"},
    {"id": "3", "name": "Gaming Recharge", "price": "Contact us"},
]

def send_message(chat_id, text, keyboard=None):
    if not BOT_TOKEN:
        logging.error("BOT_TOKEN is missing")
        return

    payload = {"chat_id": chat_id, "text": text}
    if keyboard:
        payload["reply_markup"] = keyboard

    try:
        requests.post(
            f"{API}/sendMessage",
            json=payload,
            timeout=20
        )
    except requests.RequestException:
        logging.exception("Telegram request failed")


def main_keyboard():
    return {
        "keyboard": [
            [{"text": "🛍️ Products"}, {"text": "📦 My Orders"}],
            [{"text": "🌐 Language"}, {"text": "📞 Contact"}]
        ],
        "resize_keyboard": True
    }


def show_products(chat_id):
    buttons = []
    for product in PRODUCTS:
        buttons.append([{
            "text": f"{product['name']} - {product['price']}",
            "callback_data": f"product_{product['id']}"
        }])

    send_message(
        chat_id,
        "🛍️ Global Digital Shop\n\nChoose a digital product:",
        {
            "inline_keyboard": buttons
        }
    )


@app.route("/", methods=["GET"])
def home():
    return jsonify({
        "store": "Global Digital Shop",
        "status": "running"
    })


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"})


@app.route("/webhook", methods=["POST"])
def webhook():
    if WEBHOOK_SECRET:
        supplied = request.headers.get(
            "X-Telegram-Bot-Api-Secret-Token", ""
        )
        if supplied != WEBHOOK_SECRET:
            return jsonify({"error": "Unauthorized"}), 403

    update = request.get_json(silent=True) or {}

    message = update.get("message")
    if message:
        chat_id = message["chat"]["id"]
        text = message.get("text", "").strip()

        if text == "/start":
            send_message(
                chat_id,
                "Welcome to Global Digital Shop! 🌍\n"
                "مرحبا بك في متجرنا للخدمات الرقمية.",
                main_keyboard()
            )

        elif text in ["/products", "🛍️ Products"]:
            show_products(chat_id)

        elif text == "📦 My Orders":
            send_message(chat_id, "Your orders will appear here.")

        elif text == "🌐 Language":
            send_message(
                chat_id,
                "Languages: Arabic 🇩🇿 | English 🇬🇧 | French 🇫🇷"
            )

        elif text == "📞 Contact":
            send_message(
                chat_id,
                "Please contact our store administrator."
            )

        elif text.startswith("/admin"):
            if str(chat_id) == str(ADMIN_CHAT_ID):
                send_message(chat_id, "Admin panel is ready.")
            else:
                send_message(chat_id, "Access denied.")

        else:
            send_message(
                chat_id,
                "Please choose an option from the menu.",
                main_keyboard()
            )

    callback = update.get("callback_query")
    if callback:
        chat_id = callback["message"]["chat"]["id"]
        data = callback.get("data", "")

        if data.startswith("product_"):
            product_id = data.replace("product_", "")
            product = next(
                (p for p in PRODUCTS if p["id"] == product_id),
                None
            )

            if product:
                send_message(
                    chat_id,
                    f"📦 {product['name']}\n"
                    f"Price: {product['price']}\n\n"
                    "To order, contact our administrator."
                )

        try:
            requests.post(
                f"{API}/answerCallbackQuery",
                json={"callback_query_id": callback["id"]},
                timeout=10
            )
        except requests.RequestException:
            logging.exception("Callback response failed")

    return jsonify({"ok": True})


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", 10000))
    )
