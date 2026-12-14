
import os
import secrets
from decimal import Decimal, InvalidOperation
from datetime import date, timedelta

import psycopg2
import requests

from flask import (
    Flask, request, jsonify, session,
    redirect, render_template_string, abort
)
from psycopg2.extras import RealDictCursor


# =====================================================
# CONFIGURATION
# =====================================================

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY") or secrets.token_hex(32)

BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_CHAT_ID = str(os.getenv("ADMIN_CHAT_ID", ""))
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")
DATABASE_URL = os.getenv("DATABASE_URL")
CRON_SECRET = os.getenv("CRON_SECRET", "")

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

EXPENSE_CATEGORIES = [
    "اشتراكات وخدمات",
    "التسويق والإعلانات",
    "شراء المنتجات",
    "الرواتب والأجور",
    "الاستضافة والتقنية",
    "العمولات والرسوم",
    "النقل والتوصيل",
    "مصاريف إدارية",
    "أخرى"
]


# =====================================================
# DATABASE
# =====================================================

def db():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is missing")

    return psycopg2.connect(
        DATABASE_URL,
        sslmode="require",
        cursor_factory=RealDictCursor,
        connect_timeout=15
    )


def init_db():
    con = db()

    try:
        with con.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS products (
                    id SERIAL PRIMARY KEY,
                    name TEXT NOT NULL,
                    category TEXT NOT NULL,
                    price TEXT NOT NULL
                )
            """)

            cur.execute("""
                CREATE TABLE IF NOT EXISTS orders (
                    id SERIAL PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    username TEXT,
                    product TEXT NOT NULL,
                    status TEXT DEFAULT 'جديد',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            migrations = [
                "ALTER TABLE orders ADD COLUMN IF NOT EXISTS total_amount NUMERIC(12,2)",
                "ALTER TABLE orders ADD COLUMN IF NOT EXISTS amount_paid NUMERIC(12,2) DEFAULT 0",
                "ALTER TABLE orders ADD COLUMN IF NOT EXISTS payment_method TEXT",
                "ALTER TABLE orders ADD COLUMN IF NOT EXISTS payment_status TEXT DEFAULT 'غير مدفوع'",
                "ALTER TABLE orders ADD COLUMN IF NOT EXISTS payment_reference TEXT",
                "ALTER TABLE orders ADD COLUMN IF NOT EXISTS payment_updated_at TIMESTAMP"
            ]

            for sql in migrations:
                cur.execute(sql)

            cur.execute("""
                UPDATE orders SET amount_paid=0
                WHERE amount_paid IS NULL
            """)

            cur.execute("""
                UPDATE orders SET payment_status='غير مدفوع'
                WHERE payment_status IS NULL
            """)

            cur.execute("""
                CREATE TABLE IF NOT EXISTS expenses (
                    id SERIAL PRIMARY KEY,
                    title TEXT NOT NULL,
                    category TEXT NOT NULL,
                    amount NUMERIC(12,2) NOT NULL CHECK(amount > 0),
                    description TEXT,
                    expense_date DATE NOT NULL DEFAULT CURRENT_DATE,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            cur.execute("""
                CREATE TABLE IF NOT EXISTS payment_transactions (
                    id SERIAL PRIMARY KEY,
                    order_id INTEGER NOT NULL
                        REFERENCES orders(id) ON DELETE CASCADE,
                    amount NUMERIC(12,2) NOT NULL,
                    payment_method TEXT,
                    payment_reference TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # Digital deliveries
            cur.execute("""
                CREATE TABLE IF NOT EXISTS deliveries (
                    id SERIAL PRIMARY KEY,
                    order_id INTEGER NOT NULL UNIQUE
                        REFERENCES orders(id) ON DELETE CASCADE,
                    user_id TEXT NOT NULL,
                    delivery_content TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'جاهز',
                    sent_at TIMESTAMP,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            # Customer subscriptions
            cur.execute("""
                CREATE TABLE IF NOT EXISTS subscriptions (
                    id SERIAL PRIMARY KEY,
                    order_id INTEGER NOT NULL
                        REFERENCES orders(id) ON DELETE CASCADE,
                    user_id TEXT NOT NULL,
                    product TEXT NOT NULL,
                    start_date DATE NOT NULL,
                    end_date DATE NOT NULL,
                    status TEXT NOT NULL DEFAULT 'نشط',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    CHECK(end_date >= start_date)
                )
            """)

            # Prevent duplicate reminder messages
            cur.execute("""
                CREATE TABLE IF NOT EXISTS subscription_notifications (
                    id SERIAL PRIMARY KEY,
                    subscription_id INTEGER NOT NULL
                        REFERENCES subscriptions(id) ON DELETE CASCADE,
                    reminder_type TEXT NOT NULL,
                    sent_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(subscription_id, reminder_type)
                )
            """)

            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_expenses_date
                ON expenses(expense_date)
            """)

            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_transactions_date
                ON payment_transactions(created_at)
            """)

            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_orders_user_id
                ON orders(user_id)
            """)

            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_subscriptions_end
                ON subscriptions(end_date)
            """)

        con.commit()

    except Exception:
        con.rollback()
        raise

    finally:
        con.close()


def money(value):
    try:
        result = Decimal(str(value).replace(",", ".").strip())

        if not result.is_finite() or result < 0:
            raise ValueError

        return result.quantize(Decimal("0.01"))

    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("المبلغ غير صحيح")


def payment_state(total, paid):
    if total is None:
        return "غير محدد"
    if paid <= 0:
        return "غير مدفوع"
    if paid >= total:
        return "مدفوع بالكامل"
    return "دفع جزئي"


def admin_required():
    return bool(session.get("gds_admin"))


def parse_date(value):
    try:
        return date.fromisoformat(value)
    except (ValueError, TypeError):
        raise ValueError("التاريخ غير صحيح")


# =====================================================
# TELEGRAM
# =====================================================

def send(chat_id, message, keyboard=None):
    if not BOT_TOKEN:
        app.logger.error("BOT_TOKEN is missing")
        return False

    data = {
        "chat_id": str(chat_id),
        "text": str(message)
    }

    if keyboard:
        data["reply_markup"] = keyboard

    try:
        response = requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
            json=data,
            timeout=20
        )
        response.raise_for_status()
        result = response.json()
        return bool(result.get("ok"))

    except requests.RequestException:
        app.logger.exception("Telegram send failed")
        return False


def is_admin(chat_id):
    return bool(ADMIN_CHAT_ID) and str(chat_id) == ADMIN_CHAT_ID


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
        [{
            "text": category,
            "callback_data": f"cat:{i}"
        }]
        for i, category in enumerate(CATEGORIES)
    ]

    send(chat_id, "اختر القسم:", {"inline_keyboard": buttons})


def show_products(chat_id, category):
    con = db()

    try:
        with con.cursor() as cur:
            cur.execute("""
                SELECT id, name, price
                FROM products
                WHERE category=%s
                ORDER BY id
            """, (category,))
            products = cur.fetchall()
    finally:
        con.close()

    if not products:
        send(chat_id, "لا توجد منتجات في هذا القسم حالياً.")
        return

    buttons = [
        [{
            "text": f"{p['name']} - {p['price']} DZD",
            "callback_data": f"prod:{p['id']}"
        }]
        for p in products
    ]

    send(chat_id, f"منتجات قسم {category}:", {
        "inline_keyboard": buttons
    })


def show_product(chat_id, product_id):
    con = db()

    try:
        with con.cursor() as cur:
            cur.execute(
                "SELECT * FROM products WHERE id=%s",
                (product_id,)
            )
            product = cur.fetchone()
    finally:
        con.close()

    if not product:
        send(chat_id, "المنتج غير موجود.")
        return

    send(
        chat_id,
        f"🛍️ {product['name']}\n"
        f"📂 القسم: {product['category']}\n"
        f"💰 السعر: {product['price']} DZD",
        {
            "inline_keyboard": [[{
                "text": "✅ اطلب الآن",
                "callback_data": f"order:{product_id}"
            }]]
        }
    )


def create_order(chat_id, username, product_id):
    con = db()

    try:
        with con.cursor() as cur:
            cur.execute(
                "SELECT name, price FROM products WHERE id=%s",
                (product_id,)
            )
            product = cur.fetchone()

            if not product:
                send(chat_id, "المنتج غير موجود.")
                return

            total = money(product["price"])

            cur.execute("""
                INSERT INTO orders(
                    user_id, username, product,
                    total_amount, amount_paid, payment_status
                )
                VALUES (%s, %s, %s, %s, 0, 'غير مدفوع')
                RETURNING id
            """, (
                str(chat_id),
                username,
                product["name"],
                total
            ))

            order_id = cur.fetchone()["id"]

        con.commit()

    except Exception:
        con.rollback()
        app.logger.exception("Order creation failed")
        send(chat_id, "تعذر تسجيل الطلب حالياً.")
        return

    finally:
        con.close()

    send(
        chat_id,
        f"✅ تم تسجيل طلبك رقم {order_id}.\n"
        f"المنتج: {product['name']}\n"
        f"المبلغ: {total} DZD\n"
        "حالة الدفع: غير مدفوع.\n"
        "سنتواصل معك قريباً."
    )

    if ADMIN_CHAT_ID:
        send(
            ADMIN_CHAT_ID,
            f"📦 طلب جديد رقم {order_id}\n"
            f"الزبون: @{username or 'بدون اسم'}\n"
            f"المنتج: {product['name']}\n"
            f"المبلغ: {total} DZD\n"
            f"Telegram ID: {chat_id}"
        )


# =====================================================
# TELEGRAM ADMIN COMMANDS
# =====================================================

def admin_help(chat_id):
    send(
        chat_id,
        "👨‍💼 إدارة Global Digital Shop\n\n"
        "/add الاسم | القسم | السعر\n"
        "/price رقم_المنتج السعر\n"
        "/delete رقم_المنتج\n"
        "/products\n"
        "/orders\n"
        "/done رقم_الطلب\n"
        "/reject رقم_الطلب"
    )


def handle_admin(chat_id, message):
    con = db()

    try:
        with con.cursor() as cur:

            if message == "/admin":
                admin_help(chat_id)

            elif message.startswith("/add "):
                try:
                    name, category, price = [
                        x.strip() for x in message[5:].split("|", 2)
                    ]
                    price = money(price)

                    if not name or category not in CATEGORIES:
                        send(chat_id, "تحقق من اسم المنتج والقسم والسعر.")
                    else:
                        cur.execute("""
                            INSERT INTO products(name, category, price)
                            VALUES (%s, %s, %s)
                        """, (name, category, str(price)))
                        con.commit()
                        send(chat_id, "✅ تمت إضافة المنتج بنجاح.")

                except (ValueError, IndexError):
                    send(chat_id, "الصيغة: /add الاسم | القسم | السعر")

            elif message.startswith("/price "):
                try:
                    product_id, price = message[7:].split(maxsplit=1)
                    price = money(price)

                    cur.execute(
                        "UPDATE products SET price=%s WHERE id=%s",
                        (str(price), product_id)
                    )
                    con.commit()
                    send(
                        chat_id,
                        "✅ تم تحديث السعر."
                        if cur.rowcount else "المنتج غير موجود."
                    )
                except (ValueError, IndexError):
                    send(chat_id, "الصيغة: /price رقم_المنتج السعر")

            elif message.startswith("/delete "):
                try:
                    product_id = message.split(maxsplit=1)[1]
                    cur.execute(
                        "DELETE FROM products WHERE id=%s",
                        (product_id,)
                    )
                    con.commit()
                    send(
                        chat_id,
                        "✅ تم حذف المنتج."
                        if cur.rowcount else "المنتج غير موجود."
                    )
                except (ValueError, IndexError):
                    send(chat_id, "الصيغة: /delete رقم_المنتج")

            elif message == "/products":
                cur.execute("SELECT * FROM products ORDER BY id")
                products = cur.fetchall()
                result = "\n".join(
                    f"#{p['id']} - {p['name']} - {p['price']} DZD"
                    for p in products
                )
                send(chat_id, result or "لا توجد منتجات.")

            elif message == "/orders":
                cur.execute("""
                    SELECT * FROM orders ORDER BY id DESC LIMIT 30
                """)
                orders = cur.fetchall()
                result = "\n".join(
                    f"#{o['id']} - {o['product']} - {o['status']} - "
                    f"الدفع: {o['payment_status']}"
                    for o in orders
                )
                send(chat_id, result or "لا توجد طلبات.")

            elif message.startswith("/done ") or message.startswith("/reject "):
                command, order_id = message.split(maxsplit=1)
                status = "مكتمل" if command == "/done" else "مرفوض"

                cur.execute("""
                    UPDATE orders SET status=%s
                    WHERE id=%s RETURNING user_id
                """, (status, order_id))

                order = cur.fetchone()
                con.commit()

                if order:
                    send(
                        order["user_id"],
                        f"تم تحديث طلبك رقم {order_id}: {status}"
                    )
                    send(chat_id, f"✅ تم تحديث الطلب إلى: {status}")
                else:
                    send(chat_id, "رقم الطلب غير موجود.")

            else:
                admin_help(chat_id)

    except Exception:
        con.rollback()
        app.logger.exception("Admin command failed")
        send(chat_id, "حدث خطأ أثناء تنفيذ الأمر.")

    finally:
        con.close()


# =====================================================
# HEALTH
# =====================================================

@app.route("/health")
def health():
    try:
        con = db()
        con.close()
        return jsonify({
            "status": "running",
            "database": "connected",
            "store": "Global Digital Shop"
        })
    except Exception:
        app.logger.exception("Health check failed")
        return jsonify({
            "status": "error",
            "database": "disconnected"
        }), 503


# =====================================================
# TELEGRAM WEBHOOK
# =====================================================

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
        query = update["callback_query"]
        chat_id = query["message"]["chat"]["id"]
        data = query["data"]
        username = query.get("from", {}).get("username", "")

        try:
            if BOT_TOKEN:
                requests.post(
                    f"https://api.telegram.org/bot{BOT_TOKEN}/answerCallbackQuery",
                    json={"callback_query_id": query["id"]},
                    timeout=10
                )

            if data.startswith("cat:"):
                index = int(data.split(":")[1])
                if 0 <= index < len(CATEGORIES):
                    show_products(chat_id, CATEGORIES[index])

            elif data.startswith("prod:"):
                show_product(chat_id, int(data.split(":")[1]))

            elif data.startswith("order:"):
                create_order(
                    chat_id,
                    username,
                    int(data.split(":")[1])
                )

        except Exception:
            app.logger.exception("Callback processing failed")

        return jsonify({"ok": True})

    message = update.get("message", {})

    if not message:
        return jsonify({"ok": True})

    chat_id = message["chat"]["id"]
    text = message.get("text", "").strip()

    try:
        if is_admin(chat_id) and text.startswith("/"):
            handle_admin(chat_id, text)

        elif text == "/start":
            send(
                chat_id,
                "مرحباً بك في Global Digital Shop 🌐\n"
                "متجرك للخدمات والمنتجات الرقمية.",
                main_menu()
            )

        elif text == "🛍️ المنتجات":
            show_categories(chat_id)

        elif text == "📦 طلباتي":
            con = db()
            try:
                with con.cursor() as cur:
                    cur.execute("""
                        SELECT * FROM orders
                        WHERE user_id=%s
                        ORDER BY id DESC
                    """, (str(chat_id),))
                    orders = cur.fetchall()
            finally:
                con.close()

            result = "\n".join(
                f"طلب #{o['id']} - {o['product']} - {o['status']}\n"
                f"المبلغ: {o['total_amount'] if o['total_amount'] is not None else 'غير محدد'} DZD\n"
                f"المدفوع: {o['amount_paid'] or 0} DZD\n"
                f"الدفع: {o['payment_status']}"
                for o in orders
            )
            send(chat_id, result or "ليس لديك طلبات حالياً.")

        elif text == "🌐 اللغة":
            send(chat_id, "اللغة العربية متاحة حالياً.")

        elif text == "📞 التواصل":
            send(chat_id, "للتواصل مع الإدارة، أرسل رسالتك هنا.")

        else:
            send(chat_id, "استخدم أزرار القائمة للمتابعة.", main_menu())

    except Exception:
        app.logger.exception("Message processing failed")
        send(chat_id, "حدث خطأ مؤقت. حاول مرة أخرى.")

    return jsonify({"ok": True})


# =====================================================
# ADMIN LOGIN
# =====================================================

@app.route("/admin/login", methods=["GET", "POST"])
def web_admin_login():

    if request.method == "POST":
        password = os.getenv("ADMIN_PASSWORD", "")

        if password and secrets.compare_digest(
            request.form.get("password", ""),
            password
        ):
            session["gds_admin"] = True
            return redirect("/admin")

        return "كلمة المرور غير صحيحة", 401

    return """
    <!DOCTYPE html>
    <html lang="ar" dir="rtl">
    <head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>GDS Admin Login</title>
    <style>
    body{margin:0;background:#101e36;font-family:Arial;display:grid;place-items:center;min-height:100vh}
    .login{background:white;padding:35px;border-radius:16px;width:85%;max-width:360px;text-align:center}
    h2{color:#142743}
    input,button{width:100%;padding:13px;margin-top:14px;border-radius:8px;box-sizing:border-box}
    input{border:1px solid #ddd}
    button{border:0;background:#bd9140;color:white;font-weight:bold;cursor:pointer}
    </style>
    </head>
    <body>
    <div class="login">
      <h2>GLOBAL DIGITAL SHOP</h2>
      <h3>تسجيل دخول الإدارة</h3>
      <form method="post">
        <input type="password" name="password" placeholder="كلمة المرور" required>
        <button type="submit">دخول</button>
      </form>
    </div>
    </body>
    </html>
    """


@app.route("/admin/logout")
def web_admin_logout():
    session.clear()
    return redirect("/admin/login")


# =====================================================
# DASHBOARD HTML
# =====================================================

DASHBOARD_HTML = """
<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Global Digital Shop Admin</title>
<style>
*{box-sizing:border-box}
body{margin:0;font-family:Arial;background:#f4f6fa;color:#26334a}
.layout{display:flex;min-height:100vh}
.sidebar{width:230px;background:#101e36;color:white;padding:22px;flex-shrink:0}
.brand{font-size:21px;font-weight:bold;color:#e5bd68;margin-bottom:25px}
.brand small{display:block;color:#aab5c8;font-size:11px;margin-top:7px}
.nav a{display:block;color:#dce4f2;text-decoration:none;padding:12px;margin:6px 0;border-radius:8px}
.nav a:hover{background:#243957;color:#f0c875}
.main{flex:1;min-width:0;padding:22px}
.topbar{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:22px}
h1{font-size:24px;color:#142743}
h2{font-size:19px;color:#142743;margin-top:0}
.sub,.muted{color:#7d899b;font-size:13px}
.logout{background:#142743;color:white;padding:10px 14px;border-radius:8px;text-decoration:none}
.stats{display:grid;grid-template-columns:repeat(4,minmax(130px,1fr));gap:12px;margin-bottom:20px}
.stat,.card{background:white;border:1px solid #e8edf4;border-radius:13px;padding:18px;box-shadow:0 4px 16px #1427430a}
.stat span{color:#778398;font-size:13px}
.stat strong{display:block;font-size:25px;color:#bd9140;margin-top:10px}
.card{margin-bottom:18px}
.formrow{display:flex;gap:9px;flex-wrap:wrap}
input,select{padding:11px;border:1px solid #dce2eb;border-radius:8px;background:white;min-width:120px;max-width:100%;font-size:14px}
input{flex:1}
button{border:0;border-radius:8px;padding:11px 15px;background:#142743;color:white;cursor:pointer;font-weight:bold}
button:hover{background:#bd9140}
.gold{background:#bd9140}
.danger{background:#a83e43}
.product,.order{border:1px solid #edf0f5;border-radius:11px;padding:14px;margin:11px 0;overflow-wrap:anywhere}
.product form,.order form{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.product .deleteform{margin-top:8px}
.payment{background:#f7f8fb;padding:13px;border-radius:9px;margin-top:12px}
.payment-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
.invoice-link{display:inline-block;background:#bd9140;color:white;padding:9px 12px;border-radius:7px;text-decoration:none;margin-top:10px}
.badge{display:inline-block;padding:5px 9px;background:#edf0f5;border-radius:20px;font-size:12px}
.empty{color:#7d899b;padding:14px}
@media(max-width:850px){.stats{grid-template-columns:repeat(2,minmax(130px,1fr))}}
@media(max-width:700px){
.layout{display:block}.sidebar{width:100%;padding:15px}
.brand{margin-bottom:10px}.nav{display:flex;gap:5px;overflow-x:auto}
.nav a{white-space:nowrap;padding:10px}
.main{padding:13px}.stats{grid-template-columns:1fr 1fr}
.product form,.order form{display:block}
input,select,button{width:100%;margin:5px 0}
.payment-grid{grid-template-columns:1fr}
}
</style>
</head>
<body>
<div class="layout">
<aside class="sidebar">
<div class="brand">GDS<small>GLOBAL DIGITAL SHOP</small></div>
<nav class="nav">
<a href="#dashboard">لوحة المعلومات</a>
<a href="#add-product">إضافة منتج</a>
<a href="#products">المنتجات</a>
<a href="#orders">الطلبات والمدفوعات</a>
<a href="/admin/customers">إدارة الزبائن</a>
<a href="/admin/finance">الإدارة المالية</a>
<a href="/admin/expenses">إدارة المصاريف</a>
<a href="/admin/deliveries">التسليم الرقمي</a>
<a href="/admin/subscriptions">الاشتراكات</a>
</nav>
</aside>
<main class="main">
<div class="topbar">
<div><h1>لوحة إدارة المتجر</h1><div class="sub">Global Digital Shop — Enterprise</div></div>
<a class="logout" href="/admin/logout">تسجيل الخروج</a>
</div>

<section id="dashboard">
<div class="stats">
<div class="stat"><span>إجمالي المنتجات</span><strong>{{pc}}</strong></div>
<div class="stat"><span>إجمالي الطلبات</span><strong>{{oc}}</strong></div>
<div class="stat"><span>الطلبات المدفوعة بالكامل</span><strong>{{paid_count}}</strong></div>
<div class="stat"><span>المبالغ المستلمة (DZD)</span><strong>{{collected}}</strong></div>
</div>
</section>

<section id="add-product" class="card">
<h2>إضافة منتج جديد</h2>
<form method="post" class="formrow">
<input type="hidden" name="action" value="add">
<input name="name" placeholder="اسم المنتج" required>
<select name="category">
{% for c in categories %}<option value="{{c}}">{{c}}</option>{% endfor %}
</select>
<input name="price" type="number" min="0" step="0.01" placeholder="السعر بالدينار" required>
<button class="gold" type="submit">إضافة المنتج</button>
</form>
</section>

<section id="products" class="card">
<h2>إدارة المنتجات</h2>
{% for p in products %}
<div class="product">
<div class="muted">#{{p.id}}</div>
<form method="post">
<input type="hidden" name="action" value="edit">
<input type="hidden" name="id" value="{{p.id}}">
<input name="name" value="{{p.name}}" required>
<select name="category">
{% for c in categories %}
<option value="{{c}}" {% if c==p.category %}selected{% endif %}>{{c}}</option>
{% endfor %}
</select>
<input name="price" type="number" min="0" step="0.01" value="{{p.price}}" required>
<button type="submit">حفظ التعديل</button>
</form>
<form method="post" class="deleteform" onsubmit="return confirm('هل تريد حذف المنتج؟')">
<input type="hidden" name="action" value="delete">
<input type="hidden" name="id" value="{{p.id}}">
<button class="danger" type="submit">حذف المنتج</button>
</form>
</div>
{% else %}<div class="empty">لا توجد منتجات حالياً.</div>{% endfor %}
</section>

<section id="orders" class="card">
<h2>الطلبات وإدارة المدفوعات</h2>
{% for o in orders %}
<div class="order">
<strong>#{{o.id}} — {{o.product}}</strong>
<p>الزبون: {{o.username or 'بدون اسم'}}</p>
<p>Telegram ID: {{o.user_id}}</p>
<p>حالة الطلب: <span class="badge">{{o.status}}</span></p>

<form method="post">
<input type="hidden" name="action" value="status">
<input type="hidden" name="id" value="{{o.id}}">
<select name="status">
{% for s in ['جديد','قيد المعالجة','مكتمل','مرفوض'] %}
<option value="{{s}}" {% if o.status==s %}selected{% endif %}>{{s}}</option>
{% endfor %}
</select>
<button type="submit">تحديث حالة الطلب</button>
</form>

<div class="payment">
<h3>بيانات الدفع</h3>
<p>الإجمالي: <strong>{{o.total_amount if o.total_amount is not none else 'غير محدد'}}</strong> DZD</p>
<p>المدفوع: <strong>{{o.amount_paid or 0}}</strong> DZD</p>
<p>حالة الدفع: <span class="badge">{{o.payment_status or 'غير مدفوع'}}</span></p>
<p>طريقة الدفع: {{o.payment_method or 'غير محددة'}}</p>

<form method="post">
<input type="hidden" name="action" value="payment">
<input type="hidden" name="id" value="{{o.id}}">
<div class="payment-grid">
<div><label>المبلغ الإجمالي</label>
<input name="total_amount" type="number" min="0" step="0.01" value="{{o.total_amount if o.total_amount is not none else ''}}" required></div>
<div><label>المبلغ المدفوع</label>
<input name="amount_paid" type="number" min="0" step="0.01" value="{{o.amount_paid or 0}}" required></div>
<div><label>طريقة الدفع</label>
<select name="payment_method" required>
<option value="">اختر طريقة الدفع</option>
{% for m in ['BaridiMob','CCP','تحويل بنكي','بطاقة بنكية','PayPal','Wise','نقداً','أخرى'] %}
<option value="{{m}}" {% if o.payment_method==m %}selected{% endif %}>{{m}}</option>
{% endfor %}
</select></div>
<div><label>مرجع الدفع</label>
<input name="payment_reference" value="{{o.payment_reference or ''}}"></div>
</div>
<button class="gold" type="submit">حفظ بيانات الدفع</button>
</form>
<a class="invoice-link" href="/admin/invoices/{{o.id}}" target="_blank">عرض الفاتورة / طباعتها</a>
<a class="invoice-link" href="/admin/deliveries">إدارة التسليم</a>
</div>
</div>
{% else %}<div class="empty">لا توجد طلبات حالياً.</div>{% endfor %}
</section>
</main>
</div>
</body>
</html>
"""


# =====================================================
# ADMIN DASHBOARD
# =====================================================

@app.route("/admin", methods=["GET", "POST"])
def web_admin():

    if not admin_required():
        return redirect("/admin/login")

    con = db()

    try:
        with con.cursor() as cur:

            if request.method == "POST":
                action = request.form.get("action")

                if action == "add":
                    name = request.form.get("name", "").strip()
                    category = request.form.get("category", "")
                    price = money(request.form.get("price", ""))

                    if not name or category not in CATEGORIES:
                        return "تحقق من بيانات المنتج", 400

                    cur.execute("""
                        INSERT INTO products(name, category, price)
                        VALUES (%s, %s, %s)
                    """, (name, category, str(price)))

                elif action == "edit":
                    name = request.form.get("name", "").strip()
                    category = request.form.get("category", "")
                    price = money(request.form.get("price", ""))

                    if not name or category not in CATEGORIES:
                        return "تحقق من بيانات المنتج", 400

                    cur.execute("""
                        UPDATE products SET name=%s, category=%s, price=%s
                        WHERE id=%s
                    """, (name, category, str(price), request.form.get("id")))

                elif action == "delete":
                    cur.execute(
                        "DELETE FROM products WHERE id=%s",
                        (request.form.get("id"),)
                    )

                elif action == "status":
                    allowed = ["جديد", "قيد المعالجة", "مكتمل", "مرفوض"]
                    status = request.form.get("status")

                    if status not in allowed:
                        return "حالة الطلب غير صحيحة", 400

                    cur.execute("""
                        UPDATE orders SET status=%s WHERE id=%s
                    """, (status, request.form.get("id")))

                elif action == "payment":
                    total = money(request.form.get("total_amount", ""))
                    paid = money(request.form.get("amount_paid", ""))
                    method = request.form.get("payment_method", "").strip()
                    reference = request.form.get("payment_reference", "").strip()
                    order_id = request.form.get("id")

                    if paid > total:
                        return "المبلغ المدفوع لا يمكن أن يتجاوز الإجمالي.", 400

                    if not method:
                        return "يرجى تحديد طريقة الدفع.", 400

                    cur.execute("""
                        SELECT amount_paid FROM orders
                        WHERE id=%s FOR UPDATE
                    """, (order_id,))
                    old_order = cur.fetchone()

                    if not old_order:
                        return "الطلب غير موجود.", 404

                    old_paid = old_order["amount_paid"] or Decimal("0")
                    difference = paid - old_paid

                    cur.execute("""
                        UPDATE orders
                        SET total_amount=%s,
                            amount_paid=%s,
                            payment_method=%s,
                            payment_reference=%s,
                            payment_status=%s,
                            payment_updated_at=CURRENT_TIMESTAMP
                        WHERE id=%s
                    """, (
                        total, paid, method, reference or None,
                        payment_state(total, paid), order_id
                    ))

                    if difference != 0:
                        cur.execute("""
                            INSERT INTO payment_transactions(
                                order_id, amount, payment_method,
                                payment_reference
                            ) VALUES (%s, %s, %s, %s)
                        """, (order_id, difference, method, reference or None))

                con.commit()
                return redirect("/admin")

            cur.execute("SELECT * FROM products ORDER BY id DESC")
            products = cur.fetchall()

            cur.execute("""
                SELECT * FROM orders ORDER BY id DESC LIMIT 100
            """)
            orders = cur.fetchall()

            cur.execute("SELECT COUNT(*) AS total FROM products")
            product_count = cur.fetchone()["total"]

            cur.execute("SELECT COUNT(*) AS total FROM orders")
            order_count = cur.fetchone()["total"]

            cur.execute("""
                SELECT COALESCE(SUM(amount_paid),0) AS collected
                FROM orders
            """)
            collected = cur.fetchone()["collected"]

            cur.execute("""
                SELECT COUNT(*) AS total FROM orders
                WHERE payment_status='مدفوع بالكامل'
            """)
            paid_count = cur.fetchone()["total"]

        return render_template_string(
            DASHBOARD_HTML,
            products=products,
            orders=orders,
            categories=CATEGORIES,
            pc=product_count,
            oc=order_count,
            collected=collected,
            paid_count=paid_count
        )

    except ValueError as e:
        con.rollback()
        return str(e), 400

    except Exception:
        con.rollback()
        app.logger.exception("Admin dashboard error")
        return "حدث خطأ في لوحة الإدارة.", 500

    finally:
        con.close()


# =====================================================
# INVOICE
# =====================================================

@app.route("/admin/invoices/<int:order_id>")
def admin_invoice(order_id):

    if not admin_required():
        return redirect("/admin/login")

    con = db()

    try:
        with con.cursor() as cur:
            cur.execute("SELECT * FROM orders WHERE id=%s", (order_id,))
            order = cur.fetchone()

        if not order:
            abort(404)

        total = order["total_amount"]
        paid = order["amount_paid"] or Decimal("0")
        remaining = total - paid if total is not None else None

        return render_template_string("""
        <!DOCTYPE html>
        <html lang="ar" dir="rtl">
        <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <title>فاتورة GDS</title>
        <style>
        body{font-family:Arial;background:#f1f3f7;padding:20px;color:#24334b}
        .invoice{max-width:720px;margin:auto;background:white;padding:30px;border-radius:14px}
        h1{color:#142743}.gold{color:#bd9140}
        table{width:100%;border-collapse:collapse;margin-top:25px}
        td,th{padding:13px;border-bottom:1px solid #ddd;text-align:right}
        button{padding:12px 20px;background:#142743;color:white;border:0;border-radius:8px}
        @media print{body{background:white;padding:0}.no-print{display:none}}
        </style>
        </head>
        <body><div class="invoice">
        <h1>GLOBAL DIGITAL SHOP</h1>
        <h2 class="gold">فاتورة / INVOICE</h2>
        <p>رقم الفاتورة: GDS-{{o.id}}</p>
        <p>تاريخ الطلب: {{o.created_at}}</p>
        <hr>
        <p>اسم المستخدم: {{o.username or 'بدون اسم مستخدم'}}</p>
        <p>Telegram ID: {{o.user_id}}</p>
        <table>
        <tr><th>المنتج</th><th>المبلغ</th></tr>
        <tr><td>{{o.product}}</td><td>{{total if total is not none else 'غير محدد'}} DZD</td></tr>
        </table>
        <h3>تفاصيل الدفع</h3>
        <p>الإجمالي: {{total if total is not none else 'غير محدد'}} DZD</p>
        <p>المدفوع: {{paid}} DZD</p>
        <p>المتبقي: {{remaining if remaining is not none else 'غير محدد'}} DZD</p>
        <p>طريقة الدفع: {{o.payment_method or 'غير محددة'}}</p>
        <p>مرجع الدفع: {{o.payment_reference or 'غير متوفر'}}</p>
        <p>حالة الدفع: {{o.payment_status or 'غير مدفوع'}}</p>
        <p>حالة الطلب: {{o.status}}</p>
        <hr><p>شكراً لثقتكم بنا.</p>
        <div class="no-print">
        <button onclick="window.print()">طباعة / حفظ PDF</button>
        <button onclick="window.close()">إغلاق</button>
        </div>
        </div></body></html>
        """, o=order, total=total, paid=paid, remaining=remaining)

    finally:
        con.close()


# =====================================================
# CUSTOMER MANAGEMENT
# =====================================================

@app.route("/admin/customers")
def admin_customers():

    if not admin_required():
        return redirect("/admin/login")

    search_text = request.args.get("search", "").strip()
    con = db()

    try:
        with con.cursor() as cur:
            if search_text:
                pattern = f"%{search_text}%"
                cur.execute("""
                    SELECT user_id,
                        (ARRAY_AGG(username ORDER BY created_at DESC))[1] AS username,
                        COUNT(*) AS total_orders,
                        COUNT(*) FILTER (WHERE status='مكتمل') AS completed_orders,
                        MAX(created_at) AS last_order
                    FROM orders
                    WHERE COALESCE(username,'') ILIKE %s OR user_id ILIKE %s
                    GROUP BY user_id
                    ORDER BY MAX(created_at) DESC NULLS LAST
                """, (pattern, pattern))
            else:
                cur.execute("""
                    SELECT user_id,
                        (ARRAY_AGG(username ORDER BY created_at DESC))[1] AS username,
                        COUNT(*) AS total_orders,
                        COUNT(*) FILTER (WHERE status='مكتمل') AS completed_orders,
                        MAX(created_at) AS last_order
                    FROM orders
                    GROUP BY user_id
                    ORDER BY MAX(created_at) DESC NULLS LAST
                """)

            customers = cur.fetchall()

        return render_template_string("""
        <!DOCTYPE html><html lang="ar" dir="rtl"><head>
        <meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1">
        <title>إدارة الزبائن</title>
        <style>
        body{background:#101827;color:white;font-family:Arial;padding:20px;margin:0}
        .container{max-width:900px;margin:auto}
        .card{background:#1d293b;padding:18px;margin:12px 0;border-radius:12px;overflow-wrap:anywhere}
        h2{color:#f5c451}a{color:#f5c451;text-decoration:none}
        .btn{display:inline-block;background:#d6a83e;color:#111;padding:10px 14px;border-radius:7px;margin-top:8px}
        input{padding:12px;border-radius:8px;border:0;max-width:100%}
        button{padding:12px;border:0;border-radius:8px;background:#d6a83e}
        </style></head><body><div class="container">
        <h2>إدارة الزبائن</h2>
        <p>عدد النتائج: {{customers|length}}</p>
        <form method="get">
        <input name="search" value="{{search_text}}" placeholder="ابحث باسم الزبون أو Telegram ID">
        <button>بحث</button><a href="/admin/customers">إلغاء البحث</a>
        </form>
        {% for c in customers %}
        <div class="card">
        <h3>{{c.username or 'بدون اسم مستخدم'}}</h3>
        <p>Telegram ID: {{c.user_id}}</p>
        <p>إجمالي الطلبات: {{c.total_orders}}</p>
        <p>الطلبات المكتملة: {{c.completed_orders}}</p>
        <p>آخر طلب: {{c.last_order or 'غير متوفر'}}</p>
        <a class="btn" href="/admin/customers/{{c.user_id}}">سجل المشتريات</a>
        </div>
        {% else %}<div class="card">لا يوجد زبائن.</div>{% endfor %}
        <p><a href="/admin">العودة إلى لوحة الإدارة</a></p>
        </div></body></html>
        """, customers=customers, search_text=search_text)

    finally:
        con.close()


@app.route("/admin/customers/<user_id>")
def admin_customer_details(user_id):

    if not admin_required():
        return redirect("/admin/login")

    con = db()

    try:
        with con.cursor() as cur:
            cur.execute("""
                SELECT
                    (ARRAY_AGG(username ORDER BY created_at DESC))[1] AS username,
                    COUNT(*) AS total_orders,
                    COUNT(*) FILTER (WHERE status='مكتمل') AS completed_orders
                FROM orders WHERE user_id=%s GROUP BY user_id
            """, (user_id,))
            customer = cur.fetchone()

            if not customer:
                return "الزبون غير موجود", 404

            cur.execute("""
                SELECT * FROM orders WHERE user_id=%s
                ORDER BY created_at DESC NULLS LAST, id DESC
            """, (user_id,))
            orders = cur.fetchall()

        return render_template_string("""
        <!DOCTYPE html><html lang="ar" dir="rtl"><head>
        <meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1">
        <title>سجل مشتريات الزبون</title>
        <style>
        body{background:#101827;color:white;font-family:Arial;padding:20px}
        .container{max-width:800px;margin:auto}
        .card{background:#1d293b;padding:17px;margin:12px 0;border-radius:12px;overflow-wrap:anywhere}
        h2{color:#f5c451}a{color:#f5c451}
        </style></head><body><div class="container">
        <h2>سجل مشتريات الزبون</h2>
        <div class="card">
        <p>اسم المستخدم: {{customer.username or 'بدون اسم مستخدم'}}</p>
        <p>Telegram ID: {{user_id}}</p>
        <p>إجمالي الطلبات: {{customer.total_orders}}</p>
        <p>الطلبات المكتملة: {{customer.completed_orders}}</p>
        </div>
        <h3>الطلبات والمدفوعات</h3>
        {% for o in orders %}
        <div class="card">
        <p>رقم الطلب: {{o.id}}</p><p>المنتج: {{o.product}}</p>
        <p>حالة الطلب: {{o.status}}</p>
        <p>الإجمالي: {{o.total_amount if o.total_amount is not none else 'غير محدد'}} DZD</p>
        <p>المدفوع: {{o.amount_paid or 0}} DZD</p>
        <p>حالة الدفع: {{o.payment_status or 'غير مدفوع'}}</p>
        <a href="/admin/invoices/{{o.id}}">عرض الفاتورة</a>
        </div>
        {% else %}<p>لا توجد طلبات.</p>{% endfor %}
        <p><a href="/admin/customers">العودة إلى قائمة الزبائن</a></p>
        </div></body></html>
        """, customer=customer, orders=orders, user_id=user_id)

    finally:
        con.close()


# =====================================================
# DIGITAL DELIVERY
# =====================================================

@app.route("/admin/deliveries", methods=["GET", "POST"])
def admin_deliveries():

    if not admin_required():
        return redirect("/admin/login")

    con = db()

    try:
        with con.cursor() as cur:

            if request.method == "POST":
                action = request.form.get("action")
                order_id = request.form.get("order_id", "").strip()

                if action == "save":
                    content = request.form.get("delivery_content", "").strip()

                    if not content:
                        return "أدخل بيانات التسليم.", 400

                    cur.execute("""
                        SELECT id, user_id, product, total_amount,
                               amount_paid, payment_status
                        FROM orders WHERE id=%s
                    """, (order_id,))
                    order = cur.fetchone()

                    if not order:
                        return "الطلب غير موجود.", 404

                    total = order["total_amount"]
                    paid = order["amount_paid"] or Decimal("0")

                    if total is None or paid < total:
                        return "لا يمكن تجهيز التسليم قبل دفع كامل المبلغ.", 400

                    cur.execute("""
                        INSERT INTO deliveries(
                            order_id, user_id, delivery_content, status
                        )
                        VALUES (%s, %s, %s, 'جاهز')
                        ON CONFLICT(order_id)
                        DO UPDATE SET
                            delivery_content=EXCLUDED.delivery_content,
                            status='جاهز',
                            sent_at=NULL
                        RETURNING id
                    """, (
                        order_id, order["user_id"], content
                    ))

                    con.commit()
                    return redirect("/admin/deliveries")

                elif action == "send":
                    cur.execute("""
                        SELECT d.*, o.product, o.total_amount,
                               o.amount_paid, o.payment_status
                        FROM deliveries d
                        JOIN orders o ON o.id=d.order_id
                        WHERE d.order_id=%s
                        FOR UPDATE OF d
                    """, (order_id,))
                    delivery = cur.fetchone()

                    if not delivery:
                        return "بيانات التسليم غير موجودة.", 404

                    total = delivery["total_amount"]
                    paid = delivery["amount_paid"] or Decimal("0")

                    if total is None or paid < total:
                        return "الدفع غير مكتمل. تم منع التسليم.", 400

                    if delivery["status"] == "تم الإرسال":
                        return "تم إرسال هذا التسليم سابقاً.", 400

                    message = (
                        f"🎉 تم تجهيز طلبك رقم {delivery['order_id']}!\n"
                        f"المنتج: {delivery['product']}\n\n"
                        f"بيانات التسليم:\n{delivery['delivery_content']}\n\n"
                        "شكراً لثقتك في Global Digital Shop."
                    )

                    if not send(delivery["user_id"], message):
                        return "تعذر إرسال رسالة Telegram. تحقق من البوت.", 502

                    cur.execute("""
                        UPDATE deliveries
                        SET status='تم الإرسال', sent_at=CURRENT_TIMESTAMP
                        WHERE id=%s
                    """, (delivery["id"],))

                    con.commit()
                    return redirect("/admin/deliveries")

            cur.execute("""
                SELECT d.*, o.product, o.payment_status,
                       o.total_amount, o.amount_paid
                FROM deliveries d
                JOIN orders o ON o.id=d.order_id
                ORDER BY d.id DESC
            """)
            deliveries = cur.fetchall()

            cur.execute("""
                SELECT id, user_id, product, total_amount, amount_paid,
                       payment_status
                FROM orders
                WHERE COALESCE(total_amount,0) > 0
                  AND amount_paid >= total_amount
                ORDER BY id DESC
            """)
            paid_orders = cur.fetchall()

        return render_template_string("""
        <!DOCTYPE html><html lang="ar" dir="rtl"><head>
        <meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1">
        <title>التسليم الرقمي - GDS</title>
        <style>
        body{margin:0;background:#f3f5f9;font-family:Arial;color:#26334a}
        .container{max-width:1000px;margin:auto;padding:18px}
        .card{background:white;border:1px solid #e5eaf1;border-radius:12px;padding:18px;margin:14px 0;overflow-wrap:anywhere}
        h1,h2{color:#142743}a{color:#bd9140}
        input,select,textarea{width:100%;padding:12px;margin:7px 0;border:1px solid #dce2eb;border-radius:8px;box-sizing:border-box}
        button{padding:12px 17px;background:#142743;color:white;border:0;border-radius:8px;cursor:pointer}
        .gold{background:#bd9140}
        .status{display:inline-block;padding:6px 10px;background:#edf0f5;border-radius:20px}
        </style></head><body><div class="container">
        <h1>إدارة التسليم الرقمي</h1>
        <p><a href="/admin">لوحة الإدارة</a> | <a href="/admin/subscriptions">الاشتراكات</a></p>

        <div class="card">
        <h2>تجهيز تسليم جديد</h2>
        <p>يمكن تجهيز التسليم للطلبات المدفوعة بالكامل فقط.</p>
        <form method="post">
        <input type="hidden" name="action" value="save">
        <label>اختر الطلب المدفوع</label>
        <select name="order_id" required>
        <option value="">اختر الطلب</option>
        {% for o in paid_orders %}
        <option value="{{o.id}}">#{{o.id}} — {{o.product}} — {{o.user_id}}</option>
        {% endfor %}
        </select>
        <label>كود التفعيل أو رابط المنتج أو بيانات الوصول</label>
        <textarea name="delivery_content" rows="5" required placeholder="ضع بيانات التسليم هنا"></textarea>
        <button class="gold">حفظ بيانات التسليم</button>
        </form>
        </div>

        <h2>سجل عمليات التسليم</h2>
        {% for d in deliveries %}
        <div class="card">
        <h3>طلب #{{d.order_id}} — {{d.product}}</h3>
        <p>Telegram ID: {{d.user_id}}</p>
        <p>حالة الدفع: {{d.payment_status}}</p>
        <p>حالة التسليم: <span class="status">{{d.status}}</span></p>
        <p>تاريخ الإرسال: {{d.sent_at or 'لم يرسل بعد'}}</p>
        <details><summary>عرض بيانات التسليم</summary><p>{{d.delivery_content}}</p></details>
        {% if d.status != 'تم الإرسال' %}
        <form method="post" onsubmit="return confirm('هل تريد إرسال بيانات التسليم إلى الزبون؟')">
        <input type="hidden" name="action" value="send">
        <input type="hidden" name="order_id" value="{{d.order_id}}">
        <button class="gold">إرسال إلى Telegram</button>
        </form>
        {% endif %}
        </div>
        {% else %}<div class="card">لا توجد عمليات تسليم مسجلة.</div>{% endfor %}
        </div></body></html>
        """, deliveries=deliveries, paid_orders=paid_orders)

    except Exception:
        con.rollback()
        app.logger.exception("Delivery management error")
        return "حدث خطأ في إدارة التسليم.", 500

    finally:
        con.close()


# =====================================================
# SUBSCRIPTION MANAGEMENT
# =====================================================

@app.route("/admin/subscriptions", methods=["GET", "POST"])
def admin_subscriptions():

    if not admin_required():
        return redirect("/admin/login")

    con = db()

    try:
        with con.cursor() as cur:

            if request.method == "POST":
                action = request.form.get("action")

                if action == "create":
                    order_id = request.form.get("order_id", "").strip()
                    start = parse_date(request.form.get("start_date"))
                    days = int(request.form.get("duration_days", "0"))

                    if days < 1 or days > 3650:
                        return "مدة الاشتراك يجب أن تكون بين يوم واحد و3650 يوماً.", 400

                    end = start + timedelta(days=days - 1)

                    cur.execute("""
                        SELECT id, user_id, product, total_amount,
                               amount_paid, payment_status
                        FROM orders WHERE id=%s
                    """, (order_id,))
                    order = cur.fetchone()

                    if not order:
                        return "الطلب غير موجود.", 404

                    total = order["total_amount"]
                    paid = order["amount_paid"] or Decimal("0")

                    if total is None or paid < total:
                        return "لا يمكن إنشاء اشتراك لطلب غير مدفوع بالكامل.", 400

                    cur.execute("""
                        INSERT INTO subscriptions(
                            order_id, user_id, product,
                            start_date, end_date, status
                        )
                        VALUES (%s, %s, %s, %s, %s, %s)
                    """, (
                        order_id,
                        order["user_id"],
                        order["product"],
                        start,
                        end,
                        "قادم" if start > date.today() else
                        ("نشط" if end >= date.today() else "منتهي")
                    ))

                    con.commit()
                    return redirect("/admin/subscriptions")

                elif action == "extend":
                    subscription_id = request.form.get("subscription_id")
                    days = int(request.form.get("duration_days", "0"))

                    if days < 1 or days > 3650:
                        return "مدة التجديد غير صحيحة.", 400

                    cur.execute("""
                        UPDATE subscriptions
                        SET end_date = GREATEST(end_date, CURRENT_DATE) + %s,
                            status = CASE
                                WHEN start_date > CURRENT_DATE THEN 'قادم'
                                ELSE 'نشط'
                            END
                        WHERE id=%s
                    """, (days, subscription_id))

                    con.commit()
                    return redirect("/admin/subscriptions")

            cur.execute("""
                SELECT id, user_id, product, total_amount, amount_paid
                FROM orders
                WHERE total_amount IS NOT NULL
                  AND amount_paid >= total_amount
                ORDER BY id DESC
            """)
            paid_orders = cur.fetchall()

            cur.execute("""
                SELECT s.*, o.username
                FROM subscriptions s
                LEFT JOIN orders o ON o.id=s.order_id
                ORDER BY s.end_date DESC, s.id DESC
            """)
            subscriptions = cur.fetchall()

        today = date.today()
        for s in subscriptions:
            if s["start_date"] > today:
                s["display_status"] = "قادم"
            elif s["end_date"] < today:
                s["display_status"] = "منتهي"
            else:
                s["display_status"] = "نشط"

        return render_template_string("""
        <!DOCTYPE html><html lang="ar" dir="rtl"><head>
        <meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1">
        <title>إدارة الاشتراكات - GDS</title>
        <style>
        body{margin:0;background:#f3f5f9;font-family:Arial;color:#26334a}
        .container{max-width:1000px;margin:auto;padding:18px}
        .card{background:white;border:1px solid #e5eaf1;border-radius:12px;padding:18px;margin:14px 0;overflow-wrap:anywhere}
        h1,h2{color:#142743}a{color:#bd9140}
        input,select{width:100%;padding:12px;margin:7px 0;border:1px solid #dce2eb;border-radius:8px;box-sizing:border-box}
        button{padding:12px 17px;background:#142743;color:white;border:0;border-radius:8px;cursor:pointer}
        .gold{background:#bd9140}
        .status{display:inline-block;padding:6px 10px;background:#edf0f5;border-radius:20px}
        </style></head><body><div class="container">
        <h1>إدارة الاشتراكات</h1>
        <p><a href="/admin">لوحة الإدارة</a> | <a href="/admin/deliveries">التسليم الرقمي</a></p>

        <div class="card">
        <h2>إنشاء اشتراك جديد</h2>
        <p>يشترط أن يكون الطلب مدفوعاً بالكامل.</p>
        <form method="post">
        <input type="hidden" name="action" value="create">
        <label>الطلب</label>
        <select name="order_id" required>
        <option value="">اختر طلباً مدفوعاً</option>
        {% for o in paid_orders %}
        <option value="{{o.id}}">#{{o.id}} — {{o.product}} — {{o.user_id}}</option>
        {% endfor %}
        </select>
        <label>تاريخ بداية الاشتراك</label>
        <input type="date" name="start_date" value="{{today}}" required>
        <label>مدة الاشتراك بالأيام</label>
        <input type="number" name="duration_days" min="1" max="3650" value="30" required>
        <button class="gold">إنشاء الاشتراك</button>
        </form>
        </div>

        <h2>سجل الاشتراكات</h2>
        {% for s in subscriptions %}
        <div class="card">
        <h3>اشتراك #{{s.id}} — {{s.product}}</h3>
        <p>رقم الطلب: {{s.order_id}}</p>
        <p>الزبون: {{s.username or s.user_id}}</p>
        <p>Telegram ID: {{s.user_id}}</p>
        <p>البداية: {{s.start_date}}</p>
        <p>الانتهاء: {{s.end_date}}</p>
        <p>الحالة الحالية: <span class="status">{{s.display_status}}</span></p>
        <form method="post">
        <input type="hidden" name="action" value="extend">
        <input type="hidden" name="subscription_id" value="{{s.id}}">
        <label>تجديد الاشتراك بعدد الأيام</label>
        <input type="number" name="duration_days" min="1" max="3650" value="30" required>
        <button class="gold">تجديد الاشتراك</button>
        </form>
        </div>
        {% else %}<div class="card">لا توجد اشتراكات مسجلة.</div>{% endfor %}
        </div></body></html>
        """, subscriptions=subscriptions, paid_orders=paid_orders, today=today.isoformat())

    except ValueError as e:
        con.rollback()
        return str(e), 400

    except Exception:
        con.rollback()
        app.logger.exception("Subscription management error")
        return "حدث خطأ في إدارة الاشتراكات.", 500

    finally:
        con.close()


# =====================================================
# SUBSCRIPTION REMINDERS
# =====================================================

def process_subscription_reminders():
    con = db()
    sent_count = 0

    try:
        with con.cursor() as cur:
            cur.execute("""
                SELECT s.*, o.product
                FROM subscriptions s
                JOIN orders o ON o.id=s.order_id
                WHERE s.end_date >= CURRENT_DATE
                ORDER BY s.end_date
            """)
            subscriptions = cur.fetchall()

            for sub in subscriptions:
                remaining = (sub["end_date"] - date.today()).days

                if remaining == 7:
                    reminder_type = "7_days"
                    message = (
                        f"🔔 تذكير من Global Digital Shop\n"
                        f"اشتراكك في {sub['product']} سينتهي بعد 7 أيام.\n"
                        f"تاريخ الانتهاء: {sub['end_date']}\n"
                        "يمكنك التواصل معنا لتجديد الاشتراك."
                    )
                elif remaining == 1:
                    reminder_type = "1_day"
                    message = (
                        f"⚠️ تذكير مهم\n"
                        f"اشتراكك في {sub['product']} سينتهي غداً.\n"
                        f"تاريخ الانتهاء: {sub['end_date']}\n"
                        "تواصل معنا لتجديد الاشتراك."
                    )
                else:
                    continue

                cur.execute("""
                    SELECT id FROM subscription_notifications
                    WHERE subscription_id=%s AND reminder_type=%s
                """, (sub["id"], reminder_type))

                if cur.fetchone():
                    continue

                if send(sub["user_id"], message):
                    cur.execute("""
                        INSERT INTO subscription_notifications(
                            subscription_id, reminder_type
                        )
                        VALUES (%s, %s)
                        ON CONFLICT(subscription_id, reminder_type) DO NOTHING
                    """, (sub["id"], reminder_type))
                    sent_count += 1

            # Expiration notices
            cur.execute("""
                SELECT s.*, o.product
                FROM subscriptions s
                JOIN orders o ON o.id=s.order_id
                WHERE s.end_date < CURRENT_DATE
            """)
            expired = cur.fetchall()

            for sub in expired:
                reminder_type = "expired"

                cur.execute("""
                    SELECT id FROM subscription_notifications
                    WHERE subscription_id=%s AND reminder_type=%s
                """, (sub["id"], reminder_type))

                if cur.fetchone():
                    continue

                message = (
                    f"انتهى اشتراكك في {sub['product']}.\n"
                    f"تاريخ الانتهاء: {sub['end_date']}\n"
                    "يسعدنا مساعدتك في تجديد الاشتراك."
                )

                if send(sub["user_id"], message):
                    cur.execute("""
                        INSERT INTO subscription_notifications(
                            subscription_id, reminder_type
                        )
                        VALUES (%s, %s)
                        ON CONFLICT(subscription_id, reminder_type) DO NOTHING
                    """, (sub["id"], reminder_type))
                    sent_count += 1

        con.commit()
        return sent_count

    except Exception:
        con.rollback()
        app.logger.exception("Subscription reminder processing failed")
        raise

    finally:
        con.close()


@app.route("/admin/run-subscription-reminders", methods=["POST", "GET"])
def run_subscription_reminders():

    if not admin_required():
        return redirect("/admin/login")

    try:
        count = process_subscription_reminders()
        return jsonify({
            "status": "success",
            "messages_sent": count
        })
    except Exception:
        return jsonify({"status": "error"}), 500


@app.route("/cron/subscription-reminders", methods=["POST", "GET"])
def cron_subscription_reminders():

    if not CRON_SECRET:
        return jsonify({"error": "CRON_SECRET is not configured"}), 503

    supplied = (
        request.headers.get("X-Cron-Secret", "")
        or request.args.get("secret", "")
    )

    if not secrets.compare_digest(supplied, CRON_SECRET):
        return jsonify({"error": "Unauthorized"}), 401

    try:
        count = process_subscription_reminders()
        return jsonify({
            "status": "success",
            "messages_sent": count
        })
    except Exception:
        app.logger.exception("Cron reminder error")
        return jsonify({"status": "error"}), 500


# =====================================================
# FINANCE
# =====================================================

FINANCE_HTML = """
<!DOCTYPE html><html lang="ar" dir="rtl"><head>
<meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>الإدارة المالية - GDS</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f3f5f9;color:#26334a;font-family:Arial}
.container{max-width:1100px;margin:auto;padding:20px}
h1,h2{color:#142743}.card,.stat{background:white;border:1px solid #e5eaf1;border-radius:13px;padding:18px;margin:15px 0}
.nav a{display:inline-block;background:#142743;color:white;padding:11px 15px;border-radius:8px;margin:4px;text-decoration:none}
.stats{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}
.stat span{color:#778398;font-size:13px}.stat strong{display:block;font-size:23px;color:#bd9140;margin-top:10px}
table{width:100%;border-collapse:collapse;margin-top:12px}td,th{padding:12px;text-align:right;border-bottom:1px solid #e8edf4}
th{background:#f5f7fa}.profit{color:#16834a}.loss{color:#bd4141}
.table-wrap{overflow-x:auto}a.link{color:#bd9140}
@media(max-width:700px){.container{padding:12px}.stats{grid-template-columns:1fr 1fr}}
</style></head><body><div class="container">
<h1>الإدارة المالية</h1><p>Global Digital Shop — Financial Management</p>
<div class="nav">
<a href="/admin">لوحة الإدارة</a><a href="/admin/expenses">إدارة المصاريف</a>
<a href="/admin/customers">الزبائن</a>
</div>
<h2>الملخص المالي العام</h2>
<div class="stats">
<div class="stat"><span>إجمالي الإيرادات المستلمة</span><strong>{{"%.2f"|format(total_revenue|float)}} DZD</strong></div>
<div class="stat"><span>إجمالي المصاريف</span><strong>{{"%.2f"|format(total_expenses|float)}} DZD</strong></div>
<div class="stat"><span>صافي الربح التقديري</span><strong class="{% if net_profit>=0 %}profit{% else %}loss{% endif %}">{{"%.2f"|format(net_profit|float)}} DZD</strong></div>
</div>
<h2>ملخص الشهر الحالي</h2>
<div class="stats">
<div class="stat"><span>إيرادات الشهر</span><strong>{{"%.2f"|format(monthly_revenue|float)}} DZD</strong></div>
<div class="stat"><span>مصاريف الشهر</span><strong>{{"%.2f"|format(monthly_expenses|float)}} DZD</strong></div>
<div class="stat"><span>ربح الشهر التقديري</span><strong class="{% if monthly_profit>=0 %}profit{% else %}loss{% endif %}">{{"%.2f"|format(monthly_profit|float)}} DZD</strong></div>
</div>
<h2>ملخص اليوم</h2>
<div class="stats">
<div class="stat"><span>إيرادات اليوم</span><strong>{{"%.2f"|format(daily_revenue|float)}} DZD</strong></div>
<div class="stat"><span>مصاريف اليوم</span><strong>{{"%.2f"|format(daily_expenses|float)}} DZD</strong></div>
<div class="stat"><span>صافي اليوم</span><strong class="{% if daily_profit>=0 %}profit{% else %}loss{% endif %}">{{"%.2f"|format(daily_profit|float)}} DZD</strong></div>
</div>
<div class="card"><h2>التقرير المالي الشهري</h2><div class="table-wrap">
<table><thead><tr><th>الشهر</th><th>الإيرادات</th><th>المصاريف</th><th>الربح</th></tr></thead><tbody>
{% for row in monthly_rows %}
<tr><td>{{row.month}}</td><td>{{"%.2f"|format(row.revenue|float)}}</td>
<td>{{"%.2f"|format(row.expenses|float)}}</td><td>{{"%.2f"|format(row.profit|float)}}</td></tr>
{% else %}<tr><td colspan="4">لا توجد بيانات.</td></tr>{% endfor %}
</tbody></table></div></div>
<div class="card"><h2>أحدث المصاريف</h2><div class="table-wrap">
<table><thead><tr><th>المصروف</th><th>التصنيف</th><th>المبلغ</th><th>التاريخ</th></tr></thead><tbody>
{% for e in recent_expenses %}
<tr><td>{{e.title}}</td><td>{{e.category}}</td><td>{{"%.2f"|format(e.amount|float)}} DZD</td><td>{{e.expense_date}}</td></tr>
{% else %}<tr><td colspan="4">لا توجد مصاريف.</td></tr>{% endfor %}
</tbody></table></div><a class="link" href="/admin/expenses">إدارة جميع المصاريف</a></div>
<p><a class="link" href="/admin">العودة إلى لوحة الإدارة</a></p>
</div></body></html>
"""


@app.route("/admin/finance")
def admin_finance():

    if not admin_required():
        return redirect("/admin/login")

    con = db()

    try:
        with con.cursor() as cur:
            cur.execute("""
                SELECT COALESCE(SUM(amount_paid),0) AS total
                FROM orders
            """)
            total_revenue = cur.fetchone()["total"]

            cur.execute("""
                SELECT COALESCE(SUM(amount),0) AS total FROM expenses
            """)
            total_expenses = cur.fetchone()["total"]

            net_profit = total_revenue - total_expenses

            cur.execute("""
                SELECT COALESCE(SUM(amount),0) AS total
                FROM payment_transactions
                WHERE date_trunc('month',created_at)=date_trunc('month',CURRENT_DATE)
            """)
            monthly_revenue = cur.fetchone()["total"]

            cur.execute("""
                SELECT COALESCE(SUM(amount),0) AS total FROM expenses
                WHERE date_trunc('month',expense_date)=date_trunc('month',CURRENT_DATE)
            """)
            monthly_expenses = cur.fetchone()["total"]
            monthly_profit = monthly_revenue - monthly_expenses

            cur.execute("""
                SELECT COALESCE(SUM(amount),0) AS total
                FROM payment_transactions WHERE created_at::date=CURRENT_DATE
            """)
            daily_revenue = cur.fetchone()["total"]

            cur.execute("""
                SELECT COALESCE(SUM(amount),0) AS total
                FROM expenses WHERE expense_date=CURRENT_DATE
            """)
            daily_expenses = cur.fetchone()["total"]
            daily_profit = daily_revenue - daily_expenses

            cur.execute("""
                SELECT * FROM expenses
                ORDER BY expense_date DESC,id DESC LIMIT 10
            """)
            recent_expenses = cur.fetchall()

            cur.execute("""
                WITH combined AS (
                    SELECT date_trunc('month',created_at)::date AS month_date,
                           SUM(amount) AS revenue, 0::numeric AS expenses
                    FROM payment_transactions
                    GROUP BY date_trunc('month',created_at)
                    UNION ALL
                    SELECT date_trunc('month',expense_date)::date AS month_date,
                           0::numeric AS revenue, SUM(amount) AS expenses
                    FROM expenses
                    GROUP BY date_trunc('month',expense_date)
                )
                SELECT TO_CHAR(month_date,'YYYY-MM') AS month,
                       SUM(revenue) AS revenue,
                       SUM(expenses) AS expenses,
                       SUM(revenue)-SUM(expenses) AS profit
                FROM combined GROUP BY month_date
                ORDER BY month_date DESC LIMIT 12
            """)
            monthly_rows = cur.fetchall()

        return render_template_string(
            FINANCE_HTML,
            total_revenue=total_revenue,
            total_expenses=total_expenses,
            net_profit=net_profit,
            monthly_revenue=monthly_revenue,
            monthly_expenses=monthly_expenses,
            monthly_profit=monthly_profit,
            daily_revenue=daily_revenue,
            daily_expenses=daily_expenses,
            daily_profit=daily_profit,
            recent_expenses=recent_expenses,
            monthly_rows=monthly_rows
        )

    except Exception:
        con.rollback()
        app.logger.exception("Financial dashboard error")
        return "حدث خطأ أثناء تحميل الإدارة المالية.", 500

    finally:
        con.close()


# =====================================================
# EXPENSE MANAGEMENT
# =====================================================

EXPENSES_HTML = """
<!DOCTYPE html><html lang="ar" dir="rtl"><head>
<meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>إدارة المصاريف - GDS</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f3f5f9;color:#26334a;font-family:Arial}
.container{max-width:1000px;margin:auto;padding:20px}
h1,h2{color:#142743}.card,.expense{background:white;border:1px solid #e5eaf1;border-radius:12px;padding:18px;margin:15px 0;overflow-wrap:anywhere}
.nav a{display:inline-block;background:#142743;color:white;padding:11px 15px;border-radius:8px;margin:4px;text-decoration:none}
input,select,textarea{width:100%;padding:12px;margin:7px 0;border:1px solid #dce2eb;border-radius:8px;font-size:14px}
button{padding:11px 15px;background:#142743;color:white;border:0;border-radius:8px;cursor:pointer;font-weight:bold}
.gold{background:#bd9140}.danger{background:#a83e43}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.total{font-size:23px;color:#bd9140;font-weight:bold}
@media(max-width:650px){.grid{grid-template-columns:1fr}.container{padding:12px}}
</style></head><body><div class="container">
<h1>إدارة المصاريف</h1><p>Global Digital Shop — Expense Management</p>
<div class="nav"><a href="/admin">لوحة الإدارة</a><a href="/admin/finance">التقارير المالية</a><a href="/admin/customers">الزبائن</a></div>
<div class="card"><h2>إجمالي المصاريف</h2><div class="total">{{total_expenses}} DZD</div></div>
<div class="card"><h2>إضافة مصروف جديد</h2>
<form method="post"><input type="hidden" name="action" value="add">
<label>اسم المصروف</label><input name="title" required>
<div class="grid"><div><label>التصنيف</label><select name="category" required>
{% for c in categories %}<option value="{{c}}">{{c}}</option>{% endfor %}
</select></div><div><label>المبلغ</label><input name="amount" type="number" min="0.01" step="0.01" required></div></div>
<label>التاريخ</label><input name="expense_date" type="date">
<label>ملاحظات</label><textarea name="description" rows="3"></textarea>
<button class="gold">حفظ المصروف</button></form></div>
<h2>سجل المصاريف</h2>
{% for e in expenses %}
<div class="expense"><strong>#{{e.id}} — {{e.title}}</strong>
<p>التصنيف: {{e.category}}</p><p>المبلغ: {{e.amount}} DZD</p>
<p>التاريخ: {{e.expense_date}}</p><p>{{e.description or 'لا توجد ملاحظات'}}</p>
<details><summary>تعديل المصروف</summary>
<form method="post"><input type="hidden" name="action" value="edit">
<input type="hidden" name="id" value="{{e.id}}">
<label>الاسم</label><input name="title" value="{{e.title}}" required>
<label>التصنيف</label><select name="category">{% for c in categories %}
<option value="{{c}}" {% if c==e.category %}selected{% endif %}>{{c}}</option>{% endfor %}</select>
<label>المبلغ</label><input name="amount" type="number" min="0.01" step="0.01" value="{{e.amount}}" required>
<label>التاريخ</label><input name="expense_date" type="date" value="{{e.expense_date}}" required>
<label>ملاحظات</label><textarea name="description">{{e.description or ''}}</textarea>
<button class="gold">حفظ التعديل</button></form></details>
<form method="post" onsubmit="return confirm('هل تريد حذف هذا المصروف؟')">
<input type="hidden" name="action" value="delete"><input type="hidden" name="id" value="{{e.id}}">
<button class="danger">حذف المصروف</button></form></div>
{% else %}<div class="card">لا توجد مصاريف.</div>{% endfor %}
</div></body></html>
"""


@app.route("/admin/expenses", methods=["GET", "POST"])
def admin_expenses():

    if not admin_required():
        return redirect("/admin/login")

    con = db()

    try:
        with con.cursor() as cur:

            if request.method == "POST":
                action = request.form.get("action")

                if action == "add":
                    title = request.form.get("title", "").strip()
                    category = request.form.get("category", "")
                    amount = money(request.form.get("amount", ""))
                    description = request.form.get("description", "").strip()
                    expense_date = request.form.get("expense_date", "")

                    if not title or category not in EXPENSE_CATEGORIES:
                        return "تحقق من بيانات المصروف.", 400
                    if amount <= 0:
                        return "يجب أن يكون المبلغ أكبر من صفر.", 400

                    if expense_date:
                        parsed_date = parse_date(expense_date)
                        cur.execute("""
                            INSERT INTO expenses(title,category,amount,description,expense_date)
                            VALUES (%s,%s,%s,%s,%s)
                        """, (title, category, amount, description or None, parsed_date))
                    else:
                        cur.execute("""
                            INSERT INTO expenses(title,category,amount,description)
                            VALUES (%s,%s,%s,%s)
                        """, (title, category, amount, description or None))

                elif action == "delete":
                    cur.execute(
                        "DELETE FROM expenses WHERE id=%s",
                        (request.form.get("id"),)
                    )

                elif action == "edit":
                    title = request.form.get("title", "").strip()
                    category = request.form.get("category", "")
                    amount = money(request.form.get("amount", ""))
                    description = request.form.get("description", "").strip()
                    expense_date = parse_date(request.form.get("expense_date", ""))

                    if not title or category not in EXPENSE_CATEGORIES:
                        return "تحقق من بيانات المصروف.", 400
                    if amount <= 0:
                        return "يجب أن يكون المبلغ أكبر من صفر.", 400

                    cur.execute("""
                        UPDATE expenses
                        SET title=%s,category=%s,amount=%s,
                            description=%s,expense_date=%s
                        WHERE id=%s
                    """, (
                        title, category, amount, description or None,
                        expense_date, request.form.get("id")
                    ))

                con.commit()
                return redirect("/admin/expenses")

            cur.execute("""
                SELECT * FROM expenses
                ORDER BY expense_date DESC,id DESC
            """)
            expenses = cur.fetchall()

            cur.execute("SELECT COALESCE(SUM(amount),0) AS total FROM expenses")
            total_expenses = cur.fetchone()["total"]

        return render_template_string(
            EXPENSES_HTML,
            expenses=expenses,
            categories=EXPENSE_CATEGORIES,
            total_expenses=total_expenses
        )

    except ValueError as e:
        con.rollback()
        return str(e), 400

    except Exception:
        con.rollback()
        app.logger.exception("Expense management error")
        return "حدث خطأ أثناء إدارة المصاريف.", 500

    finally:
        con.close()


# =====================================================
# START APPLICATION
# =====================================================

# ينشئ الجداول والأعمدة الناقصة فقط.
# لا يحذف المنتجات أو الطلبات أو بيانات الزبائن.

init_db()


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", 10000))
    )
