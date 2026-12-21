"""
gds_bot.py  —  الطبقة الاحترافية لبوت Global Digital Shop

ما يقدمه هذا الملف:
  * واجهة زبائن حديثة (أزرار تفاعلية، تنقّل بين الصفحات، صور المنتجات، بحث، طلباتي، دعم)
  * لوحة إدارة كاملة داخل التلغرام (إحصاءات، طلبات، منتجات، إذاعة، رد على الزبائن)
  * إشعار الزبون تلقائياً عند تغيّر حالة طلبه
  * جداول جديدة: bot_users / bot_state / store_settings / support_messages / broadcasts

لا يحتوي هذا الملف على أي أسرار؛ كل الإعدادات تأتي من app.py عبر setup().
"""

import html
import logging
import threading
import time
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation

import requests

log = logging.getLogger("gds.bot")

CTX = {}

ORDER_STATUSES = ("جديد", "قيد المعالجة", "مكتمل", "مرفوض")
STATUS_ICON = {"جديد": "🆕", "قيد المعالجة": "⚙️", "مكتمل": "✅", "مرفوض": "❌"}
PAY_ICON = {"غير مدفوع": "⏳", "دفع جزئي": "🟡", "مدفوع بالكامل": "💚"}

PER_PAGE = 6          # منتجات/طلبات في كل صفحة
ADMIN_PER_PAGE = 6
STATE_TTL_MINUTES = 30

DEFAULT_SETTINGS = {
    "store_open": "1",
    "welcome_text": (
        "أهلاً بك في Global Digital Shop 🌐\n"
        "متجرك للاشتراكات والخدمات والمنتجات الرقمية.\n"
        "تصفّح الأقسام، اطلب بنقرة واحدة، وتابع طلبك من هنا."
    ),
    "about_text": (
        "Global Digital Shop — اشتراكات وخدمات ومنتجات رقمية.\n"
        "لا يتم اعتماد الدفع ولا تسليم الطلب إلا بعد التحقق الفعلي من وصول المبلغ."
    ),
    "support_hours": "يومياً من 09:00 إلى 21:00",
    "pay_paypal": "سيتواصل معك فريق المتجر لتزويدك بتفاصيل الدفع عبر PayPal.",
    "pay_baridimob": "سيتواصل معك فريق المتجر لتزويدك بتفاصيل الدفع عبر BaridiMob.",
    "alert_purchase": "1",
    "alert_low_stock": "1",
    "low_stock_threshold": "3",
}


# =====================================================
# إعداد وأدوات عامة
# =====================================================

def setup(*, db, money, bot_token, admin_chat_id, base_url):
    CTX.update(
        db=db,
        money=money,
        token=bot_token or "",
        admin=str(admin_chat_id or ""),
        base=(base_url or "").rstrip("/"),
    )


@contextmanager
def cursor(commit=False):
    con = CTX["db"]()
    try:
        with con.cursor() as cur:
            yield cur
        if commit:
            con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def esc(value):
    return html.escape(str(value if value is not None else ""), quote=False)


def to_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def fmt_amount(value):
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return str(value)
    if d == d.to_integral_value():
        return f"{int(d):,}"
    return f"{d:,.2f}"


def is_admin(chat_id):
    return bool(CTX.get("admin")) and str(chat_id) == CTX["admin"]


def like_pattern(text):
    safe = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{safe}%"


# =====================================================
# الجداول والإعدادات
# =====================================================

def init_tables():
    with cursor(commit=True) as cur:
        cur.execute("SELECT pg_advisory_xact_lock(727275)")
        cur.execute("""
            CREATE TABLE IF NOT EXISTS bot_users (
                chat_id TEXT PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                blocked BOOLEAN NOT NULL DEFAULT FALSE
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS bot_state (
                chat_id TEXT PRIMARY KEY,
                state TEXT NOT NULL,
                data TEXT,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS store_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL DEFAULT ''
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS support_messages (
                id SERIAL PRIMARY KEY,
                chat_id TEXT NOT NULL,
                username TEXT,
                direction TEXT NOT NULL DEFAULT 'in',
                message TEXT NOT NULL,
                handled BOOLEAN NOT NULL DEFAULT FALSE,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS broadcasts (
                id SERIAL PRIMARY KEY,
                text TEXT NOT NULL,
                total INTEGER NOT NULL DEFAULT 0,
                sent INTEGER NOT NULL DEFAULT 0,
                failed INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'جارٍ الإرسال',
                created_by TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        # إدراج الإعدادات الافتراضية مرة واحدة فقط (لا يستبدل أي تعديل سابق).
        for key, value in DEFAULT_SETTINGS.items():
            cur.execute("""
                INSERT INTO store_settings(key, value) VALUES (%s, %s)
                ON CONFLICT (key) DO NOTHING
            """, (key, value))
        # استيراد زبائن التلغرام السابقين من جدول الطلبات حتى تشملهم الإذاعة.
        cur.execute("""
            INSERT INTO bot_users(chat_id, username)
            SELECT user_id, MAX(username) FROM orders
            WHERE user_id ~ '^[0-9]+$'
            GROUP BY user_id
            ON CONFLICT (chat_id) DO NOTHING
        """)


_SETTINGS_CACHE = {"at": 0.0, "data": None}
SETTINGS_TTL = 15  # ثوانٍ: يقلل الاتصالات بقاعدة البيانات في كل ضغطة زر


def get_settings(fresh=False):
    if not fresh and _SETTINGS_CACHE["data"] is not None \
            and time.time() - _SETTINGS_CACHE["at"] < SETTINGS_TTL:
        return dict(_SETTINGS_CACHE["data"])
    result = dict(DEFAULT_SETTINGS)
    try:
        with cursor() as cur:
            cur.execute("SELECT key, value FROM store_settings")
            for row in cur.fetchall():
                result[row["key"]] = row["value"]
        _SETTINGS_CACHE.update(at=time.time(), data=dict(result))
    except Exception:
        log.exception("settings read failed")
    return result


def set_setting(key, value):
    with cursor(commit=True) as cur:
        cur.execute("""
            INSERT INTO store_settings(key, value) VALUES (%s, %s)
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
        """, (key, value))
    _SETTINGS_CACHE["data"] = None  # تُقرأ من جديد في الطلب التالي


# =====================================================
# تلغرام: دوال الإرسال
# =====================================================

def tg(method, payload, timeout=20):
    token = CTX.get("token")
    if not token:
        return {"ok": False, "description": "BOT_TOKEN missing"}
    try:
        response = requests.post(
            f"https://api.telegram.org/bot{token}/{method}",
            json=payload, timeout=timeout,
        )
        data = response.json()
    except (requests.RequestException, ValueError):
        log.exception("Telegram %s failed", method)
        return {"ok": False, "description": "network error"}
    if not data.get("ok"):
        if data.get("error_code") == 403 and payload.get("chat_id") is not None:
            mark_blocked(payload["chat_id"])
        log.warning("Telegram %s: %s", method, data.get("description"))
    return data


def mark_blocked(chat_id):
    try:
        with cursor(commit=True) as cur:
            cur.execute("UPDATE bot_users SET blocked=TRUE WHERE chat_id=%s", (str(chat_id),))
    except Exception:
        log.exception("mark_blocked failed")


def send_text(chat_id, text, kb=None):
    payload = {
        "chat_id": chat_id,
        "text": text[:4000],
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if kb:
        payload["reply_markup"] = kb
    return tg("sendMessage", payload)


def show(chat_id, message_id, text, kb=None):
    """يعدّل الرسالة الحالية (تنقّل سلس). إن تعذّر، يحذفها ويرسل رسالة جديدة."""
    text = text[:4000]
    if message_id:
        data = tg("editMessageText", {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "reply_markup": kb or {"inline_keyboard": []},
        })
        if data.get("ok") or "not modified" in (data.get("description") or ""):
            return
        tg("deleteMessage", {"chat_id": chat_id, "message_id": message_id})
    send_text(chat_id, text, kb)


def btn(text, data):
    return {"text": text, "callback_data": data}


def url_btn(text, url):
    return {"text": text, "url": url}


def ik(rows):
    return {"inline_keyboard": rows}


def reply_keyboard():
    return {
        "keyboard": [
            [{"text": "🛍️ المتجر"}, {"text": "📦 طلباتي"}],
            [{"text": "🔎 بحث"}, {"text": "💬 الدعم"}],
            [{"text": "🏠 القائمة الرئيسية"}],
        ],
        "resize_keyboard": True,
        "is_persistent": True,
    }


def pager(prefix, page, total_pages, back_row=None):
    row = []
    if page > 0:
        row.append(btn("◀️ السابق", f"{prefix}:{page - 1}"))
    if total_pages > 1:
        row.append(btn(f"{page + 1}/{total_pages}", "x"))
    if page + 1 < total_pages:
        row.append(btn("التالي ▶️", f"{prefix}:{page + 1}"))
    rows = [row] if row else []
    if back_row:
        rows.append(back_row)
    return rows


# =====================================================
# المستخدمون والحالة
# =====================================================

def touch_user(chat_id, username, first_name):
    with cursor(commit=True) as cur:
        cur.execute("""
            INSERT INTO bot_users(chat_id, username, first_name)
            VALUES (%s, %s, %s)
            ON CONFLICT (chat_id) DO UPDATE
               SET username = EXCLUDED.username,
                   first_name = EXCLUDED.first_name,
                   last_seen = CURRENT_TIMESTAMP,
                   blocked = FALSE
            RETURNING (xmax = 0) AS inserted
        """, (str(chat_id), username or None, first_name or None))
        row = cur.fetchone()
    return bool(row and row["inserted"])


def set_state(chat_id, state, data=""):
    with cursor(commit=True) as cur:
        cur.execute("""
            INSERT INTO bot_state(chat_id, state, data, updated_at)
            VALUES (%s, %s, %s, CURRENT_TIMESTAMP)
            ON CONFLICT (chat_id) DO UPDATE
               SET state=EXCLUDED.state, data=EXCLUDED.data, updated_at=CURRENT_TIMESTAMP
        """, (str(chat_id), state, data))


def get_state(chat_id):
    with cursor() as cur:
        cur.execute(f"""
            SELECT state, data FROM bot_state
            WHERE chat_id=%s
              AND updated_at > CURRENT_TIMESTAMP - INTERVAL '{STATE_TTL_MINUTES} minutes'
        """, (str(chat_id),))
        row = cur.fetchone()
    return (row["state"], row["data"] or "") if row else (None, "")


def clear_state(chat_id):
    with cursor(commit=True) as cur:
        cur.execute("DELETE FROM bot_state WHERE chat_id=%s", (str(chat_id),))


# =====================================================
# واجهة الزبون
# =====================================================

def home_kb(admin=False):
    rows = [
        [btn("🛍️ تصفّح المتجر", "m:cats")],
        [btn("🔎 بحث", "m:search"), btn("📦 طلباتي", "m:orders:0")],
        [btn("💬 الدعم", "m:support"), btn("ℹ️ عن المتجر", "m:about")],
    ]
    if CTX.get("base"):
        rows.append([url_btn("💳 شحن المحفظة", CTX["base"] + "/wallet/deposit")])
    if admin:
        rows.append([btn("⚙️ لوحة الإدارة", "a:home")])
    return ik(rows)


def show_home(chat_id, message_id, first_name="", fresh=False):
    s = get_settings()
    name = f"، {esc(first_name)}" if first_name else ""
    text = f"👋 مرحباً{name}\n\n{esc(s['welcome_text'])}"
    if s.get("store_open") != "1":
        text += "\n\n🔒 المتجر مغلق مؤقتاً: يمكنك التصفح لكن استقبال الطلبات متوقف."
    kb = home_kb(is_admin(chat_id))
    if fresh:
        send_text(chat_id, text, kb)
    else:
        show(chat_id, message_id, text, kb)


def active_categories():
    with cursor() as cur:
        cur.execute("""
            SELECT category, COUNT(*) AS n FROM products
            WHERE active=TRUE GROUP BY category ORDER BY category
        """)
        return [(r["category"], r["n"]) for r in cur.fetchall()]


def show_categories(chat_id, message_id):
    cats = active_categories()
    if not cats:
        show(chat_id, message_id, "لا توجد منتجات منشورة حالياً. نعمل على إضافتها قريباً 🚀",
             ik([[btn("🏠 الرئيسية", "m:home")]]))
        return
    rows = [[btn(f"{name} ({n})", f"c:{i}")] for i, (name, n) in enumerate(cats)]
    rows.append([btn("🏠 الرئيسية", "m:home")])
    show(chat_id, message_id, "🛍️ <b>أقسام المتجر</b>\nاختر القسم الذي يناسبك:", ik(rows))


def show_products(chat_id, message_id, idx, page):
    cats = active_categories()
    if not (0 <= idx < len(cats)):
        return show_categories(chat_id, message_id)
    category = cats[idx][0]
    with cursor() as cur:
        cur.execute("SELECT COUNT(*) AS n FROM products WHERE active=TRUE AND category=%s", (category,))
        total = cur.fetchone()["n"]
        pages = max(1, -(-total // PER_PAGE))
        page = min(max(page, 0), pages - 1)
        cur.execute("""
            SELECT id, name, price, currency FROM products
            WHERE active=TRUE AND category=%s
            ORDER BY name LIMIT %s OFFSET %s
        """, (category, PER_PAGE, page * PER_PAGE))
        products = cur.fetchall()
    rows = [[btn(f"{p['name']} — {fmt_amount(p['price'])} {p['currency'] or 'DZD'}",
                 f"p:{p['id']}:{idx}:{page}")] for p in products]
    rows += pager(f"l:{idx}", page, pages, [btn("🔙 الأقسام", "m:cats"), btn("🏠", "m:home")])
    show(chat_id, message_id, f"📂 <b>{esc(category)}</b>\n{total} منتج متاح", ik(rows))


def show_product(chat_id, message_id, product_id, idx, page):
    with cursor() as cur:
        cur.execute("SELECT * FROM products WHERE id=%s AND active=TRUE", (product_id,))
        p = cur.fetchone()
    if not p:
        return "هذا المنتج لم يعد متاحاً."
    currency = p.get("currency") or "DZD"
    desc = (p.get("description") or "").strip()
    if desc.startswith("عنصر من الكتالوج التجاري"):
        desc = ""
    caption = (
        f"🛍️ <b>{esc(p['name'])}</b>\n"
        f"━━━━━━━━━━━━\n"
        f"📂 {esc(p['category'])}\n"
        f"💰 <b>{fmt_amount(p['price'])} {esc(currency)}</b>\n"
    )
    if desc:
        caption += f"\n{esc(desc[:550])}\n"
    caption += "\n✅ تسليم رقمي بعد التحقق من الدفع"
    back = f"l:{idx}:{page}" if idx != "s" else "m:cats"
    kb = ik([
        [btn("✅ اطلب الآن", f"o:{product_id}:{idx}:{page}")],
        [btn("🔙 رجوع", back), btn("🏠 الرئيسية", "m:home")],
    ])
    if message_id:
        tg("deleteMessage", {"chat_id": chat_id, "message_id": message_id})
    image = (p.get("image_url") or "").strip()
    if image.startswith("https://"):
        data = tg("sendPhoto", {
            "chat_id": chat_id, "photo": image, "caption": caption[:1000],
            "parse_mode": "HTML", "reply_markup": kb,
        })
        if data.get("ok"):
            return None
    send_text(chat_id, caption, kb)
    return None


def confirm_order(chat_id, message_id, product_id, idx, page):
    s = get_settings()
    if s.get("store_open") != "1":
        return "🔒 المتجر مغلق مؤقتاً. حاول لاحقاً."
    with cursor() as cur:
        cur.execute("SELECT name, price, currency, active FROM products WHERE id=%s", (product_id,))
        p = cur.fetchone()
    if not p or not p["active"]:
        return "هذا المنتج لم يعد متاحاً."
    currency = p["currency"] or "DZD"
    method = "PayPal" if currency == "USD" else "BaridiMob"
    text = (
        "🧾 <b>تأكيد الطلب</b>\n"
        "━━━━━━━━━━━━\n"
        f"المنتج: <b>{esc(p['name'])}</b>\n"
        f"المبلغ: <b>{fmt_amount(p['price'])} {esc(currency)}</b>\n"
        f"وسيلة الدفع: {method}\n\n"
        "بعد التأكيد سنرسل لك تعليمات الدفع. لا يُعتمد الدفع قبل التحقق من وصول المبلغ."
    )
    # الرسالة قد تكون صورة، لذلك نحذفها ونرسل رسالة نصية جديدة عبر show().
    kb = ik([
        [btn("✅ تأكيد الطلب", f"oc:{product_id}")],
        [btn("❌ إلغاء", f"p:{product_id}:{idx}:{page}")],
    ])
    if message_id:
        tg("deleteMessage", {"chat_id": chat_id, "message_id": message_id})
    send_text(chat_id, text, kb)
    return None


def place_order(chat_id, message_id, username, product_id):
    s = get_settings()
    if s.get("store_open") != "1":
        return "🔒 المتجر مغلق مؤقتاً. حاول لاحقاً."
    money = CTX["money"]
    order_id = None
    product = None
    duplicate = None
    with cursor(commit=True) as cur:
        cur.execute("SELECT name, price, currency, active FROM products WHERE id=%s", (product_id,))
        product = cur.fetchone()
        if not product or not product["active"]:
            return "هذا المنتج لم يعد متاحاً."
        cur.execute("""
            SELECT id FROM orders
            WHERE user_id=%s AND product=%s
              AND created_at > CURRENT_TIMESTAMP - INTERVAL '60 seconds'
            LIMIT 1
        """, (str(chat_id), product["name"]))
        recent = cur.fetchone()
        if recent:
            duplicate = recent["id"]
        else:
            try:
                total = money(product["price"])
            except ValueError:
                return "سعر المنتج غير صالح. تواصل مع الدعم."
            if total <= 0:
                return "هذا المنتج غير متاح للطلب حالياً."
            currency = product["currency"] or "DZD"
            method = "PayPal" if currency == "USD" else "BaridiMob"
            cur.execute("""
                INSERT INTO orders(user_id, username, product, total_amount, amount_paid,
                                   payment_status, currency, customer_payment_method)
                VALUES (%s, %s, %s, %s, 0, 'غير مدفوع', %s, %s)
                RETURNING id
            """, (str(chat_id), username or None, product["name"], total, currency, method))
            order_id = cur.fetchone()["id"]

    if duplicate:
        show(chat_id, message_id, f"طلبك رقم #{duplicate} مسجّل بالفعل ✅\nلا حاجة لإعادة الضغط.",
             ik([[btn("📦 تفاصيل الطلب", f"od:{duplicate}:0")]]))
        return None

    instructions = s["pay_paypal"] if method == "PayPal" else s["pay_baridimob"]
    text = (
        f"✅ <b>تم تسجيل طلبك رقم #{order_id}</b>\n"
        "━━━━━━━━━━━━\n"
        f"المنتج: {esc(product['name'])}\n"
        f"المبلغ: <b>{fmt_amount(total)} {esc(currency)}</b>\n"
        f"حالة الدفع: ⏳ غير مدفوع\n\n"
        f"💳 <b>تعليمات الدفع ({method})</b>\n{esc(instructions)}\n\n"
        "⚠️ لا ترسل كلمات مرور أو رموز تحقق. صورة الإيصال وحدها لا تُعد دليل استلام؛ "
        "نعتمد الدفع بعد التحقق من الحساب."
    )
    show(chat_id, message_id, text, ik([
        [btn("📦 تفاصيل الطلب", f"od:{order_id}:0")],
        [btn("💬 تواصل مع الدعم", "m:support"), btn("🏠", "m:home")],
    ]))
    if CTX.get("admin"):
        send_text(CTX["admin"], (
            f"📦 <b>طلب جديد #{order_id}</b>\n"
            f"الزبون: {esc('@' + username if username else 'بدون اسم مستخدم')}\n"
            f"المنتج: {esc(product['name'])}\n"
            f"المبلغ: {fmt_amount(total)} {esc(currency)}\n"
            f"Telegram ID: <code>{chat_id}</code>"
        ), ik([
            [btn("✅ قبول", f"a:st:{order_id}:proc:new:0"), btn("❌ رفض", f"a:st:{order_id}:rej:new:0")],
            [btn("📋 التفاصيل", f"a:o:{order_id}:new:0")],
        ]))
    return None


def show_orders(chat_id, message_id, page):
    with cursor() as cur:
        cur.execute("SELECT COUNT(*) AS n FROM orders WHERE user_id=%s", (str(chat_id),))
        total = cur.fetchone()["n"]
        if total == 0:
            show(chat_id, message_id, "📦 ليس لديك طلبات بعد.\nابدأ بتصفح المتجر!",
                 ik([[btn("🛍️ تصفّح المتجر", "m:cats")], [btn("🏠 الرئيسية", "m:home")]]))
            return
        pages = max(1, -(-total // PER_PAGE))
        page = min(max(page, 0), pages - 1)
        cur.execute("""
            SELECT id, product, status, payment_status, total_amount, currency
            FROM orders WHERE user_id=%s ORDER BY id DESC LIMIT %s OFFSET %s
        """, (str(chat_id), PER_PAGE, page * PER_PAGE))
        orders = cur.fetchall()
    rows = [[btn(f"{STATUS_ICON.get(o['status'], '•')} #{o['id']} · {o['product'][:28]}",
                 f"od:{o['id']}:{page}")] for o in orders]
    rows += pager("m:orders", page, pages, [btn("🏠 الرئيسية", "m:home")])
    show(chat_id, message_id, f"📦 <b>طلباتي</b> ({total})\nاختر طلباً لعرض تفاصيله:", ik(rows))


def show_order(chat_id, message_id, order_id, page):
    with cursor() as cur:
        cur.execute("""
            SELECT o.*, d.status AS d_status, d.delivery_content
            FROM orders o LEFT JOIN deliveries d ON d.order_id=o.id
            WHERE o.id=%s AND o.user_id=%s
        """, (order_id, str(chat_id)))
        o = cur.fetchone()
    if not o:
        return "الطلب غير موجود."
    currency = o.get("currency") or "DZD"
    paid = o.get("verified_amount_paid") or 0
    text = (
        f"📋 <b>الطلب #{o['id']}</b>\n"
        "━━━━━━━━━━━━\n"
        f"المنتج: {esc(o['product'])}\n"
        f"الإجمالي: {fmt_amount(o['total_amount']) if o['total_amount'] is not None else 'غير محدد'} {esc(currency)}\n"
        f"المدفوع المؤكد: {fmt_amount(paid)} {esc(currency)}\n"
        f"حالة الطلب: {STATUS_ICON.get(o['status'], '')} {esc(o['status'])}\n"
        f"حالة الدفع: {PAY_ICON.get(o['payment_status'], '')} {esc(o['payment_status'])}\n"
        f"التاريخ: {o['created_at']:%Y-%m-%d %H:%M}"
    )
    fully_paid = o.get("total_amount") is not None and paid >= o["total_amount"]
    if o.get("delivery_content") and o.get("d_status") == "تم الإرسال" and fully_paid:
        text += f"\n\n🎉 <b>بيانات التسليم</b>\n<code>{esc(o['delivery_content'])}</code>"
    elif o["status"] == "جديد":
        text += "\n\n⏳ طلبك قيد المراجعة وسنوافيك بالتحديثات هنا."
    kb = ik([
        [btn("💬 استفسار عن هذا الطلب", "m:support")],
        [btn("🔙 طلباتي", f"m:orders:{page}"), btn("🏠", "m:home")],
    ])
    show(chat_id, message_id, text, kb)
    return None


def search_products(chat_id, text):
    query = text.strip()[:60]
    pattern = like_pattern(query)
    with cursor() as cur:
        cur.execute("""
            SELECT id, name, price, currency FROM products
            WHERE active=TRUE AND (name ILIKE %s OR description ILIKE %s
                                   OR category ILIKE %s OR sku ILIKE %s)
            ORDER BY name LIMIT 10
        """, (pattern, pattern, pattern, pattern))
        found = cur.fetchall()
    if not found:
        send_text(chat_id, f"🔎 لا نتائج لـ «{esc(query)}».\nجرّب كلمة أخرى أو تصفّح الأقسام.",
                  ik([[btn("🛍️ تصفّح الأقسام", "m:cats")]]))
        return
    rows = [[btn(f"{p['name']} — {fmt_amount(p['price'])} {p['currency'] or 'DZD'}",
                 f"p:{p['id']}:s:0")] for p in found]
    rows.append([btn("🏠 الرئيسية", "m:home")])
    send_text(chat_id, f"🔎 نتائج «{esc(query)}»:", ik(rows))


def forward_support(chat_id, username, first_name, text):
    with cursor(commit=True) as cur:
        cur.execute("""
            INSERT INTO support_messages(chat_id, username, direction, message)
            VALUES (%s, %s, 'in', %s)
        """, (str(chat_id), username or None, text[:3000]))
    if CTX.get("admin"):
        who = f"{esc(first_name or '')} {esc('@' + username) if username else ''}".strip()
        send_text(CTX["admin"], (
            "💬 <b>رسالة دعم جديدة</b>\n"
            f"من: {who} (<code>{chat_id}</code>)\n\n{esc(text[:3000])}"
        ), ik([[btn("↩️ رد", f"a:rp:{chat_id}")]]))


# =====================================================
# إشعار الزبون عند تغيّر حالة الطلب
# =====================================================

STATUS_MESSAGES = {
    "قيد المعالجة": "⚙️ طلبك رقم #{id} قيد المعالجة الآن.",
    "مكتمل": "🎉 تم إكمال طلبك رقم #{id}. إن كانت هناك بيانات تسليم ستجدها في تفاصيل الطلب.",
    "مرفوض": "❌ تعذّر تنفيذ طلبك رقم #{id}. للاستفسار تواصل مع الدعم.",
}


def notify_order_status(order_id, new_status):
    template = STATUS_MESSAGES.get(new_status)
    if not template:
        return False
    try:
        with cursor() as cur:
            cur.execute("SELECT user_id, product FROM orders WHERE id=%s", (order_id,))
            o = cur.fetchone()
        if not o or not str(o["user_id"]).isdigit():
            return False
        text = template.format(id=order_id) + f"\n{esc(o['product'])}"
        data = send_text(o["user_id"], text, ik([[btn("📋 تفاصيل الطلب", f"od:{order_id}:0")]]))
        return bool(data.get("ok"))
    except Exception:
        log.exception("notify_order_status failed")
        return False


STATUS_RULES = {
    "proc": ("قيد المعالجة", "status='جديد'"),
    "done": ("مكتمل", "status='قيد المعالجة' AND payment_status='مدفوع بالكامل'"),
    "rej": ("مرفوض", "status IN ('جديد','قيد المعالجة')"),
}


def set_order_status(order_id, code):
    """تغيير حالة الطلب بقواعد آمنة. يرجع (نجح؟، رسالة). يُستخدم من البوت ومن لوحة الويب."""
    rule = STATUS_RULES.get(code)
    if not rule:
        return False, "إجراء غير معروف."
    new_status, condition = rule
    with cursor(commit=True) as cur:
        # `condition` ثابت داخل الكود وليس من المستخدم.
        cur.execute(f"UPDATE orders SET status=%s WHERE id=%s AND {condition} RETURNING id",
                    (new_status, order_id))
        if cur.fetchone():
            changed = True
        else:
            changed = False
            cur.execute("SELECT status, payment_status FROM orders WHERE id=%s", (order_id,))
            current = cur.fetchone()
    if changed:
        notify_order_status(order_id, new_status)
        return True, f"تم تغيير حالة الطلب #{order_id} إلى «{new_status}»."
    if not current:
        return False, "الطلب غير موجود."
    if code == "done" and current["payment_status"] != "مدفوع بالكامل":
        return False, "لا يمكن إكمال الطلب قبل تأكيد الدفع بالكامل."
    return False, f"لا يمكن تنفيذ الإجراء. الحالة الحالية: {current['status']}."


# =====================================================
# الإذاعة
# =====================================================

def start_broadcast(text, created_by="bot"):
    with cursor(commit=True) as cur:
        cur.execute("SELECT COUNT(*) AS n FROM bot_users WHERE NOT blocked")
        total = cur.fetchone()["n"]
        cur.execute("INSERT INTO broadcasts(text, total, created_by) VALUES (%s,%s,%s) RETURNING id",
                    (text, total, created_by))
        bid = cur.fetchone()["id"]
    threading.Thread(target=_run_broadcast, args=(bid, text), daemon=True).start()
    return bid, total


def _run_broadcast(bid, text):
    sent = failed = 0
    try:
        with cursor() as cur:
            cur.execute("SELECT chat_id FROM bot_users WHERE NOT blocked ORDER BY joined_at")
            ids = [r["chat_id"] for r in cur.fetchall()]
        for i, chat_id in enumerate(ids, 1):
            data = send_text(chat_id, f"📣 {esc(text)}", ik([[btn("🛍️ تصفّح المتجر", "m:cats")]]))
            if data.get("ok"):
                sent += 1
            else:
                failed += 1
            time.sleep(0.06)
            if i % 25 == 0:
                _update_broadcast(bid, sent, failed, "جارٍ الإرسال")
        _update_broadcast(bid, sent, failed, "اكتملت")
    except Exception:
        log.exception("broadcast failed")
        _update_broadcast(bid, sent, failed, "تعثّرت")
    if CTX.get("admin"):
        send_text(CTX["admin"], f"📣 انتهت الإذاعة #{bid}\n✅ وصلت: {sent}\n⚠️ فشلت: {failed}")


def _update_broadcast(bid, sent, failed, status):
    try:
        with cursor(commit=True) as cur:
            cur.execute("UPDATE broadcasts SET sent=%s, failed=%s, status=%s WHERE id=%s",
                        (sent, failed, status, bid))
    except Exception:
        log.exception("broadcast update failed")


# =====================================================
# لوحة الإدارة داخل التلغرام
# =====================================================

def admin_stats():
    with cursor() as cur:
        cur.execute("""
            SELECT COUNT(*) AS total,
                   COUNT(*) FILTER (WHERE joined_at::date = CURRENT_DATE) AS today,
                   COUNT(*) FILTER (WHERE blocked) AS blocked
            FROM bot_users
        """)
        users = cur.fetchone()
        cur.execute("""
            SELECT COUNT(*) AS total,
                   COUNT(*) FILTER (WHERE created_at::date = CURRENT_DATE) AS today,
                   COUNT(*) FILTER (WHERE status='جديد') AS new,
                   COUNT(*) FILTER (WHERE status='قيد المعالجة') AS proc,
                   COUNT(*) FILTER (WHERE payment_status='غير مدفوع' AND status<>'مرفوض') AS unpaid
            FROM orders
        """)
        orders = cur.fetchone()
        cur.execute("""
            SELECT currency, COALESCE(SUM(amount),0) AS s FROM payment_transactions
            WHERE verified=TRUE AND amount>0
              AND date_trunc('month', created_at)=date_trunc('month', CURRENT_DATE)
            GROUP BY currency
        """)
        revenue = {r["currency"]: r["s"] for r in cur.fetchall()}
        cur.execute("SELECT COUNT(*) AS n FROM products WHERE active=TRUE")
        active_products = cur.fetchone()["n"]
        cur.execute("SELECT COUNT(*) AS n FROM support_messages WHERE direction='in' AND NOT handled")
        support = cur.fetchone()["n"]
    return users, orders, revenue, active_products, support


def admin_panel(chat_id, message_id):
    users, orders, revenue, active_products, support = admin_stats()
    s = get_settings()
    is_open = s.get("store_open") == "1"
    text = (
        "⚙️ <b>لوحة إدارة Global Digital Shop</b>\n"
        "━━━━━━━━━━━━\n"
        f"🏪 المتجر: {'🟢 مفتوح' if is_open else '🔴 مغلق'}\n"
        f"👥 الزبائن: {users['total']} (جدد اليوم {users['today']})\n"
        f"📦 الطلبات: {orders['total']} (اليوم {orders['today']})\n"
        f"🆕 جديدة: {orders['new']}  ·  ⚙️ قيد المعالجة: {orders['proc']}\n"
        f"⏳ بانتظار الدفع: {orders['unpaid']}\n"
        f"💰 إيراد الشهر المؤكد: {fmt_amount(revenue.get('DZD', 0))} DZD"
        f" · {fmt_amount(revenue.get('USD', 0))} USD\n"
        f"🛍️ منتجات منشورة: {active_products}\n"
        f"💬 رسائل دعم غير معالجة: {support}"
    )
    rows = [
        [btn(f"🆕 جديدة ({orders['new']})", "a:ol:new:0"), btn(f"⚙️ المعالجة ({orders['proc']})", "a:ol:proc:0")],
        [btn(f"⏳ غير مدفوعة ({orders['unpaid']})", "a:ol:unpaid:0"), btn("📦 كل الطلبات", "a:ol:all:0")],
        [btn("🛍️ المنتجات", "a:pl:0"), btn(f"💬 الدعم ({support})", "a:sup")],
        [btn("📣 إذاعة", "a:bc"), btn("👥 الزبائن", "a:us")],
        [btn("🔒 إغلاق المتجر" if is_open else "🔓 فتح المتجر", "a:store"), btn("🔄 تحديث", "a:home")],
    ]
    if CTX.get("base"):
        rows.append([url_btn("🖥️ لوحة الويب", CTX["base"] + "/admin")])
    rows.append([btn("🏠 واجهة الزبون", "m:home")])
    show(chat_id, message_id, text, ik(rows))


ORDER_FILTERS = {
    "new": ("status='جديد'", "🆕 الطلبات الجديدة"),
    "proc": ("status='قيد المعالجة'", "⚙️ قيد المعالجة"),
    "unpaid": ("payment_status='غير مدفوع' AND status<>'مرفوض'", "⏳ بانتظار الدفع"),
    "all": ("TRUE", "📦 كل الطلبات"),
}


def admin_orders(chat_id, message_id, flt, page):
    condition, title = ORDER_FILTERS.get(flt, ORDER_FILTERS["all"])
    with cursor() as cur:
        cur.execute(f"SELECT COUNT(*) AS n FROM orders WHERE {condition}")
        total = cur.fetchone()["n"]
        pages = max(1, -(-total // ADMIN_PER_PAGE))
        page = min(max(page, 0), pages - 1)
        cur.execute(f"""
            SELECT id, product, status, payment_status, username, user_id
            FROM orders WHERE {condition} ORDER BY id DESC LIMIT %s OFFSET %s
        """, (ADMIN_PER_PAGE, page * ADMIN_PER_PAGE))
        rows_db = cur.fetchall()
    rows = [[btn(f"{STATUS_ICON.get(o['status'], '•')}{PAY_ICON.get(o['payment_status'], '')} "
                 f"#{o['id']} · {o['product'][:26]}", f"a:o:{o['id']}:{flt}:{page}")] for o in rows_db]
    rows += pager(f"a:ol:{flt}", page, pages, [btn("🔙 اللوحة", "a:home")])
    text = f"<b>{title}</b>\nالعدد: {total}" if total else f"<b>{title}</b>\nلا توجد طلبات."
    show(chat_id, message_id, text, ik(rows))


def admin_order(chat_id, message_id, order_id, flt, page):
    with cursor() as cur:
        cur.execute("SELECT * FROM orders WHERE id=%s", (order_id,))
        o = cur.fetchone()
    if not o:
        return "الطلب غير موجود."
    currency = o.get("currency") or "DZD"
    text = (
        f"📋 <b>الطلب #{o['id']}</b>\n"
        "━━━━━━━━━━━━\n"
        f"المنتج: {esc(o['product'])}\n"
        f"الزبون: {esc('@' + o['username']) if o.get('username') else esc(o.get('customer_name') or '—')}"
        f" (<code>{esc(o['user_id'])}</code>)\n"
        f"الإجمالي: {fmt_amount(o['total_amount']) if o['total_amount'] is not None else 'غير محدد'} {esc(currency)}\n"
        f"المدفوع المؤكد: {fmt_amount(o.get('verified_amount_paid') or 0)} {esc(currency)}\n"
        f"الحالة: {STATUS_ICON.get(o['status'], '')} {esc(o['status'])}\n"
        f"الدفع: {PAY_ICON.get(o['payment_status'], '')} {esc(o['payment_status'])}\n"
        f"التاريخ: {o['created_at']:%Y-%m-%d %H:%M}\n\n"
        "ℹ️ تأكيد الدفع وتسليم البيانات يتمان من لوحة الويب."
    )
    actions = []
    if o["status"] == "جديد":
        actions.append([btn("⚙️ قبول", f"a:st:{order_id}:proc:{flt}:{page}"),
                        btn("❌ رفض", f"a:st:{order_id}:rej:{flt}:{page}")])
    elif o["status"] == "قيد المعالجة":
        actions.append([btn("✅ إكمال", f"a:st:{order_id}:done:{flt}:{page}"),
                        btn("❌ رفض", f"a:st:{order_id}:rej:{flt}:{page}")])
    if str(o["user_id"]).isdigit():
        actions.append([btn("✉️ مراسلة الزبون", f"a:rp:{o['user_id']}")])
    nav = [btn("🔙 القائمة", f"a:ol:{flt}:{page}")]
    if CTX.get("base"):
        nav.append(url_btn("🧾 الفاتورة", f"{CTX['base']}/admin/invoices/{order_id}"))
    actions.append(nav)
    show(chat_id, message_id, text, ik(actions))
    return None


def admin_products(chat_id, message_id, page):
    with cursor() as cur:
        cur.execute("SELECT COUNT(*) AS n, COUNT(*) FILTER (WHERE active) AS a FROM products")
        counts = cur.fetchone()
        total = counts["n"]
        pages = max(1, -(-total // 8))
        page = min(max(page, 0), pages - 1)
        cur.execute("""
            SELECT id, name, price, currency, active FROM products
            ORDER BY active DESC, id LIMIT 8 OFFSET %s
        """, (page * 8,))
        products = cur.fetchall()
    rows = [[btn(f"{'🟢' if p['active'] else '⚪'} {p['name'][:24]} · {fmt_amount(p['price'])} {p['currency'] or 'DZD'}",
                 f"a:pt:{p['id']}:{page}")] for p in products]
    rows += pager("a:pl", page, pages, [btn("🔙 اللوحة", "a:home")])
    text = (f"🛍️ <b>المنتجات</b>\nالكل: {total} · منشور: {counts['a']}\n"
            "اضغط على منتج لتبديل نشره/إخفائه.\n"
            "(النشر يتطلب سعراً موجباً ورابط مورد — عدّلهما من لوحة الويب)")
    show(chat_id, message_id, text, ik(rows))


def admin_toggle_product(product_id):
    with cursor(commit=True) as cur:
        cur.execute("SELECT active, price, supplier_url FROM products WHERE id=%s FOR UPDATE", (product_id,))
        p = cur.fetchone()
        if not p:
            return "المنتج غير موجود."
        if not p["active"]:
            try:
                price = CTX["money"](p["price"])
            except ValueError:
                price = 0
            if price <= 0 or not (p["supplier_url"] or "").strip():
                return "لا يمكن النشر قبل تحديد سعر موجب ورابط مورد (من لوحة الويب)."
        new_active = not p["active"]
        cur.execute("""
            UPDATE products SET active=%s, listing_status=%s, availability_status=%s WHERE id=%s
        """, (new_active, "منشور" if new_active else "مسودة - غير منشور",
              "متاح" if new_active else "قيد التحقق", product_id))
    return None


def admin_users(chat_id, message_id):
    with cursor() as cur:
        cur.execute("""
            SELECT first_name, username, chat_id, joined_at FROM bot_users
            ORDER BY joined_at DESC LIMIT 10
        """)
        recent = cur.fetchall()
        cur.execute("SELECT COUNT(*) AS n, COUNT(*) FILTER (WHERE blocked) AS b FROM bot_users")
        c = cur.fetchone()
    lines = [f"• {esc(u['first_name'] or '—')} {esc('@' + u['username']) if u['username'] else ''} "
             f"· {u['joined_at']:%m-%d}" for u in recent]
    text = (f"👥 <b>الزبائن</b>\nالإجمالي: {c['n']} · حظروا البوت: {c['b']}\n\n"
            "<b>آخر المنضمين:</b>\n" + ("\n".join(lines) or "—"))
    show(chat_id, message_id, text, ik([[btn("🔙 اللوحة", "a:home")]]))


def admin_support(chat_id, message_id):
    with cursor() as cur:
        cur.execute("""
            SELECT id, chat_id, username, message, created_at FROM support_messages
            WHERE direction='in' AND NOT handled ORDER BY id DESC LIMIT 5
        """)
        items = cur.fetchall()
    if not items:
        show(chat_id, message_id, "💬 لا توجد رسائل دعم غير معالجة ✅", ik([[btn("🔙 اللوحة", "a:home")]]))
        return
    rows = []
    lines = []
    for m in items:
        who = esc('@' + m['username']) if m['username'] else m['chat_id']
        lines.append(f"<b>{who}</b> · {m['created_at']:%m-%d %H:%M}\n{esc(m['message'][:200])}")
        rows.append([btn(f"↩️ رد على {('@' + m['username']) if m['username'] else m['chat_id']}",
                         f"a:rp:{m['chat_id']}")])
    rows.append([btn("🔙 اللوحة", "a:home")])
    show(chat_id, message_id, "💬 <b>رسائل الدعم</b>\n\n" + "\n\n".join(lines), ik(rows))


def admin_callback(chat_id, message_id, data):
    parts = data.split(":")
    action = parts[1] if len(parts) > 1 else "home"

    if action == "home":
        clear_state(chat_id)
        admin_panel(chat_id, message_id)
    elif action == "ol":
        admin_orders(chat_id, message_id, parts[2], to_int(parts[3]))
    elif action == "o":
        return admin_order(chat_id, message_id, to_int(parts[2]), parts[3], to_int(parts[4]))
    elif action == "st":
        order_id, code, flt, page = to_int(parts[2]), parts[3], parts[4], to_int(parts[5])
        ok, message = set_order_status(order_id, code)
        if not ok:
            return message
        admin_order(chat_id, message_id, order_id, flt, page)
        return "✅ تم. أُشعر الزبون."
    elif action == "pl":
        admin_products(chat_id, message_id, to_int(parts[2]))
    elif action == "pt":
        problem = admin_toggle_product(to_int(parts[2]))
        if problem:
            return problem
        admin_products(chat_id, message_id, to_int(parts[3]))
    elif action == "us":
        admin_users(chat_id, message_id)
    elif action == "sup":
        admin_support(chat_id, message_id)
    elif action == "store":
        s = get_settings()
        set_setting("store_open", "0" if s.get("store_open") == "1" else "1")
        admin_panel(chat_id, message_id)
    elif action == "rp":
        target = parts[2]
        set_state(chat_id, f"reply:{target}")
        show(chat_id, message_id,
             f"✍️ اكتب ردّك الآن وسأرسله للزبون (<code>{esc(target)}</code>).\nللإلغاء: /cancel",
             ik([[btn("إلغاء", "a:home")]]))
    elif action == "bc":
        set_state(chat_id, "bc")
        show(chat_id, message_id, "📣 اكتب نص الإذاعة الآن (سيصل لكل الزبائن).\nللإلغاء: /cancel",
             ik([[btn("إلغاء", "a:home")]]))
    elif action == "bcy":
        state, text = get_state(chat_id)
        if state != "bc_confirm" or not text:
            return "انتهت صلاحية المعاينة. ابدأ من جديد."
        clear_state(chat_id)
        bid, total = start_broadcast(text, "telegram-admin")
        show(chat_id, message_id, f"🚀 بدأت الإذاعة #{bid} إلى {total} زبون. سأخبرك عند الانتهاء.",
             ik([[btn("🔙 اللوحة", "a:home")]]))
    return None


# =====================================================
# معالجة الرسائل النصية
# =====================================================

def handle_admin_state(chat_id, text, state, state_data):
    """حالات الإدارة: رد على زبون / كتابة إذاعة. يرجع True إن عالجها."""
    if text == "/cancel":
        clear_state(chat_id)
        send_text(chat_id, "تم الإلغاء.", ik([[btn("⚙️ اللوحة", "a:home")]]))
        return True
    if state and state.startswith("reply:"):
        target = state.split(":", 1)[1]
        data = send_text(target, f"💬 <b>رد من فريق المتجر</b>\n\n{esc(text)}",
                         ik([[btn("💬 متابعة المحادثة", "m:support")]]))
        if data.get("ok"):
            with cursor(commit=True) as cur:
                cur.execute("""
                    INSERT INTO support_messages(chat_id, direction, message, handled)
                    VALUES (%s, 'out', %s, TRUE)
                """, (target, text[:3000]))
                cur.execute("UPDATE support_messages SET handled=TRUE WHERE chat_id=%s AND direction='in'",
                            (target,))
            clear_state(chat_id)
            send_text(chat_id, "✅ تم إرسال الرد.", ik([[btn("⚙️ اللوحة", "a:home")]]))
        else:
            send_text(chat_id, "⚠️ تعذّر الإرسال (ربما حظر الزبون البوت). اكتب ردّاً آخر أو /cancel")
        return True
    if state == "bc":
        set_state(chat_id, "bc_confirm", text[:3500])
        with cursor() as cur:
            cur.execute("SELECT COUNT(*) AS n FROM bot_users WHERE NOT blocked")
            n = cur.fetchone()["n"]
        send_text(chat_id, f"👀 <b>معاينة الإذاعة</b> (ستصل إلى {n} زبون):\n\n📣 {esc(text)}",
                  ik([[btn("🚀 إرسال الآن", "a:bcy")], [btn("إلغاء", "a:home")]]))
        return True
    return False


MENU_ALIASES = {
    "🛍️ المتجر": "cats", "🛍️ المنتجات": "cats",
    "📦 طلباتي": "orders",
    "🔎 بحث": "search",
    "💬 الدعم": "support", "📞 التواصل": "support",
    "🏠 القائمة الرئيسية": "home",
    "💳 شحن المحفظة": "wallet",
}


def prompt_search(chat_id, message_id=None):
    set_state(chat_id, "search")
    show(chat_id, message_id, "🔎 اكتب اسم المنتج أو الخدمة التي تبحث عنها:",
         ik([[btn("إلغاء", "m:home")]]))


def prompt_support(chat_id, message_id=None):
    s = get_settings()
    set_state(chat_id, "support")
    show(chat_id, message_id,
         "💬 <b>الدعم</b>\nاكتب رسالتك الآن وسنرد عليك هنا في أقرب وقت.\n"
         f"🕘 ساعات الدعم: {esc(s['support_hours'])}",
         ik([[btn("إلغاء", "m:home")]]))


def handle_message(msg):
    chat = msg.get("chat") or {}
    if chat.get("type") != "private":
        return True  # نتجاهل المجموعات
    chat_id = chat["id"]
    frm = msg.get("from") or {}
    username = frm.get("username") or ""
    first_name = frm.get("first_name") or ""
    text = (msg.get("text") or "").strip()
    admin = is_admin(chat_id)

    touch_user(chat_id, username, first_name)

    # أوامر الإدارة القديمة (/add /price ...) تبقى تعمل عبر app.py القديم.
    if admin and text.startswith("/") and text.split()[0] not in (
        "/start", "/admin", "/panel", "/cancel", "/menu", "/search", "/orders", "/support"
    ):
        return False
    if admin and text in ("📦 الطلبات", "💰 المحفظة", "ℹ️ تعليمات الإدارة", "➕ إضافة منتج"):
        return False

    if not text:
        send_text(chat_id, "أرسل رسالة نصية من فضلك 🙏", home_kb(admin))
        return True

    state, state_data = get_state(chat_id)

    if admin and (state or text == "/cancel"):
        if state in ("bc", "bc_confirm") or (state and state.startswith("reply:")) or text == "/cancel":
            if handle_admin_state(chat_id, text, state, state_data):
                return True

    if text in ("/admin", "/panel") and admin:
        clear_state(chat_id)
        admin_panel(chat_id, None)
        return True

    if text in ("/start", "/menu") or MENU_ALIASES.get(text) == "home":
        clear_state(chat_id)
        if text == "/start":
            send_text(chat_id, "✨", reply_keyboard())
        show_home(chat_id, None, first_name, fresh=True)
        return True

    if text == "/cancel":
        clear_state(chat_id)
        show_home(chat_id, None, first_name, fresh=True)
        return True

    action = MENU_ALIASES.get(text) or {"/search": "search", "/orders": "orders", "/support": "support"}.get(text)
    if action == "cats":
        clear_state(chat_id)
        show_categories(chat_id, None)
    elif action == "orders":
        clear_state(chat_id)
        show_orders(chat_id, None, 0)
    elif action == "search":
        prompt_search(chat_id)
    elif action == "support":
        prompt_support(chat_id)
    elif action == "wallet":
        base = CTX.get("base", "")
        send_text(chat_id,
                  "💳 <b>شحن المحفظة</b>\nأرسل طلب الشحن من الرابط التالي. لا يُضاف رصيد قبل أن تتحقق "
                  "الإدارة من وصول المبلغ فعلياً.",
                  ik([[url_btn("فتح صفحة الشحن", base + "/wallet/deposit")]]) if base else None)
    elif state == "support":
        clear_state(chat_id)
        forward_support(chat_id, username, first_name, text)
        send_text(chat_id, "✅ وصلتنا رسالتك وسنرد عليك هنا قريباً.", ik([[btn("🏠 الرئيسية", "m:home")]]))
    elif state == "search":
        clear_state(chat_id)
        search_products(chat_id, text)
    elif text == "🌐 اللغة":
        send_text(chat_id, "اللغة العربية متاحة حالياً 🇩🇿")
    elif len(text) >= 2 and not text.startswith("/"):
        search_products(chat_id, text)  # أي نص حر يُعامل كبحث
    else:
        show_home(chat_id, None, first_name, fresh=True)
    return True


def customer_callback(chat_id, message_id, frm, data):
    parts = data.split(":")
    kind = parts[0]
    username = frm.get("username") or ""
    first_name = frm.get("first_name") or ""

    if kind == "x":
        return None
    if kind == "m":
        sub = parts[1] if len(parts) > 1 else "home"
        if sub == "home":
            clear_state(chat_id)
            show_home(chat_id, message_id, first_name)
        elif sub == "cats":
            show_categories(chat_id, message_id)
        elif sub == "orders":
            show_orders(chat_id, message_id, to_int(parts[2]) if len(parts) > 2 else 0)
        elif sub == "search":
            prompt_search(chat_id, message_id)
        elif sub == "support":
            prompt_support(chat_id, message_id)
        elif sub == "about":
            s = get_settings()
            show(chat_id, message_id,
                 f"ℹ️ <b>عن المتجر</b>\n{esc(s['about_text'])}\n\n🕘 الدعم: {esc(s['support_hours'])}",
                 ik([[btn("💬 تواصل معنا", "m:support")], [btn("🏠 الرئيسية", "m:home")]]))
    elif kind == "c":
        show_products(chat_id, message_id, to_int(parts[1]), 0)
    elif kind == "l":
        show_products(chat_id, message_id, to_int(parts[1]), to_int(parts[2]))
    elif kind == "p":
        idx = parts[2] if len(parts) > 2 else "s"
        idx = idx if idx == "s" else to_int(idx)
        return show_product(chat_id, message_id, to_int(parts[1]), idx, to_int(parts[3]) if len(parts) > 3 else 0)
    elif kind == "o":
        idx = parts[2] if len(parts) > 2 else "s"
        idx = idx if idx == "s" else to_int(idx)
        return confirm_order(chat_id, message_id, to_int(parts[1]), idx, to_int(parts[3]) if len(parts) > 3 else 0)
    elif kind == "oc":
        return place_order(chat_id, message_id, username, to_int(parts[1]))
    elif kind == "od":
        return show_order(chat_id, message_id, to_int(parts[1]), to_int(parts[2]) if len(parts) > 2 else 0)
    return None


def handle_callback(query):
    data = query.get("data") or ""
    if data.split(":", 1)[0] not in ("m", "c", "l", "p", "o", "oc", "od", "a", "x"):
        return False  # أزرار قديمة (cat:/prod:/order:) يعالجها app.py القديم
    message = query.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")
    message_id = message.get("message_id")
    frm = query.get("from") or {}
    alert = None
    try:
        if chat_id:
            touch_user(chat_id, frm.get("username"), frm.get("first_name"))
            if data.startswith("a:"):
                alert = admin_callback(chat_id, message_id, data) if is_admin(chat_id) else "غير مصرّح."
            else:
                alert = customer_callback(chat_id, message_id, frm, data)
    except Exception:
        log.exception("callback failed: %s", data)
        alert = "حدث خطأ مؤقت. حاول مرة أخرى."
    finally:
        payload = {"callback_query_id": query.get("id")}
        if alert:
            payload.update(text=alert[:190], show_alert=True)
        tg("answerCallbackQuery", payload, timeout=10)
    return True


def handle_update(update):
    """نقطة الدخول من الـ webhook. ترجع True إذا عالج البوت الجديد التحديث."""
    if "callback_query" in update:
        return handle_callback(update["callback_query"])
    message = update.get("message")
    if message:
        return handle_message(message)
    return False


def bot_commands():
    return [
        {"command": "start", "description": "بدء الاستخدام"},
        {"command": "menu", "description": "القائمة الرئيسية"},
        {"command": "search", "description": "بحث عن منتج"},
        {"command": "orders", "description": "طلباتي"},
        {"command": "support", "description": "تواصل مع الدعم"},
        {"command": "cancel", "description": "إلغاء العملية الحالية"},
    ]
