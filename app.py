"""Global Digital Shop - متجر تيليغرام، واجهة ويب، ولوحة إدارة (ملف واحد)."""
import logging
import os
import zlib
import struct
import json
import re
import psycopg2
import requests
import secrets
import time

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from flask import Flask, abort, jsonify, redirect, render_template, request, session
from functools import lru_cache, wraps
from html import escape
from jinja2 import DictLoader
from psycopg2.extras import RealDictCursor


# =====================================================
# 1) الإعدادات
# =====================================================

SECRET_KEY = os.getenv("SECRET_KEY")
if not SECRET_KEY:
    raise RuntimeError(
        "SECRET_KEY is missing. Configure a permanent SECRET_KEY in Render."
    )

COOKIE_SECURE = os.getenv("COOKIE_SECURE", "true").lower() == "true"

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_CHAT_ID = str(os.getenv("ADMIN_CHAT_ID", ""))
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")
DATABASE_URL = os.getenv("DATABASE_URL", "")
CRON_SECRET = os.getenv("CRON_SECRET", "")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")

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

PAYMENT_METHODS = [
    "BaridiMob",
    "CCP",
    "تحويل بنكي",
    "بطاقة بنكية",
    "PayPal",
    "Wise",
    "نقداً",
    "أخرى"
]


# ---------- إعدادات الواجهة (اختيارية، تُضبط من Render) ----------
STORE_NAME = "Global Digital Shop"
BOT_USERNAME = os.getenv("BOT_USERNAME", "").strip().lstrip("@")
SUPPORT_USERNAME = os.getenv("SUPPORT_USERNAME", "").strip().lstrip("@")
PAYMENT_INFO = os.getenv("PAYMENT_INFO", "").strip().replace("\\n", "\n")

CATEGORY_ICONS = dict(zip(CATEGORIES, ["🤖", "🎨", "🌐", "📈", "🎓", "🎬", "🎮", "💼"]))
ORDER_STATUS_ICONS = {"جديد": "🕐", "قيد المعالجة": "⚙️", "مكتمل": "✅", "مرفوض": "❌"}
PAYMENT_ICONS = {"غير مدفوع": "🔴", "دفع جزئي": "🟡", "مدفوع بالكامل": "🟢", "غير محدد": "⚪"}


# =====================================================
# 2) دوال مساعدة
# =====================================================

def safe_equal(a, b):
    """Constant-time comparison that is safe for non-ASCII text.

    FIX: secrets.compare_digest raises TypeError for str values that
    contain non-ASCII characters (for example an Arabic password).
    """
    return secrets.compare_digest(
        str(a or "").encode("utf-8"),
        str(b or "").encode("utf-8")
    )


def money(value):
    try:
        amount = Decimal(str(value).replace(",", ".").strip())

        if not amount.is_finite() or amount < 0:
            raise ValueError

        return amount.quantize(
            Decimal("0.01"),
            rounding=ROUND_HALF_UP
        )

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


def parse_date(value):
    try:
        return date.fromisoformat(value)
    except (ValueError, TypeError):
        raise ValueError("التاريخ غير صحيح")


def valid_id(value):
    try:
        number = int(value)
        if number <= 0:
            raise ValueError
        return number
    except (ValueError, TypeError):
        raise ValueError("رقم غير صحيح")


def admin_required():
    return bool(session.get("gds_admin"))


def admin_page(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not admin_required():
            return redirect("/admin/login")
        return fn(*args, **kwargs)
    return wrapper


# FIX: simple in-memory brute-force protection for the admin login.
LOGIN_ATTEMPTS = {}
MAX_LOGIN_ATTEMPTS = 5
LOGIN_WINDOW_SECONDS = 15 * 60


def client_ip():
    forwarded = request.headers.get("X-Forwarded-For", "")

    if forwarded:
        return forwarded.split(",")[0].strip()

    return request.remote_addr or "unknown"


def login_is_blocked(ip):
    now = time.time()

    attempts = [
        t for t in LOGIN_ATTEMPTS.get(ip, [])
        if now - t < LOGIN_WINDOW_SECONDS
    ]

    if attempts:
        LOGIN_ATTEMPTS[ip] = attempts
    else:
        LOGIN_ATTEMPTS.pop(ip, None)

    return len(attempts) >= MAX_LOGIN_ATTEMPTS


def record_failed_login(ip):
    LOGIN_ATTEMPTS.setdefault(ip, []).append(time.time())


# =====================================================
# 3) تطبيق FLASK والحماية
# =====================================================

logging.basicConfig(level=logging.INFO)

app = Flask(__name__)
app.secret_key = SECRET_KEY

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=COOKIE_SECURE,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
    MAX_CONTENT_LENGTH=6 * 1024 * 1024,
)


@app.before_request
def csrf_protect():

    if request.method != "POST":
        return

    # Telegram and Cron use their own authentication.
    if request.endpoint in (
        "webhook",
        "cron_subscription_reminders"
    ):
        return

    token = session.get("_csrf_token", "")

    supplied = (
        request.form.get("_csrf_token", "")
        or request.headers.get("X-CSRF-Token", "")
    )

    if not token or not supplied:
        return "طلب غير صالح. حدّث الصفحة ثم أعد المحاولة.", 400

    if not safe_equal(token, supplied):
        return "رمز الحماية غير صحيح.", 400


@app.context_processor
def inject_csrf():
    return {
        "csrf_token_value": session.get("_csrf_token", "")
    }


# =====================================================
# تصميم الصفحات (HTML)
# =====================================================

TEMPLATES = {}

TEMPLATES["base.html"] = r'''<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{% block title %}لوحة الإدارة{% endblock %} — GDS</title>
<link href="https://fonts.googleapis.com/css2?family=Cairo:wght@400;600;700;800&display=swap" rel="stylesheet">
<style>
:root{color-scheme:dark;--surface:rgba(255,255,255,.045);--line:rgba(255,255,255,.1);--muted:#93a3c2;--gold:#d9ad4b;--gold2:#f6d88a}
*{box-sizing:border-box}
body{margin:0;font-family:'Cairo',system-ui,Tahoma,Arial,sans-serif;color:#e9eefb;line-height:1.7;min-height:100vh;background:radial-gradient(900px 500px at 90% -10%,rgba(217,173,75,.15),transparent 60%),radial-gradient(800px 500px at 0 0,rgba(59,100,255,.14),transparent 55%),#070d1a}
a{color:var(--gold2)}
.topbar{position:sticky;top:0;z-index:10;background:rgba(7,13,26,.9);backdrop-filter:blur(14px);border-bottom:1px solid var(--line)}
.topbar .in{max-width:1180px;margin:auto;padding:10px 16px;display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.brand{font-weight:800;text-decoration:none;margin-inline-end:auto}
.topbar form{margin:0}
.nav{display:flex;gap:4px;overflow-x:auto;width:100%}
.nav a{white-space:nowrap;padding:6px 13px;border-radius:11px;color:var(--muted);text-decoration:none;font-weight:600;font-size:14px}
.nav a.active,.nav a:hover{color:#fff;background:rgba(217,173,75,.18)}
.page{max-width:1180px;margin:auto;padding:20px 16px 60px}
h1{font-size:25px;margin:6px 0 14px}h2{font-size:19px;margin:4px 0 10px}h3{font-size:16px;margin:4px 0 8px}
p,small{color:var(--muted)}
.card{background:var(--surface);border:1px solid var(--line);border-radius:16px;padding:18px;margin:14px 0;box-shadow:0 10px 30px rgba(0,0,0,.25);overflow-wrap:anywhere}
.card .card{background:rgba(255,255,255,.03);box-shadow:none}
.stats,.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}
.stats .stat{background:linear-gradient(160deg,rgba(217,173,75,.15),var(--surface));border:1px solid rgba(217,173,75,.3);border-radius:16px;padding:16px;color:var(--muted)}
.grid .card{margin:0;color:var(--muted)}
.stat strong,.num{display:block;font-size:25px;font-weight:800;color:var(--gold2)}
input,select,textarea{width:100%;padding:11px 13px;margin:5px 0;font:inherit;color:#e9eefb;background:#0c1529;border:1px solid var(--line);border-radius:11px;outline:none}
input:focus,select:focus,textarea:focus{border-color:var(--gold);box-shadow:0 0 0 3px rgba(217,173,75,.2)}
button,.btn{display:inline-block;padding:10px 18px;margin:5px 2px;font:inherit;font-weight:700;color:#fff;background:linear-gradient(135deg,#27427a,#182c55);border:1px solid var(--line);border-radius:11px;cursor:pointer;text-decoration:none}
button:hover,.btn:hover{filter:brightness(1.15)}
.gold,.btn{background:linear-gradient(135deg,var(--gold2),var(--gold));color:#1b1405;border:0}
.danger{background:linear-gradient(135deg,#e5484d,#a61b22);border:0;color:#fff}
label{display:block;color:var(--muted);font-size:13px;margin-top:6px}
.row{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.row input,.row select{flex:1;min-width:150px;width:auto}
.payment{background:rgba(217,173,75,.07);border:1px dashed rgba(217,173,75,.4);border-radius:13px;padding:13px;margin-top:10px}
.pill{display:inline-block;padding:2px 12px;border-radius:99px;font-size:13px;font-weight:700;border:1px solid currentColor}
.pill.ok{color:#4ade80}.pill.warn{color:#fbbf24}.pill.bad{color:#f87171}.pill.info{color:#60a5fa}
.scroll{overflow-x:auto}
table{width:100%;border-collapse:collapse}
th{color:var(--gold2);font-size:13px}
td,th{padding:11px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}
details summary{cursor:pointer;color:var(--gold2);font-weight:600}
</style>
</head>
<body>
<header class="topbar">
<div class="in">
<a class="brand" href="/admin">◆ GLOBAL DIGITAL SHOP</a>
<a href="/" target="_blank">🛒 المتجر</a>
<form method="post" action="/admin/logout">
<input type="hidden" name="_csrf_token" value="{{ csrf_token_value }}">
<button type="submit" class="danger">خروج</button>
</form>
<nav class="nav">
{% for href, label in [('/admin','📊 الرئيسية'),('/admin/orders','🧾 الطلبات'),('/admin/customers','👥 الزبائن'),('/admin/finance','💰 المالية'),('/admin/expenses','🧾 المصاريف'),('/admin/deliveries','🚀 التسليم'),('/admin/subscriptions','🔁 الاشتراكات'),('/admin/images','🖼️ الصور'),('/admin/settings','⚙️ ربط البوت')] %}
<a href="{{ href }}" class="{{ 'active' if request.path == href or (href != '/admin' and request.path.startswith(href)) else '' }}">{{ label }}</a>
{% endfor %}
</nav>
</div>
</header>
<main class="page">
{% block content %}{% endblock %}
</main>
</body>
</html>
'''

TEMPLATES["customer_details.html"] = r'''{% extends "base.html" %}
{% block title %}سجل الزبون{% endblock %}
{% block content %}
<h2>سجل مشتريات الزبون</h2>
<div class="card">
<p>{{customer.username or 'بدون اسم'}}</p>
<p>Telegram ID: {{uid}}</p>
<p>إجمالي الطلبات: {{customer.total_orders}}</p>
<p>الطلبات المكتملة: {{customer.completed_orders}}</p>
</div>
{% for o in orders %}
<div class="card">
<b>طلب #{{o.id}} — {{o.product}}</b>
<p>الحالة: {{o.status}}</p>
<p>الإجمالي: {{o.total_amount if o.total_amount is not none else 'غير محدد'}} DZD</p>
<p>المدفوع: {{o.amount_paid or 0}} DZD</p>
<p>{{o.payment_status}}</p>
<a href="/admin/invoices/{{o.id}}">الفاتورة</a>
</div>
{% endfor %}
<a href="/admin/customers">العودة للزبائن</a>
{% endblock %}
'''

TEMPLATES["customers.html"] = r'''{% extends "base.html" %}
{% block title %}الزبائن{% endblock %}
{% block content %}
<div class="wrap">
<h2>إدارة الزبائن</h2>
<form>
<input name="search" value="{{search}}" placeholder="اسم الزبون أو Telegram ID">
<button>بحث</button>
</form>
{% for c in rows %}
<div class="card">
<h3>{{c.username or 'بدون اسم'}}</h3>
<p>Telegram ID: {{c.user_id}}</p>
<p>الطلبات: {{c.total_orders}} | المكتملة: {{c.completed_orders}}</p>
<p>آخر طلب: {{c.last_order}}</p>
<a href="/admin/customers/{{c.user_id}}">سجل المشتريات</a>
</div>
{% else %}<p>لا يوجد زبائن.</p>{% endfor %}
<a href="/admin">العودة إلى لوحة الإدارة</a>
</div>
{% endblock %}
'''

TEMPLATES["dashboard.html"] = r'''{% extends "base.html" %}
{% block title %}الرئيسية{% endblock %}
{% block content %}
<h1>📊 لوحة التحكم</h1>
<div class="stats">
<div class="stat">📦 المنتجات<strong>{{pc}}</strong></div>
<div class="stat">🧾 الطلبات<strong>{{oc}}</strong></div>
<div class="stat">✅ الطلبات المدفوعة<strong>{{paid_count}}</strong></div>
<div class="stat">💰 المبالغ المستلمة<strong>{{collected}} DZD</strong></div>
</div>

<div class="card">
<h3>➕ إضافة منتج</h3>
<form method="post" class="row">
<input type="hidden" name="_csrf_token" value="{{ csrf_token_value }}">
<input type="hidden" name="action" value="add">
<input name="name" placeholder="اسم المنتج" required>
<select name="category">
{% for c in categories %}<option>{{c}}</option>{% endfor %}
</select>
<input name="price" type="number" min="0" step=".01" placeholder="السعر" required>
<input name="image_url" type="url" placeholder="رابط صورة (https) — اختياري">
<input name="description" placeholder="وصف المنتج — اختياري">
<button class="gold">إضافة</button>
</form>
</div>

<div class="card">
<h3>🛍️ المنتجات</h3>
{% for p in products %}
<div class="card">
<small>#{{p.id}}</small>
<form method="post" class="row">
<input type="hidden" name="_csrf_token" value="{{ csrf_token_value }}">
<input type="hidden" name="action" value="edit">
<input type="hidden" name="id" value="{{p.id}}">
<input name="name" value="{{p.name}}" required>
<select name="category">
{% for c in categories %}
<option value="{{c}}" {% if c==p.category %}selected{% endif %}>{{c}}</option>
{% endfor %}
</select>
<input name="price" type="number" min="0" step=".01" value="{{p.price}}" required>
<input name="image_url" type="url" value="{{p.image_url or ''}}" placeholder="رابط الصورة">
<input name="description" value="{{p.description or ''}}" placeholder="الوصف">
<button>حفظ</button>
</form>
<form method="post" onsubmit="return confirm('حذف المنتج؟')">
<input type="hidden" name="_csrf_token" value="{{ csrf_token_value }}">
<input type="hidden" name="action" value="delete">
<input type="hidden" name="id" value="{{p.id}}">
<button class="danger">حذف</button>
</form>
</div>
{% else %}<p>لا توجد منتجات.</p>{% endfor %}
</div>

<div class="card">
<h3>💳 إدارة الطلبات</h3>
<p>تحديث الحالات، تسجيل الدفع، والفواتير.</p>
<a class="btn" href="/admin/orders">فتح إدارة الطلبات</a>
</div>
{% endblock %}
'''

TEMPLATES["deliveries.html"] = r'''{% extends "base.html" %}
{% block title %}التسليم{% endblock %}
{% block content %}
<div class="wrap">
<h1>إدارة التسليم الرقمي</h1>
<a href="/admin">لوحة الإدارة</a>
<div class="card">
<h2>تجهيز تسليم</h2>
<form method="post">
<input type="hidden" name="_csrf_token" value="{{ csrf_token_value }}">
<input type="hidden" name="action" value="save">
<select name="order_id" required>
<option value="">اختر طلباً مدفوعاً</option>
{% for o in paid_orders %}
<option value="{{o.id}}">#{{o.id}} — {{o.product}} — {{o.user_id}}</option>
{% endfor %}
</select>
<textarea name="delivery_content" rows="5" placeholder="كود التفعيل أو بيانات الوصول" required></textarea>
<button class="gold">حفظ بيانات التسليم</button>
</form>
</div>
<h2>سجل التسليم</h2>
{% for d in deliveries %}
<div class="card">
<h3>طلب #{{d.order_id}} — {{d.product}}</h3>
<p>Telegram: {{d.user_id}} | الدفع: {{d.payment_status}} | التسليم: {{d.status}}</p>
<p>تاريخ الإرسال: {{d.sent_at or 'لم يرسل'}}</p>
{% if d.last_error %}<p>{{d.last_error}}</p>{% endif %}
<details>
<summary>عرض بيانات التسليم</summary>
<p>{{d.delivery_content}}</p>
</details>
{% if d.status != 'تم الإرسال' and d.status != 'جار الإرسال' %}
<form method="post" onsubmit="return confirm('تحقق من عدم إرسال البيانات سابقاً قبل إعادة المحاولة')">
<input type="hidden" name="_csrf_token" value="{{ csrf_token_value }}">
<input type="hidden" name="action" value="send">
<input type="hidden" name="order_id" value="{{d.order_id}}">
<button class="gold">إرسال إلى Telegram / إعادة المحاولة</button>
</form>
{% endif %}
</div>
{% else %}<p>لا توجد عمليات تسليم.</p>{% endfor %}
</div>
{% endblock %}
'''

TEMPLATES["expenses.html"] = r'''{% extends "base.html" %}
{% block title %}المصاريف{% endblock %}
{% block content %}
<div class="wrap">
<h1>إدارة المصاريف</h1>
<a href="/admin">لوحة الإدارة</a> |
<a href="/admin/finance">التقارير المالية</a>
<div class="card"><h2>إجمالي المصاريف: {{total}} DZD</h2></div>
<div class="card">
<h2>إضافة مصروف</h2>
<form method="post">
<input type="hidden" name="_csrf_token" value="{{ csrf_token_value }}">
<input type="hidden" name="action" value="add">
<label>اسم المصروف</label>
<input name="title" required>
<label>التصنيف</label>
<select name="category">
{% for c in categories %}<option>{{c}}</option>{% endfor %}
</select>
<label>المبلغ</label>
<input name="amount" type="number" min=".01" step=".01" required>
<label>التاريخ</label>
<input name="expense_date" type="date">
<label>ملاحظات</label>
<textarea name="description"></textarea>
<button>حفظ المصروف</button>
</form>
</div>
{% for e in expenses %}
<div class="card">
<h3>#{{e.id}} — {{e.title}}</h3>
<p>{{e.category}} | {{e.amount}} DZD | {{e.expense_date}}</p>
<p>{{e.description or ''}}</p>
<details>
<summary>تعديل</summary>
<form method="post">
<input type="hidden" name="_csrf_token" value="{{ csrf_token_value }}">
<input type="hidden" name="action" value="edit">
<input type="hidden" name="id" value="{{e.id}}">
<input name="title" value="{{e.title}}" required>
<select name="category">
{% for c in categories %}
<option {% if c==e.category %}selected{% endif %}>{{c}}</option>
{% endfor %}
</select>
<input name="amount" type="number" min=".01" step=".01" value="{{e.amount}}" required>
<input name="expense_date" type="date" value="{{e.expense_date}}" required>
<textarea name="description">{{e.description or ''}}</textarea>
<button>حفظ التعديل</button>
</form>
</details>
<form method="post" onsubmit="return confirm('حذف المصروف؟')">
<input type="hidden" name="_csrf_token" value="{{ csrf_token_value }}">
<input type="hidden" name="action" value="delete">
<input type="hidden" name="id" value="{{e.id}}">
<button class="danger">حذف المصروف</button>
</form>
</div>
{% else %}<div class="card">لا توجد مصاريف.</div>{% endfor %}
</div>
{% endblock %}
'''

TEMPLATES["finance.html"] = r'''{% extends "base.html" %}
{% block title %}المالية{% endblock %}
{% block content %}
<div class="wrap">
<h1>الإدارة المالية</h1>
<p><a href="/admin">لوحة الإدارة</a> | <a href="/admin/expenses">المصاريف</a></p>
<div class="grid">
{% for label,val in [
('إجمالي الإيرادات الحالية',total_revenue),
('إجمالي المصاريف',total_expenses),
('صافي الربح التقديري',net_profit),
('إيرادات الشهر المسجلة',monthly_revenue),
('مصاريف الشهر',monthly_expenses),
('صافي الشهر',monthly_profit),
('إيرادات اليوم المسجلة',daily_revenue),
('مصاريف اليوم',daily_expenses),
('صافي اليوم',daily_profit),
('مبالغ غير محصلة',outstanding)
] %}
<div class="card">{{label}}
<div class="num">{{"%.2f"|format(val|float)}} DZD</div>
</div>
{% endfor %}
</div>
<p>
الإيرادات الحالية تعتمد على مجموع أرصدة الطلبات المدفوعة.
أما التقارير اليومية والشهرية فتعتمد على سجل حركات الدفع.
تبدأ الحركات التاريخية من تاريخ تفعيل التسجيل، ولا يمكن استنتاج
تواريخ التحصيل القديمة غير المسجلة.
</p>
<div class="card">
<h2>التقرير الشهري</h2>
<div class="scroll">
<table>
<tr><th>الشهر</th><th>الإيرادات</th><th>المصاريف</th><th>الصافي</th></tr>
{% for r in monthly_rows %}
<tr><td>{{r.month}}</td><td>{{r.revenue}}</td><td>{{r.expenses}}</td><td>{{r.profit}}</td></tr>
{% else %}<tr><td colspan="4">لا توجد بيانات.</td></tr>{% endfor %}
</table>
</div>
</div>
<div class="card">
<h2>أحدث المصاريف</h2>
{% for e in recent_expenses %}
<p>{{e.expense_date}} — {{e.title}} — {{e.amount}} DZD</p>
{% else %}<p>لا توجد مصاريف.</p>{% endfor %}
</div>
</div>
{% endblock %}
'''

TEMPLATES["invoice.html"] = r'''<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>فاتورة GDS-{{order.id}}</title>
<style>
*{box-sizing:border-box}
body{margin:0;padding:18px;font-family:system-ui,Tahoma,Arial;background:#e9edf5;color:#1c2942}
.invoice{max-width:720px;margin:auto;background:#fff;border-radius:20px;overflow:hidden;box-shadow:0 20px 50px rgba(16,30,54,.18)}
.head{padding:26px 28px;background:linear-gradient(135deg,#0d1b36,#1c3260);color:#fff;border-bottom:5px solid #d9ad4b}
.head h1{margin:0;font-size:22px;color:#f6d88a}
.body{padding:22px 28px}
.line{display:flex;justify-content:space-between;gap:14px;padding:9px 0;border-bottom:1px solid #edf0f6;overflow-wrap:anywhere}
.line span{color:#6b7896}
.total{margin-top:16px;padding:16px;border-radius:14px;background:#fbf4e1;display:flex;justify-content:space-between;font-size:18px;font-weight:800}
button{width:100%;padding:13px;border:0;border-radius:12px;background:#142743;color:#fff;font:inherit;font-weight:700;cursor:pointer}
@media print{.no-print{display:none}body{background:#fff;padding:0}.invoice{box-shadow:none}}
</style>
</head>
<body>
<div class="invoice">
<div class="head"><h1>◆ GLOBAL DIGITAL SHOP</h1><div>فاتورة / INVOICE — GDS-{{order.id}}</div></div>
<div class="body">
{% for label, value in [('تاريخ الطلب', order.created_at), ('اسم المستخدم', order.username or 'بدون اسم'), ('Telegram ID', order.user_id), ('المنتج', order.product), ('طريقة الدفع', order.payment_method or 'غير محددة'), ('مرجع الدفع', order.payment_reference or 'غير متوفر'), ('حالة الدفع', order.payment_status), ('حالة الطلب', order.status)] %}
<div class="line"><span>{{ label }}</span><b>{{ value }}</b></div>
{% endfor %}
<div class="line"><span>الإجمالي</span><b>{{total if total is not none else 'غير محدد'}} DZD</b></div>
<div class="line"><span>المدفوع</span><b>{{paid}} DZD</b></div>
<div class="total"><span>المتبقي</span><span>{{remaining if remaining is not none else 'غير محدد'}} DZD</span></div>
<p>شكراً لثقتكم بنا.</p>
<div class="no-print"><button onclick="window.print()">طباعة / حفظ PDF</button></div>
</div>
</div>
</body>
</html>
'''

TEMPLATES["login.html"] = r'''<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>دخول الإدارة — GDS</title>
<link href="https://fonts.googleapis.com/css2?family=Cairo:wght@400;700;800&display=swap" rel="stylesheet">
<style>
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:grid;place-items:center;padding:20px;color:#e9eefb;font-family:'Cairo',system-ui,Arial;background:radial-gradient(600px 400px at 80% 0,rgba(217,173,75,.22),transparent 60%),radial-gradient(600px 400px at 10% 100%,rgba(59,100,255,.2),transparent 60%),#070d1a}
.box{width:100%;max-width:380px;padding:34px 28px;text-align:center;border-radius:24px;background:rgba(255,255,255,.05);border:1px solid rgba(217,173,75,.3);box-shadow:0 30px 70px rgba(0,0,0,.5)}
.logo{width:64px;height:64px;margin:auto;display:grid;place-items:center;border-radius:18px;font-size:30px;color:#1b1405;background:linear-gradient(135deg,#f6d88a,#d9ad4b)}
h1{font-size:20px;margin:16px 0 2px}p{color:#93a3c2;margin:0 0 16px}
input,button{width:100%;padding:14px;margin-top:12px;border-radius:13px;font:inherit}
input{background:#0c1529;border:1px solid rgba(255,255,255,.12);color:#fff}
button{border:0;font-weight:800;cursor:pointer;color:#1b1405;background:linear-gradient(135deg,#f6d88a,#d9ad4b)}
</style>
</head>
<body>
<div class="box">
<div class="logo">◆</div>
<h1>GLOBAL DIGITAL SHOP</h1>
<p>تسجيل دخول الإدارة</p>
<form method="post">
<input type="hidden" name="_csrf_token" value="{{ csrf_token_value }}">
<input type="password" name="password" placeholder="كلمة المرور" autocomplete="current-password" autocapitalize="off" required>
<button type="submit">دخول 🔐</button>
</form>
</div>
</body>
</html>
'''

TEMPLATES["store.html"] = r'''<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{{ store_name }} — متجرك الرقمي</title>
<link href="https://fonts.googleapis.com/css2?family=Cairo:wght@400;600;700;800&display=swap" rel="stylesheet">
<style>
:root{color-scheme:dark;--gold:#d9ad4b;--gold2:#f6d88a;--line:rgba(255,255,255,.1);--muted:#93a3c2}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{margin:0;font-family:'Cairo',system-ui,Tahoma,Arial;color:#e9eefb;background:#070d1a;line-height:1.7}
.wrap{max-width:1100px;margin:auto;padding:0 16px}
nav{display:flex;justify-content:space-between;align-items:center;padding:16px 0;gap:10px}
.brand{font-weight:800;color:var(--gold2)}
.btn{display:inline-block;text-align:center;text-decoration:none;font-weight:800;padding:10px 20px;border-radius:13px;color:#1b1405;background:linear-gradient(135deg,var(--gold2),var(--gold));transition:transform .2s}
.btn:hover{transform:translateY(-2px)}
.btn.off{filter:grayscale(1);opacity:.6;pointer-events:none}
.hero{text-align:center;padding:52px 18px;margin:6px 0 26px;border-radius:30px;border:1px solid rgba(217,173,75,.28);background:radial-gradient(500px 260px at 80% 0,rgba(217,173,75,.28),transparent 65%),radial-gradient(500px 300px at 10% 100%,rgba(70,110,255,.3),transparent 65%),#0c1530}
.hero h1{margin:0 0 10px;font-size:clamp(28px,6vw,48px);line-height:1.4}
.hero h1 em{font-style:normal;color:var(--gold2)}
.hero p{color:var(--muted);max-width:560px;margin:0 auto 22px}
.badges{display:flex;justify-content:center;flex-wrap:wrap;gap:8px;margin-top:24px}
.badges span{padding:6px 14px;border-radius:99px;background:rgba(255,255,255,.06);border:1px solid var(--line);font-size:14px}
input{width:100%;padding:15px 18px;border-radius:15px;border:1px solid var(--line);background:#0c1529;color:#fff;font:inherit}
.chips{display:flex;gap:8px;overflow-x:auto;padding:14px 0}
.chips a{text-decoration:none;white-space:nowrap;padding:9px 16px;border-radius:99px;border:1px solid var(--line);background:rgba(255,255,255,.04);color:var(--muted);font:inherit;font-weight:600;cursor:pointer}
.chips a.on{color:#1b1405;background:linear-gradient(135deg,var(--gold2),var(--gold))}
.products{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:14px;padding:6px 0 40px}
.p{display:flex;flex-direction:column;gap:8px;padding:20px;border-radius:22px;border:1px solid var(--line);background:linear-gradient(165deg,rgba(255,255,255,.075),rgba(255,255,255,.02));transition:transform .2s,border-color .2s}
.p:hover{transform:translateY(-4px);border-color:rgba(217,173,75,.55)}
.ico{width:58px;height:58px;display:grid;place-items:center;font-size:29px;border-radius:17px;background:rgba(217,173,75,.14)}
.p h3{margin:4px 0 0;font-size:18px;overflow-wrap:anywhere}
.p small{color:var(--muted)}
.price{font-size:24px;font-weight:800;color:var(--gold2);margin-top:auto}
.p img{width:100%;height:150px;object-fit:cover;border-radius:15px}
.info{padding-bottom:34px}.info h2{color:var(--gold2)}
.steps{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px}
.steps div,details{padding:18px;border-radius:18px;border:1px solid var(--line);background:rgba(255,255,255,.04)}
.steps b,.steps span{display:block}.steps span{color:var(--muted)}
details{margin-bottom:10px}summary{cursor:pointer;font-weight:700}
.empty{text-align:center;color:var(--muted);padding:40px 0}
footer{border-top:1px solid var(--line);padding:24px 0;text-align:center;color:var(--muted);font-size:14px}
</style>
</head>
<body>
<div class="wrap">
<nav>
<span class="brand">◆ {{ store_name }}</span>
{% if bot_username %}<a class="btn" href="https://t.me/{{ bot_username }}" target="_blank" rel="noopener">🤖 افتح البوت</a>{% endif %}
</nav>
<section class="hero">
<h1>كل خدماتك الرقمية<br><em>في مكان واحد</em></h1>
<p>اشتراكات، أدوات ذكاء اصطناعي، تصميم واستضافة وبطاقات ألعاب. اختر منتجك واطلبه عبر تيليغرام في ثوانٍ.</p>
<a class="btn" href="#shop">تصفّح المنتجات 👇</a>
<div class="badges"><span>⚡ تسليم سريع</span><span>🔒 دفع آمن</span><span>💬 دعم مباشر</span><span>💳 BaridiMob و CCP</span></div>
</section>
<section id="shop">
<form method="get" action="/#shop">
<input name="q" type="search" value="{{ q }}" placeholder="🔎 ابحث عن منتج ثم اضغط إدخال" aria-label="بحث">
</form>
<div class="chips">
<a class="{{ 'on' if not current else '' }}" href="/#shop">✨ الكل</a>
{% for c in categories %}<a class="{{ 'on' if c == current else '' }}" href="/?c={{ loop.index0 }}#shop">{{ icons.get(c, '🛍️') }} {{ c }}</a>{% endfor %}
</div>
<div class="products">
{% for p in products %}
<article class="p">
<img src="/img/product/{{ p.id }}" alt="{{ p.name }}" loading="lazy">
<h3>{{ p.name }}</h3>
<small>{{ p.category }}</small>
{% if p.description %}<small>{{ p.description }}</small>{% endif %}
<div class="price">{{ p.price }} <small>DZD</small></div>
{% if bot_username %}<a class="btn" href="https://t.me/{{ bot_username }}?start=prod_{{ p.id }}">🛒 اطلب عبر تيليغرام</a>
{% else %}<span class="btn off">البوت غير مربوط بعد</span>{% endif %}
</article>
{% endfor %}
</div>
{% if failed %}<div class="empty">تعذر تحميل المنتجات حالياً. حدّث الصفحة بعد قليل.</div>
{% elif not products %}<div class="empty">لا توجد منتجات مطابقة حالياً.</div>{% endif %}
</section>
<section class="info">
<h2>كيف تطلب؟</h2>
<div class="steps">
<div><b>1️⃣ اختر</b><span>اختر المنتج واضغط "اطلب عبر تيليغرام".</span></div>
<div><b>2️⃣ ادفع</b><span>ادفع بالطريقة المناسبة وأرسل الإثبات في البوت.</span></div>
<div><b>3️⃣ استلم</b><span>يصلك منتجك داخل تيليغرام بعد تأكيد الدفع.</span></div>
</div>
<h2>أسئلة شائعة</h2>
<details><summary>كيف أتابع طلبي؟</summary><p>اضغط "طلباتي" داخل البوت.</p></details>
<details><summary>ما طرق الدفع؟</summary><p>BaridiMob وCCP وغيرها، وتجدها داخل البوت.</p></details>
</section>
<footer>© {{ store_name }}</footer>
</div>
</body>
</html>
'''

TEMPLATES["subscriptions.html"] = r'''{% extends "base.html" %}
{% block title %}الاشتراكات{% endblock %}
{% block content %}
<div class="wrap">
<h1>إدارة الاشتراكات</h1>
<a href="/admin">لوحة الإدارة</a>
<div class="card">
<h2>إنشاء اشتراك</h2>
<form method="post">
<input type="hidden" name="_csrf_token" value="{{ csrf_token_value }}">
<input type="hidden" name="action" value="create">
<select name="order_id" required>
<option value="">اختر طلباً مدفوعاً</option>
{% for o in paid_orders %}
<option value="{{o.id}}">#{{o.id}} — {{o.product}} — {{o.user_id}}</option>
{% endfor %}
</select>
<label>تاريخ البداية</label>
<input type="date" name="start_date" value="{{today}}" required>
<label>المدة بالأيام</label>
<input type="number" name="duration_days" min="1" max="3650" value="30" required>
<button>إنشاء الاشتراك</button>
</form>
</div>
{% for s in subscriptions %}
<div class="card">
<h3>اشتراك #{{s.id}} — {{s.product}}</h3>
<p>الطلب: {{s.order_id}}</p>
<p>الزبون: {{s.username or s.user_id}}</p>
<p>Telegram: {{s.user_id}}</p>
<p>البداية: {{s.start_date}}</p>
<p>الانتهاء: {{s.end_date}}</p>
<p>الحالة: {{s.display_status}}</p>
<form method="post">
<input type="hidden" name="_csrf_token" value="{{ csrf_token_value }}">
<input type="hidden" name="action" value="extend">
<input type="hidden" name="subscription_id" value="{{s.id}}">
<input type="number" name="duration_days" min="1" max="3650" value="30" required>
<button>تجديد الاشتراك</button>
</form>
</div>
{% else %}<p>لا توجد اشتراكات.</p>{% endfor %}
</div>
{% endblock %}
'''


app.jinja_loader = DictLoader(TEMPLATES)


# =====================================================
# 4) قاعدة البيانات
# =====================================================

def db():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is missing")

    return psycopg2.connect(
        DATABASE_URL,
        sslmode="require",
        connect_timeout=15,
        cursor_factory=RealDictCursor
    )


def init_db():
    con = db()

    try:
        with con.cursor() as cur:

            # FIX: serialize initialization across several workers.
            # The transaction-level lock is released on commit.
            cur.execute("SELECT pg_advisory_xact_lock(727274)")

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

            # Safe additive migrations only.
            cur.execute("""
                ALTER TABLE orders
                ADD COLUMN IF NOT EXISTS total_amount NUMERIC(12,2)
            """)

            cur.execute("""
                ALTER TABLE orders
                ADD COLUMN IF NOT EXISTS amount_paid NUMERIC(12,2) DEFAULT 0
            """)

            cur.execute("""
                ALTER TABLE orders
                ADD COLUMN IF NOT EXISTS payment_method TEXT
            """)

            cur.execute("""
                ALTER TABLE orders
                ADD COLUMN IF NOT EXISTS payment_status TEXT DEFAULT 'غير مدفوع'
            """)

            cur.execute("""
                ALTER TABLE orders
                ADD COLUMN IF NOT EXISTS payment_reference TEXT
            """)

            cur.execute("""
                ALTER TABLE orders
                ADD COLUMN IF NOT EXISTS payment_updated_at TIMESTAMP
            """)

            cur.execute("""
                UPDATE orders
                SET amount_paid = 0
                WHERE amount_paid IS NULL
            """)

            cur.execute("""
                UPDATE orders
                SET payment_status = 'غير مدفوع'
                WHERE payment_status IS NULL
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
                CREATE TABLE IF NOT EXISTS deliveries (
                    id SERIAL PRIMARY KEY,
                    order_id INTEGER NOT NULL UNIQUE
                        REFERENCES orders(id) ON DELETE CASCADE,
                    user_id TEXT NOT NULL,
                    delivery_content TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'جاهز',
                    sent_at TIMESTAMP,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    attempt_at TIMESTAMP,
                    last_error TEXT
                )
            """)

            cur.execute("""
                ALTER TABLE deliveries
                ADD COLUMN IF NOT EXISTS attempt_at TIMESTAMP
            """)

            cur.execute("""
                ALTER TABLE deliveries
                ADD COLUMN IF NOT EXISTS last_error TEXT
            """)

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
                CREATE TABLE IF NOT EXISTS subscription_notification_jobs (
                    subscription_id INTEGER NOT NULL
                        REFERENCES subscriptions(id) ON DELETE CASCADE,
                    reminder_type TEXT NOT NULL,
                    claimed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(subscription_id, reminder_type)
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

        # Additive migrations for databases created by older versions.
        with con.cursor() as cur:
            cur.execute("ALTER TABLE products ADD COLUMN IF NOT EXISTS description TEXT")
        with con.cursor() as cur:
            cur.execute("ALTER TABLE products ADD COLUMN IF NOT EXISTS image_url TEXT")
        with con.cursor() as cur:
            cur.execute("ALTER TABLE expenses ADD COLUMN IF NOT EXISTS title TEXT")
        with con.cursor() as cur:
            cur.execute("ALTER TABLE expenses ADD COLUMN IF NOT EXISTS category TEXT")
        with con.cursor() as cur:
            cur.execute("ALTER TABLE expenses ADD COLUMN IF NOT EXISTS amount NUMERIC(12,2)")
        with con.cursor() as cur:
            cur.execute("ALTER TABLE expenses ADD COLUMN IF NOT EXISTS description TEXT")
        with con.cursor() as cur:
            cur.execute("ALTER TABLE expenses ADD COLUMN IF NOT EXISTS expense_date DATE DEFAULT CURRENT_DATE")
        with con.cursor() as cur:
            cur.execute("ALTER TABLE expenses ADD COLUMN IF NOT EXISTS created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP")
        with con.cursor() as cur:
            cur.execute("ALTER TABLE payment_transactions ADD COLUMN IF NOT EXISTS order_id INTEGER")
        with con.cursor() as cur:
            cur.execute("ALTER TABLE payment_transactions ADD COLUMN IF NOT EXISTS amount NUMERIC(12,2)")
        with con.cursor() as cur:
            cur.execute("ALTER TABLE payment_transactions ADD COLUMN IF NOT EXISTS payment_method TEXT")
        with con.cursor() as cur:
            cur.execute("ALTER TABLE payment_transactions ADD COLUMN IF NOT EXISTS payment_reference TEXT")
        with con.cursor() as cur:
            cur.execute("ALTER TABLE payment_transactions ADD COLUMN IF NOT EXISTS created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP")

        with con.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS product_images (
                    product_id INTEGER PRIMARY KEY
                        REFERENCES products(id) ON DELETE CASCADE,
                    mime TEXT NOT NULL,
                    data BYTEA NOT NULL
                )
            """)

        con.commit()

    except Exception:
        con.rollback()
        raise

    finally:
        con.close()


# =====================================================
# 5) الاتصال بتيليغرام
# =====================================================

def send(chat_id, message, keyboard=None, html=False):

    if not BOT_TOKEN:
        app.logger.error("BOT_TOKEN is missing")
        return False

    if not chat_id:
        return False

    data = {
        "chat_id": str(chat_id),
        "text": str(message)
    }

    if html:
        data["parse_mode"] = "HTML"
        data["disable_web_page_preview"] = True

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

        if not result.get("ok"):
            app.logger.error("Telegram API returned an unsuccessful result")
            return False

        return True

    except (requests.RequestException, ValueError):
        app.logger.exception("Telegram send failed")
        return False


def answer_callback(callback_id):

    if not BOT_TOKEN or not callback_id:
        return

    try:
        requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/answerCallbackQuery",
            json={"callback_query_id": callback_id},
            timeout=10
        )

    except requests.RequestException:
        app.logger.exception("Callback acknowledgement failed")


def is_admin(chat_id):
    return (
        bool(ADMIN_CHAT_ID)
        and str(chat_id) == ADMIN_CHAT_ID
    )


def copy_message(chat_id, from_chat_id, message_id):
    """Copy any message (text, photo, document...) to another chat."""

    if not BOT_TOKEN:
        return False

    try:
        response = requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/copyMessage",
            json={
                "chat_id": str(chat_id),
                "from_chat_id": str(from_chat_id),
                "message_id": message_id
            },
            timeout=20
        )
        response.raise_for_status()
        return bool(response.json().get("ok"))

    except (requests.RequestException, ValueError):
        app.logger.exception("Telegram copyMessage failed")
        return False


def main_menu():
    return {
        "keyboard": [
            [{"text": "🛍️ المنتجات"}, {"text": "🔥 الأحدث"}],
            [{"text": "📦 طلباتي"}],
            [{"text": "💳 طرق الدفع"}, {"text": "📞 الدعم"}]
        ],
        "resize_keyboard": True,
        "is_persistent": True
    }


def tg(method, payload=None):
    """Call a Telegram Bot API method and return its JSON answer."""
    if not BOT_TOKEN:
        return {"ok": False, "description": "BOT_TOKEN is missing"}
    try:
        return requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/{method}",
            json=payload or {},
            timeout=15
        ).json()
    except (requests.RequestException, ValueError):
        app.logger.error("Telegram call failed: %s", method)
        return {"ok": False, "description": "تعذر الاتصال بتيليغرام"}


_BOT_NAME = {}


def bot_username():
    """BOT_USERNAME from the environment, otherwise ask Telegram once."""
    if BOT_USERNAME:
        return BOT_USERNAME
    if not _BOT_NAME.get("name"):
        result = tg("getMe")
        if result.get("ok"):
            _BOT_NAME["name"] = result["result"].get("username", "")
    return _BOT_NAME.get("name", "")


# =====================================================
# صور المنتجات
# =====================================================

COVER_COLORS = [
    ((91, 33, 182), (34, 211, 238)), ((190, 24, 93), (251, 146, 60)),
    ((3, 105, 161), (45, 212, 191)), ((180, 83, 9), (250, 204, 21)),
    ((6, 95, 70), (132, 204, 22)), ((157, 23, 77), (129, 140, 248)),
    ((67, 56, 202), (236, 72, 153)), ((30, 58, 138), (217, 173, 75)),
]


@lru_cache(maxsize=16)
def cover_png(index, width=800, height=500):
    """A generated cover image (PNG) used when a product has no photo."""
    first, second = COVER_COLORS[index % len(COVER_COLORS)]
    cx, cy = width // 2, height // 2
    rows = bytearray()

    for y in range(height):
        rows.append(0)
        for x in range(width):
            t = (x / width + y / height) / 2
            color = [a + (b - a) * t for a, b in zip(first, second)]
            distance = abs(x - cx) + abs(y - cy)

            if distance < 70:
                light = 0.9
            elif 105 < distance < 117:
                light = 0.6
            elif (x - width) ** 2 + y ** 2 < 210 ** 2 or x ** 2 + (y - height) ** 2 < 170 ** 2:
                light = 0.12
            else:
                light = 0

            rows.extend(int(v + (255 - v) * light) for v in color)

    def chunk(kind, data):
        return (
            struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes(rows), 6))
        + chunk(b"IEND", b"")
    )


def category_index(category):
    return CATEGORIES.index(category) if category in CATEGORIES else 7


def image_type(data):
    """Accept only real JPEG, PNG or WEBP files."""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def uploaded_image(product_id):
    try:
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute(
                    "SELECT mime, data FROM product_images WHERE product_id = %s",
                    (product_id,)
                )
                return cur.fetchone()
        finally:
            con.close()
    except Exception:
        app.logger.exception("Could not load product image")
        return None


def send_picture(chat_id, data, caption, keyboard):
    """Upload image bytes to Telegram. Returns True on success."""
    if not BOT_TOKEN:
        return False
    try:
        response = requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto",
            data={
                "chat_id": str(chat_id),
                "caption": caption,
                "parse_mode": "HTML",
                "reply_markup": json.dumps(keyboard)
            },
            files={"photo": ("product.png", data)},
            timeout=30
        )
        return bool(response.json().get("ok"))
    except (requests.RequestException, ValueError):
        app.logger.error("sendPhoto failed")
        return False


@app.route("/img/cover/<int:index>.png")
def cover_image(index):
    return (
        cover_png(index % len(COVER_COLORS)), 200,
        {"Content-Type": "image/png", "Cache-Control": "public, max-age=86400"}
    )


@app.route("/img/product/<int:product_id>")
def product_image(product_id):

    row = uploaded_image(product_id)

    if row:
        return bytes(row["data"]), 200, {
            "Content-Type": row["mime"],
            "Cache-Control": "public, max-age=300",
            "X-Content-Type-Options": "nosniff"
        }

    con = db()
    try:
        with con.cursor() as cur:
            cur.execute(
                "SELECT category, image_url FROM products WHERE id = %s",
                (product_id,)
            )
            product = cur.fetchone()
    finally:
        con.close()

    if not product:
        abort(404)

    if product.get("image_url"):
        return redirect(product["image_url"])

    return redirect(f"/img/cover/{category_index(product['category'])}.png")


@app.route("/admin/images", methods=["GET", "POST"])
@admin_page
def admin_images():

    notice = ""
    con = db()

    try:
        with con.cursor() as cur:

            if request.method == "POST":
                product_id = valid_id(request.form.get("id"))

                if request.form.get("action") == "delete":
                    cur.execute(
                        "DELETE FROM product_images WHERE product_id = %s",
                        (product_id,)
                    )
                    notice = "تم حذف الصورة."
                else:
                    upload = request.files.get("image")
                    data = upload.read() if upload else b""
                    mime = image_type(data)

                    if not mime:
                        notice = "❌ اختر صورة JPG أو PNG أو WEBP (أقل من 5MB)."
                    else:
                        cur.execute("""
                            INSERT INTO product_images(product_id, mime, data)
                            VALUES(%s, %s, %s)
                            ON CONFLICT(product_id)
                            DO UPDATE SET mime = EXCLUDED.mime, data = EXCLUDED.data
                        """, (product_id, mime, psycopg2.Binary(data)))
                        notice = "✅ تم حفظ الصورة."

                con.commit()

            cur.execute("SELECT id, name, category FROM products ORDER BY id DESC")
            products = cur.fetchall()
    finally:
        con.close()

    return render_template("images.html", products=products, notice=notice)


TEMPLATES["images.html"] = r'''{% extends "base.html" %}
{% block title %}صور المنتجات{% endblock %}
{% block content %}
<h1>🖼️ صور المنتجات</h1>
<p>ارفع صورة لكل منتج من هاتفك. المنتج بدون صورة يظهر بغلاف ملوّن تلقائي.</p>
{% if notice %}<div class="card"><h3>{{ notice }}</h3></div>{% endif %}
<div class="grid">
{% for p in products %}
<div class="card">
<img src="/img/product/{{ p.id }}" alt="" style="width:100%;height:140px;object-fit:cover;border-radius:12px" loading="lazy">
<h3>{{ p.name }}</h3>
<form method="post" enctype="multipart/form-data">
<input type="hidden" name="_csrf_token" value="{{ csrf_token_value }}">
<input type="hidden" name="id" value="{{ p.id }}">
<input type="file" name="image" accept="image/jpeg,image/png,image/webp" required>
<button class="gold">رفع الصورة</button>
</form>
<form method="post">
<input type="hidden" name="_csrf_token" value="{{ csrf_token_value }}">
<input type="hidden" name="id" value="{{ p.id }}">
<input type="hidden" name="action" value="delete">
<button class="danger">حذف الصورة المرفوعة</button>
</form>
</div>
{% else %}<p>أضف منتجات أولاً.</p>{% endfor %}
</div>
{% endblock %}
'''


# =====================================================
# 6) بوت تيليغرام
# =====================================================

def esc(value):
    """Escape text before placing it inside a Telegram HTML message."""
    return escape(str(value if value is not None else ""))


def icon_for(category):
    return CATEGORY_ICONS.get(category, "🛍️")


def fetch(sql, params):
    con = db()
    try:
        with con.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()
    finally:
        con.close()


def show_welcome(chat_id, first_name=""):

    name = f" {esc(first_name)}" if first_name else ""

    send(
        chat_id,
        "استخدم القائمة بالأسفل في أي وقت 👇",
        main_menu()
    )

    text = (
        f"✨ <b>أهلاً{name} في {esc(STORE_NAME)}</b> ✨\n"
        "━━━━━━━━━━━━━━\n"
        "🤖 ذكاء اصطناعي  🎮 ألعاب  🎬 ترفيه\n"
        "⚡ تسليم سريع  🔒 دفع آمن  💬 دعم مباشر\n"
        "━━━━━━━━━━━━━━\n"
        "ماذا تريد اليوم؟"
    )
    keyboard = {"inline_keyboard": [
        [{"text": "🛍️ تصفّح الأقسام", "callback_data": "cats"}],
        [{"text": "🔥 الأحدث", "callback_data": "latest"},
         {"text": "📦 طلباتي", "callback_data": "orders"}],
        [{"text": "💳 طرق الدفع", "callback_data": "pay"},
         {"text": "📞 الدعم", "callback_data": "support"}]
    ]}

    if not send_picture(chat_id, cover_png(7), text, keyboard):
        send(chat_id, text, keyboard, html=True)


def show_categories(chat_id):

    counts = {
        row["category"]: row["n"]
        for row in fetch(
            "SELECT category, COUNT(*) AS n FROM products GROUP BY category", ()
        )
    }

    buttons = [
        {"text": f"{icon_for(c)} {c} ({counts.get(c, 0)})",
         "callback_data": f"cat:{i}"}
        for i, c in enumerate(CATEGORIES)
    ]

    send(
        chat_id,
        "━━━━━━━━━━━━━━\n🛍️ <b>أقسام المتجر</b>\n━━━━━━━━━━━━━━\n"
        "اختر القسم الذي يناسبك 👇",
        {"inline_keyboard": [buttons[i:i + 2] for i in range(0, len(buttons), 2)]},
        html=True
    )


def product_card(chat_id, product, buttons):

    description = (product.get("description") or "").strip()

    text = (
        "━━━━━━━━━━━━━━\n"
        f"💎 <b>{esc(product['name'])}</b>\n"
        "━━━━━━━━━━━━━━\n"
        + (f"📝 {esc(description[:600])}\n\n" if description else "")
        + f"📂 {esc(product['category'])}\n"
        f"💰 السعر: <b>{esc(product['price'])} DZD</b>\n"
        "⚡ تسليم رقمي سريع"
    )
    keyboard = {"inline_keyboard": buttons}

    row = uploaded_image(product["id"])

    if row and send_picture(chat_id, bytes(row["data"]), text, keyboard):
        return

    if not row and product.get("image_url"):
        result = tg("sendPhoto", {
            "chat_id": chat_id,
            "photo": product["image_url"],
            "caption": text,
            "parse_mode": "HTML",
            "reply_markup": keyboard
        })
        if result.get("ok"):
            return

    cover = cover_png(category_index(product["category"]))

    if not send_picture(chat_id, cover, text, keyboard):
        send(chat_id, text, keyboard, html=True)


def show_latest(chat_id):

    products = fetch("SELECT * FROM products ORDER BY id DESC LIMIT 5", ())

    if not products:
        send(chat_id, "سنضيف المنتجات قريباً ✨")
        return

    send(chat_id, "🔥 <b>أحدث المنتجات</b>", html=True)

    for product in products:
        product_card(chat_id, product, [[
            {"text": "✅ اطلب الآن", "callback_data": f"order:{product['id']}"}
        ]])


def show_products(chat_id, category, page=0):

    per_page = 5
    products = fetch(
        "SELECT * FROM products WHERE category = %s ORDER BY id", (category,)
    )
    index = CATEGORIES.index(category)
    page = max(page, 0)

    for product in products[page * per_page:(page + 1) * per_page]:
        product_card(chat_id, product, [[
            {"text": "✅ اطلب الآن", "callback_data": f"order:{product['id']}"}
        ]])

    arrows = []
    if page > 0:
        arrows.append({"text": "◀️ السابق", "callback_data": f"page:{index}:{page - 1}"})
    if (page + 1) * per_page < len(products):
        arrows.append({"text": "التالي ▶️", "callback_data": f"page:{index}:{page + 1}"})

    buttons = ([arrows] if arrows else []) + [
        [{"text": "⬅️ رجوع للأقسام", "callback_data": "cats"}]
    ]

    note = (
        f"{len(products)} منتج في هذا القسم" if products
        else "لا توجد منتجات في هذا القسم حالياً. تابعنا قريباً ✨"
    )

    send(
        chat_id,
        f"{icon_for(category)} <b>{esc(category)}</b>\n{note}",
        {"inline_keyboard": buttons},
        html=True
    )


def show_product(chat_id, product_id):

    rows = fetch("SELECT * FROM products WHERE id = %s", (product_id,))

    if not rows:
        send(chat_id, "المنتج غير موجود.")
        return

    product_card(chat_id, rows[0], [
        [{"text": "✅ اطلب الآن", "callback_data": f"order:{product_id}"}],
        [{"text": "🛍️ كل الأقسام", "callback_data": "cats"}]
    ])


def payment_text():

    lines = ["💳 <b>طرق الدفع المتاحة</b>", ""]
    lines += [f"• {esc(m)}" for m in PAYMENT_METHODS if m != "أخرى"]
    lines.append("")
    lines.append(
        esc(PAYMENT_INFO) if PAYMENT_INFO
        else "سيزوّدك فريق الدعم ببيانات الدفع بعد تسجيل طلبك."
    )

    return "\n".join(lines)


def show_support(chat_id):

    contact = (
        f"\n\n👤 للتواصل المباشر: @{esc(SUPPORT_USERNAME)}"
        if SUPPORT_USERNAME else ""
    )

    send(
        chat_id,
        "📞 <b>الدعم والتواصل</b>\n\n"
        "اكتب رسالتك هنا مباشرة (نص أو صورة)، وسيردّ عليك فريق الدعم ✅"
        + contact,
        html=True
    )


def show_orders(chat_id):

    rows = fetch(
        "SELECT * FROM orders WHERE user_id = %s ORDER BY id DESC LIMIT 10",
        (str(chat_id),)
    )

    if not rows:
        send(chat_id, "📦 ليس لديك طلبات حالياً. تصفّح المنتجات 🛍️")
        return

    cards = []

    for o in rows:
        total = o["total_amount"] if o["total_amount"] is not None else "—"
        cards.append(
            f"🧾 <b>#{o['id']}</b> — {esc(o['product'])}\n"
            f"{ORDER_STATUS_ICONS.get(o['status'], '🕐')} الحالة: {esc(o['status'])}\n"
            f"{PAYMENT_ICONS.get(o['payment_status'], '⚪')} الدفع: {esc(o['payment_status'])}\n"
            f"💰 {esc(o['amount_paid'] or 0)} / {esc(total)} DZD"
        )

    send(chat_id, "📦 <b>آخر طلباتك</b>\n\n" + "\n\n".join(cards), html=True)


def forward_to_admin(message):
    """Send a customer's free message (text, photo...) to the admin."""

    if not ADMIN_CHAT_ID:
        return False

    sender = message.get("from") or {}
    chat_id = message["chat"]["id"]
    username = f"@{sender['username']}" if sender.get("username") else "—"

    send(
        ADMIN_CHAT_ID,
        "📩 <b>رسالة من زبون</b>\n\n"
        f"👤 {esc(sender.get('first_name') or 'بدون اسم')}\n"
        f"🔗 {esc(username)}\n"
        f"🆔 <code>{chat_id}</code>\n\n"
        f"للرد: <code>/msg {chat_id} نص الرد</code>",
        html=True
    )

    return copy_message(ADMIN_CHAT_ID, chat_id, message["message_id"])


def create_order(chat_id, username, product_id):

    con = db()

    try:
        with con.cursor() as cur:

            cur.execute("""
                SELECT name, price
                FROM products
                WHERE id = %s
            """, (product_id,))

            product = cur.fetchone()

            if not product:
                send(chat_id, "المنتج غير موجود.")
                return

            # FIX: ignore a repeated tap on "order now" within one minute.
            cur.execute("""
                SELECT id
                FROM orders
                WHERE user_id = %s
                  AND product = %s
                  AND created_at > CURRENT_TIMESTAMP - INTERVAL '60 seconds'
                LIMIT 1
            """, (str(chat_id), product["name"]))

            recent = cur.fetchone()

            if recent:
                send(
                    chat_id,
                    f"طلبك رقم {recent['id']} مسجل بالفعل. "
                    "لا حاجة لإعادة الضغط."
                )
                return

            total = money(product["price"])

            cur.execute("""
                INSERT INTO orders (
                    user_id,
                    username,
                    product,
                    total_amount,
                    amount_paid,
                    payment_status
                )
                VALUES (%s, %s, %s, %s, 0, 'غير مدفوع')
                RETURNING id
            """, (
                str(chat_id),
                username or None,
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
        "✅ <b>تم تسجيل طلبك بنجاح</b>\n\n"
        f"🧾 رقم الطلب: <b>#{order_id}</b>\n"
        f"🛍️ المنتج: {esc(product['name'])}\n"
        f"💰 المبلغ: <b>{total} DZD</b>\n"
        "📌 الحالة: 🕐 جديد — 🔴 غير مدفوع\n\n"
        + payment_text() + "\n\n"
        "بعد الدفع أرسل هنا إثبات الدفع (صورة أو رقم العملية) "
        f"مع ذكر رقم الطلب <b>#{order_id}</b>.",
        html=True
    )

    if ADMIN_CHAT_ID:
        send(
            ADMIN_CHAT_ID,
            "📦 <b>طلب جديد</b>\n\n"
            f"🧾 الطلب: <b>#{order_id}</b>\n"
            f"👤 الزبون: @{esc(username or 'بدون اسم')}\n"
            f"🛍️ المنتج: {esc(product['name'])}\n"
            f"💰 المبلغ: {total} DZD\n"
            f"🆔 <code>{chat_id}</code>",
            html=True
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
        "/reject رقم_الطلب\n"
        "/msg رقم_تيليغرام نص الرسالة"
    )


def handle_admin(chat_id, message):

    con = db()

    try:
        with con.cursor() as cur:

            if message == "/admin":
                admin_help(chat_id)
                return

            elif message.startswith("/add "):

                try:
                    parts = message[5:].split("|", 2)

                    if len(parts) != 3:
                        raise ValueError

                    name, category, price = [
                        x.strip() for x in parts
                    ]

                    amount = money(price)

                    if not name or category not in CATEGORIES:
                        raise ValueError

                    cur.execute("""
                        INSERT INTO products(name, category, price)
                        VALUES(%s, %s, %s)
                    """, (name, category, str(amount)))

                    con.commit()
                    send(chat_id, "✅ تمت إضافة المنتج.")

                except ValueError:
                    send(
                        chat_id,
                        "الصيغة الصحيحة:\n/add الاسم | القسم | السعر"
                    )

            elif message.startswith("/price "):

                try:
                    product_id, price = message[7:].split(maxsplit=1)

                    product_id = valid_id(product_id)
                    amount = money(price)

                    cur.execute("""
                        UPDATE products
                        SET price = %s
                        WHERE id = %s
                    """, (str(amount), product_id))

                    con.commit()

                    send(
                        chat_id,
                        "✅ تم تحديث السعر."
                        if cur.rowcount
                        else "المنتج غير موجود."
                    )

                except ValueError:
                    send(chat_id, "الصيغة: /price رقم_المنتج السعر")

            elif message.startswith("/delete "):

                try:
                    product_id = valid_id(
                        message.split(maxsplit=1)[1]
                    )

                    cur.execute("""
                        DELETE FROM products
                        WHERE id = %s
                    """, (product_id,))

                    con.commit()

                    send(
                        chat_id,
                        "✅ تم حذف المنتج."
                        if cur.rowcount
                        else "المنتج غير موجود."
                    )

                except ValueError:
                    send(chat_id, "رقم المنتج غير صحيح.")

            elif message.startswith("/msg "):

                try:
                    target, text = message[5:].split(maxsplit=1)
                    delivered = send(
                        valid_id(target),
                        "💬 رسالة من فريق الدعم:\n\n" + text
                    )
                    send(
                        chat_id,
                        "✅ تم إرسال الرسالة."
                        if delivered
                        else "تعذر الإرسال. تحقق من رقم تيليغرام."
                    )

                except ValueError:
                    send(chat_id, "الصيغة: /msg رقم_تيليغرام نص الرسالة")

            elif message == "/products":

                cur.execute("""
                    SELECT *
                    FROM products
                    ORDER BY id
                """)

                rows = cur.fetchall()

                result = "\n".join(
                    f"#{p['id']} - {p['name']} - {p['price']} DZD"
                    for p in rows
                )

                send(chat_id, result or "لا توجد منتجات.")

            elif message == "/orders":

                cur.execute("""
                    SELECT *
                    FROM orders
                    ORDER BY id DESC
                    LIMIT 30
                """)

                rows = cur.fetchall()

                result = "\n".join(
                    f"#{o['id']} - {o['product']} - {o['status']} "
                    f"- الدفع: {o['payment_status']}"
                    for o in rows
                )

                send(chat_id, result or "لا توجد طلبات.")

            elif message.startswith("/done ") or message.startswith("/reject "):

                try:
                    command, raw_id = message.split(maxsplit=1)
                    order_id = valid_id(raw_id)

                    status = (
                        "مكتمل"
                        if command == "/done"
                        else "مرفوض"
                    )

                    cur.execute("""
                        UPDATE orders
                        SET status = %s
                        WHERE id = %s
                        RETURNING user_id
                    """, (status, order_id))

                    row = cur.fetchone()
                    con.commit()

                    if row:
                        send(
                            row["user_id"],
                            f"تم تحديث طلبك رقم {order_id}: {status}"
                        )
                        send(chat_id, f"✅ تم تحديث الطلب إلى: {status}")
                    else:
                        send(chat_id, "رقم الطلب غير موجود.")

                except ValueError:
                    send(chat_id, "رقم الطلب غير صحيح.")

            else:
                admin_help(chat_id)

    except Exception:
        con.rollback()
        app.logger.exception("Admin command failed")
        send(chat_id, "حدث خطأ أثناء تنفيذ الأمر.")

    finally:
        con.close()


@app.route("/webhook", methods=["POST"])
def webhook():

    # FIX: the webhook secret is mandatory. Without it anybody who knows
    # ADMIN_CHAT_ID could forge admin commands.
    if not WEBHOOK_SECRET:
        app.logger.error("WEBHOOK_SECRET is not configured")
        return "Webhook secret is not configured", 503

    supplied = request.headers.get(
        "X-Telegram-Bot-Api-Secret-Token", ""
    )

    if not supplied or not safe_equal(supplied, WEBHOOK_SECRET):
        return "Unauthorized", 401

    update = request.get_json(silent=True) or {}

    try:

        if "callback_query" in update:

            query = update["callback_query"]

            answer_callback(query.get("id", ""))

            message = query.get("message") or {}
            chat = message.get("chat") or {}

            if not chat.get("id"):
                return jsonify(ok=True)

            chat_id = chat["id"]
            data = query.get("data", "")
            username = query.get("from", {}).get("username", "")

            if data == "latest":
                show_latest(chat_id)

            elif data == "orders":
                show_orders(chat_id)

            elif data == "pay":
                send(chat_id, payment_text(), html=True)

            elif data == "support":
                show_support(chat_id)

            elif data == "cats":
                show_categories(chat_id)

            elif data.startswith("cat:"):
                index = int(data.split(":", 1)[1])

                if 0 <= index < len(CATEGORIES):
                    show_products(chat_id, CATEGORIES[index])

            elif data.startswith("page:"):
                _, index, page = data.split(":")

                if 0 <= int(index) < len(CATEGORIES):
                    show_products(chat_id, CATEGORIES[int(index)], int(page))

            elif data.startswith("prod:"):
                show_product(
                    chat_id,
                    valid_id(data.split(":", 1)[1])
                )

            elif data.startswith("order:"):
                create_order(
                    chat_id,
                    username,
                    valid_id(data.split(":", 1)[1])
                )

            return jsonify(ok=True)

        message = update.get("message") or {}

        if not message:
            return jsonify(ok=True)

        chat_id = message["chat"]["id"]
        text = (message.get("text") or "").strip()

        sender = message.get("from") or {}

        if text.startswith("/start"):
            payload = text.split(maxsplit=1)[1] if " " in text else ""
            show_welcome(chat_id, sender.get("first_name", ""))

            # Deep link from the website: t.me/<bot>?start=prod_12
            if payload.startswith("prod_"):
                try:
                    show_product(chat_id, valid_id(payload[5:]))
                except ValueError:
                    pass

        elif is_admin(chat_id) and text.startswith("/"):
            handle_admin(chat_id, text)

        elif text == "🛍️ المنتجات":
            show_categories(chat_id)

        elif text == "🔥 الأحدث":
            show_latest(chat_id)

        elif text in ("📦 طلباتي", "/orders"):
            show_orders(chat_id)

        elif text == "💳 طرق الدفع":
            send(chat_id, payment_text(), html=True)

        elif text in ("📞 الدعم", "📞 التواصل", "/support"):
            show_support(chat_id)

        elif text == "🌐 اللغة" or text.startswith("/"):
            show_welcome(chat_id, sender.get("first_name", ""))

        elif is_admin(chat_id):
            send(chat_id, "استخدم /admin لعرض أوامر الإدارة.")

        elif forward_to_admin(message):
            send(chat_id, "✅ وصلت رسالتك. سيردّ عليك فريق الدعم قريباً.")

        else:
            send(chat_id, "تعذر إرسال رسالتك حالياً.", main_menu())

    except Exception:
        app.logger.exception("Webhook processing failed")

        if "message" in update:
            send(
                update["message"].get("chat", {}).get("id", ""),
                "حدث خطأ مؤقت. حاول مرة أخرى."
            )

    return jsonify(ok=True)


# =====================================================
# 7) لوحة الإدارة
# =====================================================

@app.route("/admin/login", methods=["GET", "POST"])
def web_admin_login():

    if request.method == "POST":

        if not ADMIN_PASSWORD:
            return "ADMIN_PASSWORD غير مضبوط في إعدادات الخادم.", 503

        ip = client_ip()

        if login_is_blocked(ip):
            return (
                "محاولات كثيرة. حاول مرة أخرى بعد 15 دقيقة.",
                429
            )

        password = request.form.get("password", "")

        if safe_equal(password, ADMIN_PASSWORD):
            LOGIN_ATTEMPTS.pop(ip, None)
            session.clear()
            session["gds_admin"] = True
            session.permanent = True
            session["_csrf_token"] = secrets.token_urlsafe(32)

            return redirect("/admin")

        record_failed_login(ip)
        return "كلمة المرور غير صحيحة.", 401

    if not session.get("_csrf_token"):
        session["_csrf_token"] = secrets.token_urlsafe(32)

    return render_template("login.html")


@app.route("/admin/logout", methods=["POST"])
@admin_page
def web_admin_logout():
    session.clear()
    return redirect("/admin/login")


@app.route("/admin", methods=["GET", "POST"])
@admin_page
def web_admin():

    con = db()
    notify = None

    try:
        with con.cursor() as cur:

            if request.method == "POST":

                action = request.form.get("action")

                if action in ("add", "edit"):

                    name = request.form.get("name", "").strip()
                    category = request.form.get("category", "")
                    price = money(request.form.get("price", ""))

                    if not name or category not in CATEGORIES:
                        return "تحقق من بيانات المنتج.", 400

                    description = request.form.get("description", "").strip() or None
                    image_url = request.form.get("image_url", "").strip()

                    if not image_url.startswith("https://"):
                        image_url = None

                    if action == "add":
                        cur.execute("""
                            INSERT INTO products(name,category,price,description,image_url)
                            VALUES(%s,%s,%s,%s,%s)
                        """, (name, category, str(price), description, image_url))

                    else:
                        cur.execute("""
                            UPDATE products
                            SET name=%s,category=%s,price=%s,
                                description=%s,image_url=%s
                            WHERE id=%s
                        """, (
                            name, category, str(price), description, image_url,
                            valid_id(request.form.get("id"))
                        ))

                elif action == "delete":

                    cur.execute("""
                        DELETE FROM products WHERE id=%s
                    """, (valid_id(request.form.get("id")),))

                elif action == "status":

                    status = request.form.get("status")

                    if status not in [
                        "جديد", "قيد المعالجة", "مكتمل", "مرفوض"
                    ]:
                        return "حالة الطلب غير صحيحة.", 400

                    order_id = valid_id(request.form.get("id"))

                    cur.execute("""
                        UPDATE orders SET status=%s
                        WHERE id=%s AND status IS DISTINCT FROM %s
                        RETURNING user_id
                    """, (status, order_id, status))

                    changed = cur.fetchone()

                    if changed:
                        notify = (
                            changed["user_id"],
                            f"📌 تم تحديث طلبك رقم {order_id}: {status}"
                        )

                elif action == "payment":

                    total = money(request.form.get("total_amount", ""))
                    paid = money(request.form.get("amount_paid", ""))

                    method = request.form.get(
                        "payment_method", ""
                    ).strip()

                    reference = (
                        request.form.get("payment_reference", "").strip()
                        or None
                    )

                    order_id = valid_id(request.form.get("id"))

                    if paid > total:
                        return "المبلغ المدفوع لا يمكن أن يتجاوز الإجمالي.", 400

                    if method not in PAYMENT_METHODS:
                        return "طريقة الدفع غير صحيحة.", 400

                    cur.execute("""
                        SELECT amount_paid, payment_status, user_id
                        FROM orders
                        WHERE id=%s
                        FOR UPDATE
                    """, (order_id,))

                    old = cur.fetchone()

                    if not old:
                        return "الطلب غير موجود.", 404

                    if (
                        payment_state(total, paid) == "مدفوع بالكامل"
                        and old["payment_status"] != "مدفوع بالكامل"
                    ):
                        notify = (
                            old["user_id"],
                            f"✅ تم استلام دفع طلبك رقم {order_id}. شكراً لك!"
                        )

                    old_paid = old["amount_paid"] or Decimal("0")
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
                        total, paid, method, reference,
                        payment_state(total, paid), order_id
                    ))

                    if difference != 0:
                        cur.execute("""
                            INSERT INTO payment_transactions(
                                order_id,amount,payment_method,payment_reference
                            )
                            VALUES(%s,%s,%s,%s)
                        """, (
                            order_id, difference, method, reference
                        ))

                else:
                    return "الإجراء غير معروف.", 400

                con.commit()

                if notify:
                    send(*notify)

                if request.form.get("next") == "orders":
                    return redirect("/admin/orders")

                return redirect("/admin")

            cur.execute("SELECT * FROM products ORDER BY id DESC")
            products = cur.fetchall()

            cur.execute("""
                SELECT * FROM orders ORDER BY id DESC LIMIT 100
            """)
            orders = cur.fetchall()

            cur.execute("SELECT COUNT(*) AS n FROM products")
            pc = cur.fetchone()["n"]

            cur.execute("SELECT COUNT(*) AS n FROM orders")
            oc = cur.fetchone()["n"]

            cur.execute("""
                SELECT COUNT(*) AS n FROM orders
                WHERE payment_status='مدفوع بالكامل'
            """)
            paid_count = cur.fetchone()["n"]

            cur.execute("""
                SELECT COALESCE(SUM(amount_paid),0) AS n FROM orders
            """)
            collected = cur.fetchone()["n"]

        return render_template(
            "dashboard.html",
            products=products,
            orders=orders,
            categories=CATEGORIES,
            methods=PAYMENT_METHODS,
            pc=pc,
            oc=oc,
            paid_count=paid_count,
            collected=collected
        )

    except ValueError as e:
        con.rollback()
        return str(e), 400

    except Exception:
        con.rollback()
        app.logger.exception("Dashboard error")
        return "حدث خطأ في لوحة الإدارة.", 500

    finally:
        con.close()


TEMPLATES["orders.html"] = r'''{% extends "base.html" %}
{% block title %}الطلبات{% endblock %}
{% block content %}
<h1>🧾 إدارة الطلبات</h1>
<div class="card">
<form method="get" class="row">
<input name="q" value="{{ q }}" placeholder="رقم الطلب، المنتج، أو الزبون">
<select name="status"><option value="">كل الحالات</option>{% for x in statuses %}<option {% if x==status %}selected{% endif %}>{{ x }}</option>{% endfor %}</select>
<select name="pay"><option value="">كل حالات الدفع</option>{% for x in pays %}<option {% if x==pay %}selected{% endif %}>{{ x }}</option>{% endfor %}</select>
<button class="gold">تصفية</button>
</form>
</div>
<div class="card">
<h3>الطلبات ({{ orders|length }})</h3>
{% for o in orders %}
<div class="card">
<b>#{{o.id}} — {{o.product}}</b>
<p>الزبون: {{o.username or 'بدون اسم'}} | Telegram: {{o.user_id}}</p>
<p><span class="pill {{ 'ok' if o.status=='مكتمل' else 'bad' if o.status=='مرفوض' else 'warn' if o.status=='قيد المعالجة' else 'info' }}">{{o.status}}</span> <span class="pill {{ 'ok' if o.payment_status=='مدفوع بالكامل' else 'warn' if o.payment_status=='دفع جزئي' else 'bad' }}">{{o.payment_status}}</span></p>

<form method="post" action="/admin" class="row">
<input type="hidden" name="_csrf_token" value="{{ csrf_token_value }}">
<input type="hidden" name="next" value="orders">
<input type="hidden" name="action" value="status">
<input type="hidden" name="id" value="{{o.id}}">
<select name="status">
{% for s in ['جديد','قيد المعالجة','مكتمل','مرفوض'] %}
<option {% if s==o.status %}selected{% endif %}>{{s}}</option>
{% endfor %}
</select>
<button>تحديث الحالة</button>
</form>

<div class="payment">
<p>الإجمالي: {{o.total_amount if o.total_amount is not none else 'غير محدد'}} DZD | المدفوع: {{o.amount_paid or 0}} DZD</p>
<form method="post" action="/admin">
<input type="hidden" name="_csrf_token" value="{{ csrf_token_value }}">
<input type="hidden" name="next" value="orders">
<input type="hidden" name="action" value="payment">
<input type="hidden" name="id" value="{{o.id}}">
<label>الإجمالي</label>
<input name="total_amount" type="number" min="0" step=".01" value="{{o.total_amount if o.total_amount is not none else ''}}" required>
<label>المدفوع</label>
<input name="amount_paid" type="number" min="0" step=".01" value="{{o.amount_paid or 0}}" required>
<select name="payment_method" required>
<option value="">طريقة الدفع</option>
{% for m in methods %}
<option value="{{m}}" {% if o.payment_method==m %}selected{% endif %}>{{m}}</option>
{% endfor %}
</select>
<input name="payment_reference" placeholder="مرجع الدفع" value="{{o.payment_reference or ''}}">
<button class="gold">حفظ الدفع</button>
</form>
<a class="btn" href="/admin/invoices/{{o.id}}" target="_blank">الفاتورة</a>
<a class="btn" href="/admin/deliveries">التسليم</a>
</div>
</div>
{% else %}<p>لا توجد طلبات.</p>{% endfor %}
</div>
{% endblock %}
'''

@app.route("/admin/orders")
@admin_page
def admin_orders():

    q = request.args.get("q", "").strip()
    status = request.args.get("status", "")
    pay = request.args.get("pay", "")

    sql = "SELECT * FROM orders WHERE TRUE"
    params = []

    if status:
        sql += " AND status = %s"
        params.append(status)

    if pay:
        sql += " AND payment_status = %s"
        params.append(pay)

    if q:
        sql += (
            " AND (CAST(id AS TEXT) = %s OR product ILIKE %s"
            " OR COALESCE(username,'') ILIKE %s OR user_id = %s)"
        )
        params += [q.lstrip("#"), f"%{q}%", f"%{q}%", q]

    con = db()

    try:
        with con.cursor() as cur:
            cur.execute(sql + " ORDER BY id DESC LIMIT 100", params)
            orders = cur.fetchall()
    finally:
        con.close()

    return render_template(
        "orders.html",
        orders=orders, q=q, status=status, pay=pay,
        methods=PAYMENT_METHODS,
        statuses=["جديد", "قيد المعالجة", "مكتمل", "مرفوض"],
        pays=["غير مدفوع", "دفع جزئي", "مدفوع بالكامل"]
    )


@app.route("/admin/settings", methods=["GET", "POST"])
@admin_page
def admin_settings():

    url = f"https://{request.host}/webhook"
    notice = ""

    if request.method == "POST":

        if not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", WEBHOOK_SECRET or ""):
            notice = "❌ اضبط WEBHOOK_SECRET في Render: حروف إنجليزية وأرقام و _ و - فقط."
        else:
            result = tg("setWebhook", {
                "url": url,
                "secret_token": WEBHOOK_SECRET,
                "allowed_updates": ["message", "callback_query"]
            })
            tg("setMyCommands", {"commands": [
                {"command": "start", "description": "فتح المتجر"},
                {"command": "orders", "description": "طلباتي"},
                {"command": "support", "description": "الدعم"}
            ]})
            notice = (
                "✅ تم ربط البوت بنجاح. أرسل /start للبوت."
                if result.get("ok")
                else "❌ " + str(result.get("description", "فشل الربط"))
            )

    variables = [
        ("BOT_TOKEN", BOT_TOKEN), ("ADMIN_CHAT_ID", ADMIN_CHAT_ID),
        ("WEBHOOK_SECRET", WEBHOOK_SECRET), ("DATABASE_URL", DATABASE_URL),
        ("CRON_SECRET", CRON_SECRET), ("PAYMENT_INFO", PAYMENT_INFO)
    ]

    return render_template(
        "settings.html",
        notice=notice, url=url,
        variables=[(name, bool(value)) for name, value in variables],
        bot=bot_username(),
        info=tg("getWebhookInfo").get("result") or {}
    )


TEMPLATES["settings.html"] = r'''{% extends "base.html" %}
{% block title %}ربط البوت{% endblock %}
{% block content %}
<h1>⚙️ ربط البوت والإعدادات</h1>
{% if notice %}<div class="card"><h3>{{ notice }}</h3></div>{% endif %}
<div class="card">
<h3>🤖 البوت: {% if bot %}@{{ bot }}{% else %}غير متصل (تحقق من BOT_TOKEN){% endif %}</h3>
<p>الرابط المطلوب: {{ url }}</p>
<p>الرابط المسجل: {{ info.url or 'لا يوجد' }}</p>
<p>رسائل في الانتظار: {{ info.pending_update_count or 0 }}</p>
{% if info.last_error_message %}<p><span class="pill bad">آخر خطأ: {{ info.last_error_message }}</span></p>{% endif %}
<form method="post">
<input type="hidden" name="_csrf_token" value="{{ csrf_token_value }}">
<button class="gold">🔗 ربط البوت الآن</button>
</form>
</div>
<div class="card">
<h3>متغيرات Render</h3>
{% for name, ok in variables %}<p>{{ name }} <span class="pill {{ 'ok' if ok else 'bad' }}">{{ 'مضبوط' if ok else 'غير مضبوط' }}</span></p>{% endfor %}
</div>
{% endblock %}
'''


@app.route("/admin/invoices/<int:order_id>")
@admin_page
def admin_invoice(order_id):

    con = db()

    try:
        with con.cursor() as cur:
            cur.execute("""
                SELECT * FROM orders WHERE id=%s
            """, (order_id,))

            order = cur.fetchone()

        if not order:
            abort(404)

        total = order["total_amount"]
        paid = order["amount_paid"] or Decimal("0")

        remaining = total - paid if total is not None else None

        return render_template("invoice.html", order=order, total=total, paid=paid, remaining=remaining)

    finally:
        con.close()


@app.route("/admin/customers")
@admin_page
def admin_customers():

    search = request.args.get("search", "").strip()
    con = db()

    try:
        with con.cursor() as cur:

            sql = """
                SELECT
                    user_id,
                    (ARRAY_AGG(username ORDER BY created_at DESC))[1] username,
                    COUNT(*) total_orders,
                    COUNT(*) FILTER (WHERE status='مكتمل') completed_orders,
                    MAX(created_at) last_order
                FROM orders
            """

            params = ()

            if search:
                sql += """
                    WHERE COALESCE(username,'') ILIKE %s
                    OR user_id ILIKE %s
                """
                params = (f"%{search}%", f"%{search}%")

            sql += """
                GROUP BY user_id
                ORDER BY MAX(created_at) DESC NULLS LAST
            """

            cur.execute(sql, params)
            rows = cur.fetchall()

        return render_template("customers.html", rows=rows, search=search)

    finally:
        con.close()


@app.route("/admin/customers/<user_id>")
@admin_page
def admin_customer_details(user_id):

    con = db()

    try:
        with con.cursor() as cur:

            cur.execute("""
                SELECT
                    (ARRAY_AGG(username ORDER BY created_at DESC))[1] username,
                    COUNT(*) total_orders,
                    COUNT(*) FILTER (WHERE status='مكتمل') completed_orders
                FROM orders
                WHERE user_id=%s
                GROUP BY user_id
            """, (user_id,))

            customer = cur.fetchone()

            if not customer:
                abort(404)

            cur.execute("""
                SELECT *
                FROM orders
                WHERE user_id=%s
                ORDER BY created_at DESC NULLS LAST,id DESC
            """, (user_id,))

            orders = cur.fetchall()

        return render_template("customer_details.html", customer=customer, uid=user_id, orders=orders)

    finally:
        con.close()


# =====================================================
# 8) واجهة المتجر
# =====================================================

@app.route("/")
def storefront():

    q = request.args.get("q", "").strip()
    current = request.args.get("c", "")
    category = ""

    if current.isdigit() and int(current) < len(CATEGORIES):
        category = CATEGORIES[int(current)]

    sql = "SELECT * FROM products WHERE TRUE"
    params = []

    if category:
        sql += " AND category = %s"
        params.append(category)

    if q:
        sql += " AND name ILIKE %s"
        params.append(f"%{q}%")

    products = []
    failed = False
    con = None

    try:
        con = db()

        with con.cursor() as cur:
            cur.execute(sql + " ORDER BY id DESC", params)
            products = cur.fetchall()

    except Exception:
        failed = True
        app.logger.exception("Storefront failed to load products")

    finally:
        if con:
            con.close()

    return render_template(
        "store.html",
        products=products,
        failed=failed,
        q=q,
        current=category,
        categories=CATEGORIES,
        icons=CATEGORY_ICONS,
        bot_username=bot_username(),
        store_name=STORE_NAME
    )


# =====================================================
# 9) التسليم الرقمي
# =====================================================

@app.route("/admin/deliveries", methods=["GET", "POST"])
@admin_page
def admin_deliveries():

    con = db()

    try:

        if request.method == "POST":

            action = request.form.get("action")
            order_id = valid_id(request.form.get("order_id", ""))

            if action == "save":

                content = request.form.get(
                    "delivery_content", ""
                ).strip()

                if not content:
                    return "أدخل بيانات التسليم.", 400

                with con.cursor() as cur:

                    cur.execute("""
                        SELECT id,user_id,total_amount,amount_paid
                        FROM orders
                        WHERE id=%s
                        FOR UPDATE
                    """, (order_id,))

                    order = cur.fetchone()

                    if not order:
                        return "الطلب غير موجود.", 404

                    if (
                        order["total_amount"] is None
                        or (order["amount_paid"] or 0) < order["total_amount"]
                    ):
                        return "لا يمكن تجهيز التسليم قبل دفع كامل المبلغ.", 400

                    cur.execute("""
                        INSERT INTO deliveries(
                            order_id,user_id,delivery_content,status
                        )
                        VALUES(%s,%s,%s,'جاهز')
                        ON CONFLICT(order_id)
                        DO UPDATE SET
                            user_id=EXCLUDED.user_id,
                            delivery_content=EXCLUDED.delivery_content,
                            status='جاهز',
                            sent_at=NULL,
                            attempt_at=NULL,
                            last_error=NULL
                        WHERE deliveries.status <> 'تم الإرسال'
                        RETURNING id
                    """, (order_id, order["user_id"], content))

                    saved = cur.fetchone()

                    if not saved:
                        con.rollback()
                        return (
                            "هذا التسليم أُرسل سابقاً. "
                            "لا يمكن استبداله تلقائياً لتجنب تكرار الإرسال."
                        ), 409

                con.commit()
                return redirect("/admin/deliveries")

            elif action == "send":

                with con.cursor() as cur:

                    cur.execute("""
                        SELECT
                            d.*,
                            o.product,
                            o.total_amount,
                            o.amount_paid
                        FROM deliveries d
                        JOIN orders o ON o.id=d.order_id
                        WHERE d.order_id=%s
                        FOR UPDATE OF d
                    """, (order_id,))

                    delivery = cur.fetchone()

                    if not delivery:
                        return "بيانات التسليم غير موجودة.", 404

                    if delivery["status"] == "تم الإرسال":
                        return "تم إرسال هذا التسليم سابقاً.", 409

                    if delivery["status"] == "جار الإرسال":
                        return (
                            "هناك محاولة إرسال سابقة لم تُحسم. "
                            "تحقق من Telegram قبل اتخاذ أي إجراء."
                        ), 409

                    if (
                        delivery["total_amount"] is None
                        or (delivery["amount_paid"] or 0)
                        < delivery["total_amount"]
                    ):
                        return "الدفع غير مكتمل. تم منع التسليم.", 400

                    cur.execute("""
                        UPDATE deliveries
                        SET status='جار الإرسال',
                            attempt_at=CURRENT_TIMESTAMP,
                            last_error=NULL
                        WHERE id=%s
                    """, (delivery["id"],))

                # Commit the claim before contacting Telegram.
                con.commit()

                message = (
                    f"🎉 تم تجهيز طلبك رقم {delivery['order_id']}!\n"
                    f"المنتج: {delivery['product']}\n\n"
                    f"بيانات التسليم:\n"
                    f"{delivery['delivery_content']}\n\n"
                    "شكراً لثقتك في Global Digital Shop."
                )

                success = send(delivery["user_id"], message)

                with con.cursor() as cur:

                    if success:
                        cur.execute("""
                            UPDATE deliveries
                            SET status='تم الإرسال',
                                sent_at=CURRENT_TIMESTAMP,
                                last_error=NULL
                            WHERE id=%s
                        """, (delivery["id"],))

                    else:
                        cur.execute("""
                            UPDATE deliveries
                            SET status='فشل الإرسال',
                                last_error=%s
                            WHERE id=%s
                        """, (
                            "تعذر تأكيد نتيجة Telegram. تحقق يدوياً قبل إعادة المحاولة.",
                            delivery["id"]
                        ))

                con.commit()

                if not success:
                    return (
                        "تعذر تأكيد الإرسال. تحقق من محادثة Telegram "
                        "قبل إعادة المحاولة."
                    ), 502

                return redirect("/admin/deliveries")

            else:
                return "إجراء غير معروف.", 400

        with con.cursor() as cur:

            cur.execute("""
                SELECT
                    d.*,
                    o.product,
                    o.payment_status,
                    o.total_amount,
                    o.amount_paid
                FROM deliveries d
                JOIN orders o ON o.id=d.order_id
                ORDER BY d.id DESC
            """)

            deliveries = cur.fetchall()

            cur.execute("""
                SELECT id,user_id,product,total_amount,amount_paid
                FROM orders
                WHERE total_amount IS NOT NULL
                AND amount_paid >= total_amount
                ORDER BY id DESC
            """)

            paid_orders = cur.fetchall()

        return render_template("deliveries.html", deliveries=deliveries, paid_orders=paid_orders)

    except ValueError as e:
        con.rollback()
        return str(e), 400

    except Exception:
        con.rollback()
        app.logger.exception("Delivery management error")
        return "حدث خطأ في إدارة التسليم.", 500

    finally:
        con.close()


# =====================================================
# 10) الاشتراكات
# =====================================================

@app.route("/admin/subscriptions", methods=["GET", "POST"])
@admin_page
def admin_subscriptions():

    con = db()

    try:

        if request.method == "POST":

            action = request.form.get("action")

            with con.cursor() as cur:

                if action == "create":

                    order_id = valid_id(
                        request.form.get("order_id", "")
                    )

                    start = parse_date(
                        request.form.get("start_date", "")
                    )

                    days = int(
                        request.form.get("duration_days", "0")
                    )

                    if not 1 <= days <= 3650:
                        return "مدة الاشتراك يجب أن تكون بين يوم و3650 يوماً.", 400

                    cur.execute("""
                        SELECT *
                        FROM orders
                        WHERE id=%s
                        FOR UPDATE
                    """, (order_id,))

                    order = cur.fetchone()

                    if not order:
                        return "الطلب غير موجود.", 404

                    if (
                        order["total_amount"] is None
                        or (order["amount_paid"] or 0) < order["total_amount"]
                    ):
                        return "لا يمكن إنشاء اشتراك لطلب غير مدفوع بالكامل.", 400

                    # Prevent accidental duplicate subscriptions for one order.
                    cur.execute("""
                        SELECT id FROM subscriptions
                        WHERE order_id=%s
                        LIMIT 1
                    """, (order_id,))

                    if cur.fetchone():
                        return "يوجد اشتراك مسجل لهذا الطلب بالفعل.", 409

                    end = start + timedelta(days=days - 1)

                    if start > date.today():
                        status = "قادم"
                    elif end >= date.today():
                        status = "نشط"
                    else:
                        status = "منتهي"

                    cur.execute("""
                        INSERT INTO subscriptions(
                            order_id,user_id,product,start_date,end_date,status
                        )
                        VALUES(%s,%s,%s,%s,%s,%s)
                    """, (
                        order_id,
                        order["user_id"],
                        order["product"],
                        start,
                        end,
                        status
                    ))

                elif action == "extend":

                    subscription_id = valid_id(
                        request.form.get("subscription_id", "")
                    )

                    days = int(
                        request.form.get("duration_days", "0")
                    )

                    if not 1 <= days <= 3650:
                        return "مدة التجديد غير صحيحة.", 400

                    # FIX: an expired subscription is extended from today
                    # with the same inclusive counting used at creation
                    # (end = start + days - 1), so no extra day is added.
                    cur.execute("""
                        UPDATE subscriptions
                        SET end_date = GREATEST(
                            end_date,
                            CURRENT_DATE - 1
                        ) + %s,
                        status = CASE
                            WHEN start_date > CURRENT_DATE THEN 'قادم'
                            ELSE 'نشط'
                        END
                        WHERE id=%s
                        RETURNING id
                    """, (days, subscription_id))

                    if not cur.fetchone():
                        return "الاشتراك غير موجود.", 404

                    # FIX: reset reminder history so a renewed subscription
                    # receives its 7-day, 1-day and expiry reminders again.
                    cur.execute("""
                        DELETE FROM subscription_notifications
                        WHERE subscription_id=%s
                    """, (subscription_id,))

                    cur.execute("""
                        DELETE FROM subscription_notification_jobs
                        WHERE subscription_id=%s
                    """, (subscription_id,))

                else:
                    return "إجراء غير معروف.", 400

            con.commit()
            return redirect("/admin/subscriptions")

        with con.cursor() as cur:

            cur.execute("""
                SELECT id,user_id,product,total_amount,amount_paid
                FROM orders
                WHERE total_amount IS NOT NULL
                AND amount_paid >= total_amount
                ORDER BY id DESC
            """)

            paid_orders = cur.fetchall()

            cur.execute("""
                SELECT s.*,o.username
                FROM subscriptions s
                LEFT JOIN orders o ON o.id=s.order_id
                ORDER BY s.end_date DESC,s.id DESC
            """)

            subscriptions = cur.fetchall()

        today = date.today()

        for sub in subscriptions:
            if sub["start_date"] > today:
                sub["display_status"] = "قادم"
            elif sub["end_date"] < today:
                sub["display_status"] = "منتهي"
            else:
                sub["display_status"] = "نشط"

        return render_template("subscriptions.html", paid_orders=paid_orders, subscriptions=subscriptions, today=today.isoformat())

    except (ValueError, TypeError) as e:
        con.rollback()
        return str(e) or "بيانات غير صحيحة.", 400

    except Exception:
        con.rollback()
        app.logger.exception("Subscription management error")
        return "حدث خطأ في إدارة الاشتراكات.", 500

    finally:
        con.close()


def process_subscription_reminders():

    con = db()
    sent_count = 0

    try:

        with con.cursor() as cur:
            # FIX: only look at subscriptions that ended within the last
            # 3 days or end within the next 7 days. Without the lower bound
            # every old expired subscription received an "expired" message.
            cur.execute("""
                SELECT
                    s.id,
                    s.user_id,
                    s.product,
                    s.start_date,
                    s.end_date
                FROM subscriptions s
                WHERE s.start_date <= CURRENT_DATE
                  AND s.end_date BETWEEN CURRENT_DATE - INTERVAL '3 days'
                                     AND CURRENT_DATE + INTERVAL '7 days'
                ORDER BY s.end_date
            """)
            subscriptions = cur.fetchall()

        con.commit()

        today = date.today()

        for sub in subscriptions:

            remaining = (sub["end_date"] - today).days

            if remaining == 7:
                reminder_type = "7_days"
                message = (
                    "🔔 تذكير من Global Digital Shop\n"
                    f"اشتراكك في {sub['product']} سينتهي بعد 7 أيام.\n"
                    f"تاريخ الانتهاء: {sub['end_date']}\n"
                    "يمكنك التواصل معنا للتجديد."
                )

            elif remaining == 1:
                reminder_type = "1_day"
                message = (
                    "⚠️ تذكير مهم\n"
                    f"اشتراكك في {sub['product']} سينتهي غداً.\n"
                    f"تاريخ الانتهاء: {sub['end_date']}\n"
                    "تواصل معنا لتجديد الاشتراك."
                )

            elif remaining < 0:
                reminder_type = "expired"
                message = (
                    f"انتهى اشتراكك في {sub['product']}.\n"
                    f"تاريخ الانتهاء: {sub['end_date']}\n"
                    "يسعدنا مساعدتك في التجديد."
                )

            else:
                continue

            # Check successful notification before claiming a job.
            with con.cursor() as cur:
                cur.execute("""
                    SELECT id
                    FROM subscription_notifications
                    WHERE subscription_id=%s
                      AND reminder_type=%s
                    LIMIT 1
                """, (sub["id"], reminder_type))

                already_sent = cur.fetchone()

            con.commit()

            if already_sent:
                continue

            # Claim atomically. A stale claim can be recovered after 30 minutes.
            with con.cursor() as cur:
                cur.execute("""
                    INSERT INTO subscription_notification_jobs(
                        subscription_id,reminder_type,claimed_at
                    )
                    VALUES(%s,%s,CURRENT_TIMESTAMP)
                    ON CONFLICT(subscription_id,reminder_type)
                    DO UPDATE SET claimed_at=CURRENT_TIMESTAMP
                    WHERE subscription_notification_jobs.claimed_at
                          < CURRENT_TIMESTAMP - INTERVAL '30 minutes'
                    RETURNING subscription_id
                """, (sub["id"], reminder_type))

                claimed = cur.fetchone()

            con.commit()

            if not claimed:
                continue

            success = send(sub["user_id"], message)

            with con.cursor() as cur:

                if success:
                    cur.execute("""
                        INSERT INTO subscription_notifications(
                            subscription_id,reminder_type
                        )
                        VALUES(%s,%s)
                        ON CONFLICT DO NOTHING
                    """, (sub["id"], reminder_type))

                    sent_count += 1

                else:
                    cur.execute("""
                        DELETE FROM subscription_notification_jobs
                        WHERE subscription_id=%s
                          AND reminder_type=%s
                    """, (sub["id"], reminder_type))

            con.commit()

        return sent_count

    except Exception:
        con.rollback()
        app.logger.exception("Subscription reminders failed")
        raise

    finally:
        con.close()


@app.route(
    "/admin/run-subscription-reminders",
    methods=["POST"]
)
@admin_page
def run_subscription_reminders():

    try:
        count = process_subscription_reminders()

        return jsonify(
            status="success",
            messages_sent=count
        )

    except Exception:
        app.logger.exception("Manual reminder run failed")
        return jsonify(status="error"), 500


@app.route(
    "/cron/subscription-reminders",
    methods=["POST"]
)
def cron_subscription_reminders():

    if not CRON_SECRET:
        return jsonify(
            error="CRON_SECRET is not configured"
        ), 503

    supplied = request.headers.get("X-Cron-Secret", "")

    if not supplied or not safe_equal(supplied, CRON_SECRET):
        return jsonify(error="Unauthorized"), 401

    try:
        count = process_subscription_reminders()

        return jsonify(
            status="success",
            messages_sent=count
        )

    except Exception:
        app.logger.exception("Cron reminder error")
        return jsonify(status="error"), 500


# =====================================================
# 11) المالية والمصاريف
# =====================================================

@app.route("/admin/finance")
@admin_page
def admin_finance():

    con = db()

    try:
        with con.cursor() as cur:

            cur.execute("""
                SELECT COALESCE(SUM(amount_paid),0) total
                FROM orders
            """)
            total_revenue = cur.fetchone()["total"]

            cur.execute("""
                SELECT COALESCE(SUM(amount),0) total
                FROM expenses
            """)
            total_expenses = cur.fetchone()["total"]

            cur.execute("""
                SELECT COALESCE(SUM(amount),0) total
                FROM payment_transactions
                WHERE created_at >= date_trunc('month',CURRENT_DATE)
            """)
            monthly_revenue = cur.fetchone()["total"]

            cur.execute("""
                SELECT COALESCE(SUM(amount),0) total
                FROM expenses
                WHERE expense_date >= date_trunc('month',CURRENT_DATE)::date
            """)
            monthly_expenses = cur.fetchone()["total"]

            cur.execute("""
                SELECT COALESCE(SUM(amount),0) total
                FROM payment_transactions
                WHERE created_at::date=CURRENT_DATE
            """)
            daily_revenue = cur.fetchone()["total"]

            cur.execute("""
                SELECT COALESCE(SUM(amount),0) total
                FROM expenses
                WHERE expense_date=CURRENT_DATE
            """)
            daily_expenses = cur.fetchone()["total"]

            cur.execute("""
                SELECT COALESCE(SUM(total_amount - COALESCE(amount_paid,0)),0) total
                FROM orders
                WHERE total_amount IS NOT NULL
                AND status IS DISTINCT FROM 'مرفوض'
            """)
            outstanding = cur.fetchone()["total"]

            cur.execute("""
                SELECT *
                FROM expenses
                ORDER BY expense_date DESC,id DESC
                LIMIT 10
            """)
            recent_expenses = cur.fetchall()

            cur.execute("""
                WITH x AS (
                    SELECT
                        date_trunc('month',created_at)::date m,
                        SUM(amount) revenue,
                        0::numeric expenses
                    FROM payment_transactions
                    GROUP BY 1

                    UNION ALL

                    SELECT
                        date_trunc('month',expense_date)::date m,
                        0::numeric,
                        SUM(amount)
                    FROM expenses
                    GROUP BY 1
                )
                SELECT
                    to_char(m,'YYYY-MM') AS month,
                    round(sum(revenue),2) AS revenue,
                    round(sum(expenses),2) AS expenses,
                    round(sum(revenue)-sum(expenses),2) AS profit
                FROM x
                GROUP BY m
                ORDER BY m DESC
                LIMIT 12
            """)
            monthly_rows = cur.fetchall()

        return render_template(
            "finance.html",
            total_revenue=total_revenue,
            total_expenses=total_expenses,
            net_profit=total_revenue-total_expenses,
            monthly_revenue=monthly_revenue,
            monthly_expenses=monthly_expenses,
            monthly_profit=monthly_revenue-monthly_expenses,
            daily_revenue=daily_revenue,
            daily_expenses=daily_expenses,
            daily_profit=daily_revenue-daily_expenses,
            recent_expenses=recent_expenses,
            monthly_rows=monthly_rows,
            outstanding=outstanding
        )

    except Exception as error:
        con.rollback()
        app.logger.exception("Finance page failed")
        # Only the logged-in admin can reach this page.
        return (
            "حدث خطأ أثناء تحميل الإدارة المالية: "
            f"{type(error).__name__}: {str(error)[:300]}"
        ), 500, {"Content-Type": "text/plain; charset=utf-8"}

    finally:
        con.close()


@app.route("/admin/expenses", methods=["GET", "POST"])
@admin_page
def admin_expenses():

    con = db()

    try:

        if request.method == "POST":

            action = request.form.get("action")

            with con.cursor() as cur:

                if action in ("add", "edit"):

                    title = request.form.get("title", "").strip()
                    category = request.form.get("category", "")
                    amount = money(request.form.get("amount", ""))

                    if (
                        not title
                        or category not in EXPENSE_CATEGORIES
                        or amount <= 0
                    ):
                        return "تحقق من بيانات المصروف والمبلغ.", 400

                    expense_date = request.form.get(
                        "expense_date", ""
                    ).strip()

                    description = (
                        request.form.get("description", "").strip()
                        or None
                    )

                    if action == "add":

                        if expense_date:
                            cur.execute("""
                                INSERT INTO expenses(
                                    title,category,amount,description,expense_date
                                )
                                VALUES(%s,%s,%s,%s,%s)
                            """, (
                                title, category, amount,
                                description, parse_date(expense_date)
                            ))

                        else:
                            cur.execute("""
                                INSERT INTO expenses(
                                    title,category,amount,description
                                )
                                VALUES(%s,%s,%s,%s)
                            """, (title, category, amount, description))

                    else:

                        if not expense_date:
                            return "تاريخ المصروف مطلوب عند التعديل.", 400

                        cur.execute("""
                            UPDATE expenses
                            SET title=%s,
                                category=%s,
                                amount=%s,
                                description=%s,
                                expense_date=%s
                            WHERE id=%s
                        """, (
                            title, category, amount, description,
                            parse_date(expense_date),
                            valid_id(request.form.get("id"))
                        ))

                elif action == "delete":

                    cur.execute("""
                        DELETE FROM expenses WHERE id=%s
                    """, (valid_id(request.form.get("id")),))

                else:
                    return "إجراء غير معروف.", 400

            con.commit()
            return redirect("/admin/expenses")

        with con.cursor() as cur:

            cur.execute("""
                SELECT * FROM expenses
                ORDER BY expense_date DESC,id DESC
            """)
            expenses = cur.fetchall()

            cur.execute("""
                SELECT COALESCE(SUM(amount),0) total
                FROM expenses
            """)
            total = cur.fetchone()["total"]

        return render_template(
            "expenses.html",
            expenses=expenses,
            total=total,
            categories=EXPENSE_CATEGORIES
        )

    except ValueError as e:
        con.rollback()
        return str(e), 400

    except Exception:
        con.rollback()
        app.logger.exception("Expense page failed")
        return "حدث خطأ أثناء إدارة المصاريف.", 500

    finally:
        con.close()


# =====================================================
# 12) التشغيل
# =====================================================

@app.route("/health")
def health():

    con = None

    try:
        con = db()

        with con.cursor() as cur:
            cur.execute("SELECT 1")

        return jsonify(
            status="running",
            database="connected",
            store="Global Digital Shop"
        )

    except Exception:
        app.logger.exception("Health check failed")

        return jsonify(
            status="error",
            database="disconnected"
        ), 503

    finally:
        if con:
            con.close()


# Safe additive initialization: no DROP TABLE or TRUNCATE statements.
init_db()


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", "10000"))
    )
