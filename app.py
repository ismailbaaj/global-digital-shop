
import os
import psycopg2
import requests
from flask import Flask, request, jsonify
from psycopg2.extras import RealDictCursor

app = Flask(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_CHAT_ID = str(os.getenv("ADMIN_CHAT_ID", ""))
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")
DATABASE_URL = os.getenv("DATABASE_URL")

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
        con.commit()
    finally:
        con.close()


def send(chat_id, message, keyboard=None):
    if not BOT_TOKEN:
        return

    data = {"chat_id": chat_id, "text": message}
    if keyboard:
        data["reply_markup"] = keyboard

    try:
        requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
            json=data,
            timeout=15
        )
    except requests.RequestException:
        app.logger.exception("Telegram send failed")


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
        [{"text": category, "callback_data": f"cat:{i}"}]
        for i, category in enumerate(CATEGORIES)
    ]
    send(chat_id, "اختر القسم:", {"inline_keyboard": buttons})


def show_products(chat_id, category):
    con = db()
    try:
        with con.cursor() as cur:
            cur.execute(
                "SELECT id, name, price FROM products WHERE category=%s ORDER BY id",
                (category,)
            )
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
                "SELECT name FROM products WHERE id=%s",
                (product_id,)
            )
            product = cur.fetchone()

            if not product:
                send(chat_id, "المنتج غير موجود.")
                return

            cur.execute("""
                INSERT INTO orders(user_id, username, product)
                VALUES (%s, %s, %s)
                RETURNING id
            """, (str(chat_id), username, product["name"]))

            order_id = cur.fetchone()["id"]

        con.commit()
    finally:
        con.close()

    send(
        chat_id,
        f"✅ تم تسجيل طلبك رقم {order_id}.\n"
        "سنتواصل معك قريباً."
    )

    if ADMIN_CHAT_ID:
        send(
            ADMIN_CHAT_ID,
            f"📦 طلب جديد رقم {order_id}\n"
            f"الزبون: @{username or 'بدون اسم'}\n"
            f"المنتج: {product['name']}\n"
            f"رقم الحساب: {chat_id}"
        )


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

                    if not name or not price or category not in CATEGORIES:
                        send(chat_id, "تحقق من اسم المنتج والقسم والسعر.")
                    else:
                        cur.execute("""
                            INSERT INTO products(name, category, price)
                            VALUES (%s, %s, %s)
                        """, (name, category, price))
                        con.commit()
                        send(chat_id, "✅ تمت إضافة المنتج بنجاح.")

                except ValueError:
                    send(
                        chat_id,
                        "الصيغة الصحيحة:\n"
                        "/add الاسم | القسم | السعر"
                    )

            elif message.startswith("/price "):
                try:
                    product_id, price = message[7:].split(maxsplit=1)
                    cur.execute(
                        "UPDATE products SET price=%s WHERE id=%s",
                        (price.strip(), product_id)
                    )
                    con.commit()
                    send(
                        chat_id,
                        "✅ تم تحديث السعر."
                        if cur.rowcount else "لم يتم العثور على المنتج."
                    )
                except ValueError:
                    send(chat_id, "الصيغة: /price رقم_المنتج السعر")

            elif message.startswith("/delete "):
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
                    SELECT * FROM orders
                    ORDER BY id DESC LIMIT 30
                """)
                orders = cur.fetchall()
                result = "\n".join(
                    f"#{o['id']} - {o['product']} - {o['status']}"
                    for o in orders
                )
                send(chat_id, result or "لا توجد طلبات.")

            elif message.startswith("/done ") or message.startswith("/reject "):
                command, order_id = message.split(maxsplit=1)
                status = "مكتمل" if command == "/done" else "مرفوض"

                cur.execute(
                    "UPDATE orders SET status=%s WHERE id=%s RETURNING user_id",
                    (status, order_id)
                )
                order = cur.fetchone()
                con.commit()

                if order:
                    send(order["user_id"], f"تم تحديث طلبك رقم {order_id}: {status}")
                    send(chat_id, f"✅ تم تحديث الطلب إلى: {status}")
                else:
                    send(chat_id, "رقم الطلب غير موجود.")

            else:
                admin_help(chat_id)

    finally:
        con.close()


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
        app.logger.exception("Database health check failed")
        return jsonify({
            "status": "error",
            "database": "disconnected"
        }), 503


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
                create_order(chat_id, username, int(data.split(":")[1]))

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
                    cur.execute(
                        "SELECT * FROM orders WHERE user_id=%s ORDER BY id DESC",
                        (str(chat_id),)
                    )
                    orders = cur.fetchall()
            finally:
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

    except Exception:
        app.logger.exception("Message processing failed")
        send(chat_id, "حدث خطأ مؤقت. حاول مرة أخرى.")

    return jsonify({"ok": True})


# Create database tables when the service starts
init_db()


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", 10000))
    )
# ===== GDS WEB ADMIN PANEL =====
import secrets
from html import escape
from flask import session, redirect, render_template_string

app.secret_key = os.getenv("SECRET_KEY") or secrets.token_hex(32)


@app.route("/admin", methods=["GET", "POST"])
def web_admin():
    if not session.get("gds_admin"):
        return redirect("/admin/login")

    con = db()
    try:
        with con.cursor() as cur:
            if request.method == "POST":
                action = request.form.get("action")

                if action == "add":
                    cur.execute(
                        "INSERT INTO products(name, category, price) VALUES (%s,%s,%s)",
                        (
                            request.form.get("name", "").strip(),
                            request.form.get("category", ""),
                            request.form.get("price", "").strip()
                        )
                    )

                elif action == "edit":
                    cur.execute(
                        "UPDATE products SET name=%s, category=%s, price=%s WHERE id=%s",
                        (
                            request.form.get("name", "").strip(),
                            request.form.get("category", ""),
                            request.form.get("price", "").strip(),
                            request.form.get("id")
                        )
                    )

                elif action == "delete":
                    cur.execute(
                        "DELETE FROM products WHERE id=%s",
                        (request.form.get("id"),)
                    )

                elif action == "status":
                    cur.execute(
                        "UPDATE orders SET status=%s WHERE id=%s",
                        (
                            request.form.get("status"),
                            request.form.get("id")
                        )
                    )

                con.commit()
                return redirect("/admin")

            cur.execute("SELECT * FROM products ORDER BY id DESC")
            products = cur.fetchall()

            cur.execute("SELECT * FROM orders ORDER BY id DESC LIMIT 100")
            orders = cur.fetchall()

            cur.execute("SELECT COUNT(*) AS total FROM products")
            product_count = cur.fetchone()["total"]

            cur.execute("SELECT COUNT(*) AS total FROM orders")
            order_count = cur.fetchone()["total"]

        return render_template_string("""
        <!DOCTYPE html>
        <html lang="ar" dir="rtl">
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <title>GDS Admin</title>
        <style>
        body{font-family:Arial;background:#f1f4f9;margin:0;padding:18px}
        .card{background:white;padding:18px;margin:12px 0;border-radius:12px}
        input,select,button{padding:11px;margin:5px;border:1px solid #ddd;border-radius:7px}
        button{background:#142d50;color:white;cursor:pointer}
        h1,h2{color:#142d50}
        </style>
        <h1>Global Digital Shop</h1>
        <p>لوحة الإدارة</p>
        <a href="/admin/logout">تسجيل الخروج</a>

        <div class="card">
        <h2>الإحصائيات</h2>
        المنتجات: {{pc}} | الطلبات: {{oc}}
        </div>

        <div class="card">
        <h2>إضافة منتج</h2>
        <form method="post">
        <input type="hidden" name="action" value="add">
        <input name="name" placeholder="اسم المنتج" required>
        <select name="category">
        {% for c in categories %}
        <option>{{c}}</option>
        {% endfor %}
        </select>
        <input name="price" placeholder="السعر بالدينار" required>
        <button>إضافة</button>
        </form>
        </div>

        <div class="card">
        <h2>المنتجات</h2>
        {% for p in products %}
        <form method="post">
        <input type="hidden" name="action" value="edit">
        <input type="hidden" name="id" value="{{p.id}}">
        <input name="name" value="{{p.name}}" required>
        <select name="category">
        {% for c in categories %}
        <option value="{{c}}" {% if c==p.category %}selected{% endif %}>{{c}}</option>
        {% endfor %}
        </select>
        <input name="price" value="{{p.price}}" required>
        <button>حفظ التعديل</button>
        </form>
        <form method="post" onsubmit="return confirm('هل تريد حذف المنتج؟')">
        <input type="hidden" name="action" value="delete">
        <input type="hidden" name="id" value="{{p.id}}">
        <button>حذف المنتج</button>
        </form>
        <hr>
        {% endfor %}
        </div>

        <div class="card">
        <h2>الطلبات والزبائن</h2>
        {% for o in orders %}
        <p>
        الطلب #{{o.id}} — {{o.product}}<br>
        الزبون: {{o.username or 'بدون اسم'}}<br>
        رقم الحساب: {{o.user_id}}<br>
        الحالة: {{o.status}}
        </p>
        <form method="post">
        <input type="hidden" name="action" value="status">
        <input type="hidden" name="id" value="{{o.id}}">
        <select name="status">
        <option>جديد</option>
        <option>قيد المعالجة</option>
        <option>مكتمل</option>
        <option>مرفوض</option>
        </select>
        <button>تحديث الطلب</button>
        </form>
        <hr>
        {% endfor %}
        </div>
        </html>
        """, products=products, orders=orders,
        categories=CATEGORIES, pc=product_count, oc=order_count)

    finally:
        con.close()



@app.route("/admin", methods=["GET", "POST"])
def web_admin():
    if not session.get("gds_admin"):
        return redirect("/admin/login")

    con = db()
    try:
        with con.cursor() as cur:
            if request.method == "POST":
                action = request.form.get("action")

                if action == "add":
                    cur.execute(
                        "INSERT INTO products(name, category, price) VALUES (%s,%s,%s)",
                        (
                            request.form.get("name", "").strip(),
                            request.form.get("category", ""),
                            request.form.get("price", "").strip()
                        )
                    )

                elif action == "edit":
                    cur.execute(
                        "UPDATE products SET name=%s, category=%s, price=%s WHERE id=%s",
                        (
                            request.form.get("name", "").strip(),
                            request.form.get("category", ""),
                            request.form.get("price", "").strip(),
                            request.form.get("id")
                        )
                    )

                elif action == "delete":
                    cur.execute(
                        "DELETE FROM products WHERE id=%s",
                        (request.form.get("id"),)
                    )

                elif action == "status":
                    cur.execute(
                        "UPDATE orders SET status=%s WHERE id=%s",
                        (
                            request.form.get("status"),
                            request.form.get("id")
                        )
                    )

                con.commit()
                return redirect("/admin")

            cur.execute("SELECT * FROM products ORDER BY id DESC")
            products = cur.fetchall()

            cur.execute("SELECT * FROM orders ORDER BY id DESC LIMIT 100")
            orders = cur.fetchall()

            cur.execute("SELECT COUNT(*) AS total FROM products")
            product_count = cur.fetchone()["total"]

            cur.execute("SELECT COUNT(*) AS total FROM orders")
            order_count = cur.fetchone()["total"]

        return render_template_string("""
        <!DOCTYPE html>
        <html lang="ar" dir="rtl">
        <head>
        <meta name="viewport" content="width=device-width, initial-scale=1">
        <meta charset="UTF-8">
        <title>Global Digital Shop | Admin</title>
        <style>
        *{box-sizing:border-box}
        body{margin:0;font-family:Arial,sans-serif;background:#f4f6fa;color:#26334a}
        .layout{display:flex;min-height:100vh}
        .sidebar{width:245px;background:#101e36;color:white;padding:25px 18px;flex-shrink:0}
        .brand{font-size:21px;font-weight:bold;color:#e5bd68;margin-bottom:35px}
        .brand small{display:block;color:#aab5c8;font-size:11px;margin-top:7px}
        .nav a{display:block;color:#dce4f2;text-decoration:none;padding:14px;margin:7px 0;border-radius:9px}
        .nav a:hover{background:#243957;color:#f0c875}
        .main{flex:1;min-width:0;padding:25px}
        .topbar{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:25px}
        h1{font-size:25px;margin:0;color:#142743}
        h2{font-size:19px;color:#142743;margin-top:0}
        .sub{color:#7d899b;margin-top:7px}
        .lang{padding:10px;border:1px solid #dce2eb;border-radius:9px;background:white}
        .logout{background:#142743;color:white;padding:10px 15px;border-radius:8px;text-decoration:none}
        .stats{display:grid;grid-template-columns:repeat(2,minmax(150px,1fr));gap:16px;margin-bottom:22px}
        .stat,.card{background:white;border:1px solid #e8edf4;border-radius:14px;padding:21px;box-shadow:0 4px 16px rgba(20,39,67,.04)}
        .stat span{color:#778398;font-size:14px}
        .stat strong{display:block;font-size:30px;color:#bd9140;margin-top:12px}
        .card{margin-bottom:20px}
        .formrow{display:flex;gap:10px;flex-wrap:wrap}
        input,select{padding:12px;border:1px solid #dce2eb;border-radius:8px;background:white;min-width:130px;max-width:100%;font-size:14px}
        input{flex:1}
        button{border:0;border-radius:8px;padding:12px 17px;background:#142743;color:white;cursor:pointer;font-weight:bold}
        button:hover{background:#bd9140}
        .gold{background:#bd9140}
        .danger{background:#a83e43}
        .product,.order{border:1px solid #edf0f5;border-radius:11px;padding:15px;margin:12px 0}
        .product form,.order form{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
        .product .deleteform{margin-top:9px}
        .muted{color:#7d899b;font-size:13px}
        .section{scroll-margin-top:20px}
        .empty{color:#7d899b;padding:15px}
        @media(max-width:760px){
          .layout{display:block}
          .sidebar{width:100%;padding:17px}
          .brand{margin-bottom:12px}
          .nav{display:flex;gap:5px;overflow-x:auto}
          .nav a{white-space:nowrap;padding:10px}
          .main{padding:15px}
          .stats{grid-template-columns:1fr 1fr}
          .stat,.card{padding:15px}
          .product form,.order form{display:block}
          input,select{width:100%;margin:5px 0}
          button{width:100%;margin:5px 0}
        }
        </style>
        </head>
        <body>
        <div class="layout">
          <aside class="sidebar">
            <div class="brand">GDS <small>GLOBAL DIGITAL SHOP</small></div>
            <nav class="nav">
              <a href="#dashboard" data-i18n="dashboard">لوحة المعلومات</a>
              <a href="#add-product" data-i18n="addProduct">إضافة منتج</a>
              <a href="#products" data-i18n="products">المنتجات</a>
              <a href="#orders" data-i18n="orders">الطلبات والزبائن</a>
            </nav>
          </aside>

          <main class="main">
            <div class="topbar">
              <div>
                <h1 data-i18n="welcome">لوحة إدارة المتجر</h1>
                <div class="sub">Global Digital Shop — Enterprise</div>
              </div>
              <div>
                <select class="lang" id="language" aria-label="Language">
                  <option value="ar">العربية</option>
                  <option value="fr">Français</option>
                  <option value="en">English</option>
                </select>
                <a class="logout" href="/admin/logout" data-i18n="logout">خروج</a>
              </div>
            </div>

            <section id="dashboard" class="section">
              <div class="stats">
                <div class="stat">
                  <span data-i18n="totalProducts">إجمالي المنتجات</span>
                  <strong>{{pc}}</strong>
                </div>
                <div class="stat">
                  <span data-i18n="totalOrders">إجمالي الطلبات</span>
                  <strong>{{oc}}</strong>
                </div>
              </div>
            </section>

            <section id="add-product" class="card section">
              <h2 data-i18n="addProduct">إضافة منتج جديد</h2>
              <form method="post" class="formrow">
                <input type="hidden" name="action" value="add">
                <input name="name" placeholder="اسم المنتج" data-i18n-placeholder="productName" required>
                <select name="category">
                  {% for c in categories %}
                  <option value="{{c}}">{{c}}</option>
                  {% endfor %}
                </select>
                <input name="price" type="number" min="0" step="0.01"
                       placeholder="السعر بالدينار" data-i18n-placeholder="price" required>
                <button class="gold" type="submit" data-i18n="add">إضافة</button>
              </form>
            </section>

            <section id="products" class="card section">
              <h2 data-i18n="products">إدارة المنتجات</h2>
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
                  <input name="price" type="number" min="0" step="0.01"
                         value="{{p.price}}" required>
                  <button type="submit" data-i18n="save">حفظ التعديل</button>
                </form>
                <form method="post" class="deleteform"
                      onsubmit="return confirm(document.documentElement.lang==='ar'?'هل تريد حذف المنتج؟':(document.documentElement.lang==='fr'?'Supprimer ce produit ?':'Delete this product?'))">
                  <input type="hidden" name="action" value="delete">
                  <input type="hidden" name="id" value="{{p.id}}">
                  <button class="danger" type="submit" data-i18n="delete">حذف المنتج</button>
                </form>
              </div>
              {% else %}
              <div class="empty" data-i18n="noProducts">لا توجد منتجات حالياً.</div>
              {% endfor %}
            </section>

            <section id="orders" class="card section">
              <h2 data-i18n="orders">الطلبات والزبائن</h2>
              {% for o in orders %}
              <div class="order">
                <strong>#{{o.id}} — {{o.product}}</strong>
                <p data-i18n="customer">الزبون</p>
                <div>{{o.username or 'بدون اسم'}}</div>
                <p data-i18n="account">رقم الحساب</p>
                <div>{{o.user_id}}</div>
                <p><span data-i18n="currentStatus">الحالة الحالية</span>: {{o.status}}</p>
                <form method="post">
                  <input type="hidden" name="action" value="status">
                  <input type="hidden" name="id" value="{{o.id}}">
                  <select name="status">
                    <option value="جديد" {% if o.status=='جديد' %}selected{% endif %} data-i18n="new">جديد</option>
                    <option value="قيد المعالجة" {% if o.status=='قيد المعالجة' %}selected{% endif %} data-i18n="processing">قيد المعالجة</option>
                    <option value="مكتمل" {% if o.status=='مكتمل' %}selected{% endif %} data-i18n="completed">مكتمل</option>
                    <option value="مرفوض" {% if o.status=='مرفوض' %}selected{% endif %} data-i18n="rejected">مرفوض</option>
                  </select>
                  <button type="submit" data-i18n="update">تحديث الطلب</button>
                </form>
              </div>
              {% else %}
              <div class="empty" data-i18n="noOrders">لا توجد طلبات حالياً.</div>
              {% endfor %}
            </section>
          </main>
        </div>

        <script>
        const translations = {
          ar: {
            dashboard:"لوحة المعلومات", addProduct:"إضافة منتج جديد",
            products:"إدارة المنتجات", orders:"الطلبات والزبائن",
            welcome:"لوحة إدارة المتجر", logout:"تسجيل الخروج",
            totalProducts:"إجمالي المنتجات", totalOrders:"إجمالي الطلبات",
            productName:"اسم المنتج", price:"السعر بالدينار الجزائري",
            add:"إضافة المنتج", save:"حفظ التعديل", delete:"حذف المنتج",
            customer:"الزبون", account:"رقم الحساب", currentStatus:"الحالة الحالية",
            new:"جديد", processing:"قيد المعالجة", completed:"مكتمل",
            rejected:"مرفوض", update:"تحديث الطلب",
            noProducts:"لا توجد منتجات حالياً.", noOrders:"لا توجد طلبات حالياً."
          },
          fr: {
            dashboard:"Tableau de bord", addProduct:"Ajouter un produit",
            products:"Gestion des produits", orders:"Commandes et clients",
            welcome:"Administration du magasin", logout:"Déconnexion",
            totalProducts:"Total des produits", totalOrders:"Total des commandes",
            productName:"Nom du produit", price:"Prix en dinars algériens",
            add:"Ajouter le produit", save:"Enregistrer", delete:"Supprimer",
            customer:"Client", account:"Numéro du compte", currentStatus:"Statut actuel",
            new:"Nouveau", processing:"En traitement", completed:"Terminé",
            rejected:"Refusé", update:"Mettre à jour",
            noProducts:"Aucun produit pour le moment.", noOrders:"Aucune commande pour le moment."
          },
          en: {
            dashboard:"Dashboard", addProduct:"Add product",
            products:"Product management", orders:"Orders and customers",
            welcome:"Store administration", logout:"Log out",
            totalProducts:"Total products", totalOrders:"Total orders",
            productName:"Product name", price:"Price in Algerian dinars",
            add:"Add product", save:"Save changes", delete:"Delete product",
            customer:"Customer", account:"Account number", currentStatus:"Current status",
            new:"New", processing:"Processing", completed:"Completed",
            rejected:"Rejected", update:"Update order",
            noProducts:"No products yet.", noOrders:"No orders yet."
          }
        };

        function setLanguage(lang) {
          const dict = translations[lang] || translations.ar;
          document.documentElement.lang = lang;
          document.documentElement.dir = lang === "ar" ? "rtl" : "ltr";

          document.querySelectorAll("[data-i18n]").forEach(el => {
            const key = el.getAttribute("data-i18n");
            if (dict[key]) el.textContent = dict[key];
          });

          document.querySelectorAll("[data-i18n-placeholder]").forEach(el => {
            const key = el.getAttribute("data-i18n-placeholder");
            if (dict[key]) el.placeholder = dict[key];
          });
        }

        const languageSelect = document.getElementById("language");
        languageSelect.addEventListener("change", function() {
          setLanguage(this.value);
        });
        setLanguage("ar");
        </script>
        </body>
        </html>
        """, products=products, orders=orders,
        categories=CATEGORIES, pc=product_count, oc=order_count)

    finally:
        con.close()


@app.route("/admin/login", methods=["GET", "POST"])
def web_admin_login():
    if request.method == "POST":
        password = os.getenv("ADMIN_PASSWORD", "")
        if password and secrets.compare_digest(
            request.form.get("password", ""), password
        ):
            session["gds_admin"] = True
            return redirect("/admin")

        return "كلمة المرور غير صحيحة"

    return """
    <!DOCTYPE html>
    <html lang="ar" dir="rtl">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta charset="UTF-8">
    <title>GDS Admin Login</title>
    <style>
    body{margin:0;background:#101e36;font-family:Arial;display:grid;place-items:center;min-height:100vh}
    .login{background:white;padding:35px;border-radius:16px;width:85%;max-width:360px;text-align:center}
    h2{color:#142743}
    input,button{width:100%;padding:13px;margin-top:14px;border-radius:8px;box-sizing:border-box}
    input{border:1px solid #ddd}
    button{border:0;background:#bd9140;color:white;font-weight:bold;cursor:pointer}
    </style>
    <div class="login">
      <h2>GLOBAL DIGITAL SHOP</h2>
      <h3>تسجيل دخول الإدارة</h3>
      <form method="post">
        <input type="password" name="password" placeholder="كلمة المرور" required>
        <button type="submit">دخول</button>
      </form>
    </div>
    </html>
    """


@app.route("/admin/logout")
def web_admin_logout():
    session.clear()
    return redirect("/admin/login")
