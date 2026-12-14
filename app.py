import os
import sqlite3
import requests
from flask import Flask, request, jsonify

app = Flask(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_CHAT_ID = str(os.getenv("ADMIN_CHAT_ID", ""))
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")
DB = "gds.db"

CATEGORIES = [
    "الذكاء الاصطناعي",
    "التصميم والمونتاج",
    "المواقع والاستضافة",
    "التسويق الإلكتروني",
    "التعليم والعمل الحر",
    "الترفيه والاشتراكات",
    "البطاقات وشحن الألعاب",
    "أدوات الأعمال والإنتاجية"
]

def db():
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    con.execute("""
        CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            category TEXT NOT NULL,
            price TEXT NOT NULL
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT,
            username TEXT,
            product TEXT,
            status TEXT DEFAULT 'جديد'
        )
    """)
    con.commit()
    return con

def send(chat_id, text, keyboard=None):
    if not BOT_TOKEN:
        return
    data = {"chat_id": chat_id, "text": text}
    if keyboard:
        data["reply_markup"] = keyboard
    requests.post(
        f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
        json=data,
        timeout=15
    )

def is_admin(chat_id):
    return str(chat_id) == ADMIN_CHAT_ID and bool(ADMIN_CHAT_ID)

def main_menu():
    return {
        "keyboard": [
            [{"text": "🛍️ المنتجات"}, {"text": "📦 طلباتي"}],
            [{"text": "🌐 اللغة"}, {"text": "📞 التواصل"}]
        ],
        "resize_keyboard": True
    }

def show_categories(chat_id):
    buttons = [
        [{"text": c, "callback_data": f"cat:{i}"}]
        for i, c in enumerate(CATEGORIES)
    ]
    send(chat_id, "اختر القسم الذي تريده:", {
        "inline_keyboard": buttons
    })

def show_products(chat_id, category):
    con = db()
    products = con.execute(
        "SELECT * FROM products WHERE category=?",
        (category,)
    ).fetchall()
    con.close()

    if not products:
        send(chat_id, "لا توجد منتجات في هذا القسم حالياً.")
        return

    buttons = []
    for p in products:
        buttons.append([{
            "text": f"{p['name']} - {p['price']} DZD",
            "callback_data": f"prod:{p['id']}"
        }])

    send(chat_id, f"منتجات قسم {category}:", {
        "inline_keyboard": buttons
    })

def show_product(chat_id, product_id):
    con = db()
    p = con.execute(
        "SELECT * FROM products WHERE id=?",
        (product_id,)
    ).fetchone()
    con.close()

    if not p:
        send(chat_id, "المنتج غير موجود.")
        return

    send(chat_id,
        f"🛍️ {p['name']}\n"
        f"📂 القسم: {p['category']}\n"
        f"💰 السعر: {p['price']} DZD\n\n"
        "لطلب المنتج اضغط على زر الطلب.",
        {
            "inline_keyboard": [[{
                "text": "✅ اطلب الآن",
                "callback_data": f"order:{p['id']}"
            }]]
        }
    )

def create_order(chat_id, username, product_id):
    con = db()
    p = con.execute(
        "SELECT * FROM products WHERE id=?",
        (product_id,)
    ).fetchone()

    if not p:
        con.close()
        send(chat_id, "المنتج غير موجود.")
        return

    con.execute(
        "INSERT INTO orders(user_id,username,product) VALUES(?,?,?)",
        (str(chat_id), username, p["name"])
    )
    order_id = con.execute(
        "SELECT last_insert_rowid()"
    ).fetchone()[0]
    con.commit()
    con.close()

    send(chat_id, f"✅ تم تسجيل طلبك رقم {order_id}.\nسنتواصل معك قريباً.")

    if ADMIN_CHAT_ID:
        send(
            ADMIN_CHAT_ID,
            f"📦 طلب جديد رقم {order_id}\n"
            f"الزبون: @{username or 'بدون اسم'}\n"
            f"المنتج: {p['name']}\n"
            f"رقم الحساب: {chat_id}"
        )

def admin_help(chat_id):
    send(chat_id,
        "👨‍💼 لوحة إدارة Global Digital Shop\n\n"
        "/add الاسم | القسم | السعر\n"
        "/price رقم_المنتج السعر\n"
        "/delete رقم_المنتج\n"
        "/products عرض المنتجات\n"
        "/orders عرض الطلبات\n"
        "/done رقم_الطلب\n"
        "/reject رقم_الطلب"
    )

def handle_admin(chat_id, text):
    con = db()

    if text == "/admin":
        admin_help(chat_id)

    elif text.startswith("/add "):
        try:
            name, category, price = [
                x.strip() for x in text[5:].split("|", 2)
            ]
            if category not in CATEGORIES:
                send(chat_id, "القسم غير صحيح. اختر أحد الأقسام الموجودة.")
            else:
                con.execute(
                    "INSERT INTO products(name,category,price) VALUES(?,?,?)",
                    (name, category, price)
                )
                con.commit()
                send(chat_id, "✅ تمت إضافة المنتج بنجاح.")
        except Exception:
            send(chat_id, "الصيغة:\n/add الاسم | القسم | السعر")

    elif text.startswith("/price "):
        try:
            product_id, price = text[7:].split()
            con.execute(
                "UPDATE products SET price=? WHERE id=?",
                (price, product_id)
            )
            con.commit()
            send(chat_id, "✅ تم تحديث السعر.")
        except Exception:
            send(chat_id, "الصيغة:\n/price رقم_المنتج السعر")

    elif text.startswith("/delete "):
        try:
            product_id = text.split()[1]
            con.execute("DELETE FROM products WHERE id=?", (product_id,))
            con.commit()
            send(chat_id, "✅ تم حذف المنتج.")
        except Exception:
            send(chat_id, "الصيغة:\n/delete رقم_المنتج")

    elif text == "/products":
        products = con.execute("SELECT * FROM products").fetchall()
        result = "\n".join(
            f"#{p['id']} - {p['name']} - {p['price']} DZD"
            for p in products
        )
        send(chat_id, result or "لا توجد منتجات.")

    elif text == "/orders":
        orders = con.execute("SELECT * FROM orders ORDER BY id DESC LIMIT 30").fetchall()
        result = "\n".join(
            f"#{o['id']} - {o['product']} - {o['status']}"
            for o in orders
        )
        send(chat_id, result or "لا توجد طلبات.")

    elif text.startswith("/done ") or text.startswith("/reject "):
        try:
            command, order_id = text.split()
            status = "مكتمل" if command == "/done" else "مرفوض"
            con.execute(
                "UPDATE orders SET status=? WHERE id=?",
                (status, order_id)
            )
            con.commit()
            send(chat_id, f"✅ تم تحديث الطلب إلى: {status}")
        except Exception:
            send(chat_id, "تحقق من رقم الطلب.")

    else:
        admin_help(chat_id)

    con.close()

@app.route("/health")
def health():
    return jsonify({
        "status": "running",
        "store": "Global Digital Shop"
    })

@app.route("/webhook", methods=["POST"])
def webhook():
    if WEBHOOK_SECRET:
        secret = request.headers.get(
            "X-Telegram-Bot-Api-Secret-Token", ""
        )
        if secret != WEBHOOK_SECRET:
            return "Unauthorized", 401

    update = request.get_json(silent=True) or {}

    if "callback_query" in update:
        q = update["callback_query"]
        chat_id = q["message"]["chat"]["id"]
        data = q["data"]
        username = q.get("from", {}).get("username", "")

        requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/answerCallbackQuery",
            json={"callback_query_id": q["id"]},
            timeout=10
        )

        if data.startswith("cat:"):
            index = int(data.split(":")[1])
            if 0 <= index < len(CATEGORIES):
                show_products(chat_id, CATEGORIES[index])

        elif data.startswith("prod:"):
            show_product(chat_id, int(data.split(":")[1]))

        elif data.startswith("order:"):
            create_order(chat_id, username, int(data.split(":")[1]))

        return jsonify({"ok": True})

    message = update.get("message", {})
    if not message:
        return jsonify({"ok": True})

    chat_id = message["chat"]["id"]
    text = message.get("text", "").strip()

    if is_admin(chat_id) and text.startswith("/"):
        handle_admin(chat_id, text)

    elif text == "/start":
        send(chat_id,
            "مرحباً بك في Global Digital Shop 🌐\n"
            "متجرك للخدمات والمنتجات الرقمية.",
            main_menu()
        )

    elif text == "🛍️ المنتجات":
        show_categories(chat_id)

    elif text == "📦 طلباتي":
        con = db()
        orders = con.execute(
            "SELECT * FROM orders WHERE user_id=? ORDER BY id DESC",
            (str(chat_id),)
        ).fetchall()
        con.close()
        result = "\n".join(
            f"طلب #{o['id']} - {o['product']} - {o['status']}"
            for o in orders
        )
        send(chat_id, result or "ليس لديك طلبات حالياً.")

    elif text == "🌐 اللغة":
        send(chat_id, "اللغة العربية متاحة حالياً.")

    elif text == "📞 التواصل":
        send(chat_id, "للتواصل مع الإدارة، أرسل رسالتك هنا.")

    else:
        send(chat_id, "استخدم أزرار القائمة للمتابعة.", main_menu())

    return jsonify({"ok": True})

if __name__ == "__main__":
    db()
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", 10000)))
