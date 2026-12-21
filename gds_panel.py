"""
gds_panel.py  —  لوحة الإدارة الموسّعة لـ Global Digital Shop

صفحات جديدة (كلها محمية بنفس تسجيل دخول الإدارة وحماية CSRF الموجودة في app.py):
  /admin/orders      إدارة الطلبات: بحث، فلاتر، ترقيم صفحات، تغيير الحالة، تصدير CSV
  /admin/products    إدارة المنتجات: بحث، فلاتر، إضافة/تعديل، نشر/إخفاء جماعي، تصدير CSV
  /admin/analytics   تحليلات: مبيعات 30 يوماً، أكثر المنتجات طلباً، توزيع الحالات، نمو البوت
  /admin/bot         زبائن البوت، صندوق الدعم والرد، الإذاعة
  /admin/settings    إعدادات المتجر والبوت وفحص حالة الـ webhook
"""

import csv
import io
from urllib.parse import urlencode

import requests
from flask import redirect, render_template_string, request, session, Response

from gds_bot import (
    ORDER_STATUSES, bot_commands, fmt_amount, get_settings, like_pattern,
    send_text, set_order_status, set_setting, start_broadcast, tg,
)
import gds_bot as bot

PER_PAGE = 25

SETTING_FIELDS = [
    ("welcome_text", "رسالة الترحيب في البوت", "area"),
    ("about_text", "نص «عن المتجر»", "area"),
    ("support_hours", "ساعات الدعم", "line"),
    ("pay_paypal", "تعليمات الدفع عبر PayPal (تظهر للزبون بعد الطلب)", "area"),
    ("pay_baridimob", "تعليمات الدفع عبر BaridiMob (الاسم/RIP/الحساب)", "area"),
    ("alert_purchase", "تنبيه تلغرام عند كل شراء من الرصيد (1=نعم، 0=لا)", "line"),
    ("alert_low_stock", "تنبيه المخزون المنخفض (1=نعم، 0=لا)", "line"),
    ("low_stock_threshold", "حد المخزون المنخفض (عدد الأكواد)", "line"),
]


# =====================================================
# القالب العام
# =====================================================

BASE = """<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#101b31">
<title>{{ title }} | GDS</title>
<style>
:root{--navy:#101b31;--navy2:#172844;--gold:#d5a94f;--bg:#f4f6fa;--ink:#202c40;--muted:#7c8798;--line:#e8edf4;--green:#16845b;--red:#c14c55;--blue:#3d6fc4;--shadow:0 8px 28px rgba(18,35,60,.06)}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font-family:Arial,"Segoe UI",sans-serif;font-size:13px}
a{text-decoration:none;color:inherit}.shell{min-height:100vh;display:flex}
.sidebar{width:236px;background:linear-gradient(180deg,var(--navy),#0b1425);color:#fff;padding:22px 14px;flex-shrink:0}
.brand{display:flex;align-items:center;gap:11px;padding:4px 8px 22px;border-bottom:1px solid #ffffff18}
.mark{width:40px;height:40px;border-radius:12px;background:var(--gold);color:var(--navy);display:grid;place-items:center;font-weight:900;font-size:18px}
.brand b{display:block;letter-spacing:1px;font-size:15px}.brand small{color:#aeb9c9;font-size:9px;letter-spacing:1.3px}
.navt{font-size:10px;color:#77859a;margin:20px 10px 7px;letter-spacing:1px}
.nav a{display:flex;gap:10px;align-items:center;color:#c4ccda;padding:10px 12px;margin:3px 0;border-radius:9px;font-size:12.5px}
.nav a:hover,.nav a.on{background:#ffffff14;color:#fff}.nav a.on{border-right:3px solid var(--gold)}
.main{flex:1;min-width:0;padding:24px 28px 50px}
.top{display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:20px;flex-wrap:wrap}
.top h1{margin:0;font-size:22px}.top .sub{color:var(--muted);font-size:12px;margin-top:4px}
.panel{background:#fff;border:1px solid var(--line);border-radius:14px;padding:18px;box-shadow:var(--shadow);margin-bottom:16px;min-width:0}
.panel h3{margin:0 0 12px;font-size:14px}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-bottom:16px}
.stat{background:#fff;border:1px solid var(--line);border-radius:13px;padding:14px;box-shadow:var(--shadow)}
.stat small{color:var(--muted);font-size:11px}.stat strong{display:block;font-size:22px;margin-top:6px}
.tabs{display:flex;gap:7px;flex-wrap:wrap;margin-bottom:12px}
.tabs a{padding:8px 13px;border-radius:20px;background:#fff;border:1px solid var(--line);font-size:12px;color:#526176}
.tabs a.on{background:var(--navy);color:#fff;border-color:var(--navy)}
.filters{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px}
input,select,textarea{font:inherit;border:1px solid #dfe5ed;border-radius:8px;padding:9px 10px;background:#fff;max-width:100%}
input:focus,select:focus,textarea:focus{outline:none;border-color:#c8a65b;box-shadow:0 0 0 3px #d9b35f22}
textarea{width:100%;min-height:80px}.filters input[type=text],.filters input[type=search]{min-width:200px;flex:1}
button,.btn{border:0;border-radius:8px;padding:9px 13px;background:var(--navy2);color:#fff;font-weight:bold;font-size:12px;cursor:pointer;display:inline-block}
button.gold,.btn.gold{background:var(--gold);color:#17243a}button.ok{background:#e8f6ef;color:var(--green)}
button.bad{background:#fff0f0;color:var(--red)}button.ghost,.btn.ghost{background:#eef1f6;color:#3b4a60}
button.sm{padding:6px 9px;font-size:11px}form.inline{display:inline}
.tw{overflow-x:auto;border:1px solid var(--line);border-radius:11px}
table{width:100%;border-collapse:collapse;min-width:640px}
th,td{text-align:right;padding:10px 9px;border-bottom:1px solid var(--line);font-size:12px;white-space:nowrap;vertical-align:middle}
th{background:#fafbfd;color:var(--muted);font-weight:700}tr:hover td{background:#fbfcfe}
.pill{display:inline-block;padding:4px 9px;border-radius:20px;font-size:11px;background:#f2f4f8;color:#5f6d80}
.pill.good{background:#e8f6ef;color:var(--green)}.pill.warn{background:#fff5df;color:#a47620}
.pill.bad{background:#fff0f0;color:var(--red)}.pill.info{background:#e9f0fc;color:var(--blue)}
.flash{padding:11px 14px;border-radius:10px;margin-bottom:14px;font-size:12.5px}
.flash.ok{background:#e8f6ef;color:var(--green)}.flash.err{background:#fff0f0;color:var(--red)}
.pg{display:flex;gap:6px;justify-content:center;margin-top:14px;flex-wrap:wrap}
.pg a,.pg span{padding:7px 11px;border-radius:8px;background:#fff;border:1px solid var(--line);font-size:12px}
.pg span{background:var(--navy);color:#fff;border-color:var(--navy)}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:14px}.grid3{display:grid;grid-template-columns:repeat(3,1fr);gap:14px}
.fgrid{display:grid;grid-template-columns:1fr 1fr;gap:12px}.fgrid label{display:block;font-size:12px;color:var(--muted)}
.fgrid input,.fgrid select{width:100%;margin-top:5px}.full{grid-column:1/-1}
.muted{color:var(--muted);font-size:11.5px;line-height:1.8}
.bars{display:flex;align-items:flex-end;gap:3px;height:130px;border-bottom:1px solid var(--line)}
.bars div{flex:1;background:linear-gradient(180deg,#e5c578,var(--gold));border-radius:4px 4px 0 0;min-height:2px}
.hbar{display:flex;align-items:center;gap:8px;margin:7px 0;font-size:12px}
.hbar .n{width:140px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hbar .b{flex:1;height:10px;background:#eef1f6;border-radius:8px;overflow:hidden}.hbar .b i{display:block;height:100%;background:var(--gold)}
@media(max-width:900px){.shell{display:block}.sidebar{width:100%;padding:12px}.nav{display:flex;overflow-x:auto;gap:4px}
.nav a{white-space:nowrap;margin:0}.navt,.brand small{display:none}.main{padding:16px 12px}.grid2,.grid3,.fgrid{grid-template-columns:1fr}}
</style></head><body><div class="shell">
<aside class="sidebar">
<div class="brand"><div class="mark">G</div><div><b>GLOBAL DIGITAL</b><small>SHOP · ADMIN</small></div></div>
<div class="navt">الإدارة اليومية</div>
<nav class="nav">
<a href="/admin" class="{{ 'on' if active=='home' }}">⌂ لوحة التحكم</a>
<a href="/admin/orders" class="{{ 'on' if active=='orders' }}">▤ الطلبات</a>
<a href="/admin/products" class="{{ 'on' if active=='products' }}">▣ المنتجات</a>
<a href="/admin/bot" class="{{ 'on' if active=='bot' }}">✉ البوت والزبائن</a>
<a href="/admin/rs" class="{{ 'on' if active=='rs' }}">⇆ نظام الموزّعين</a>
<a href="/admin/analytics" class="{{ 'on' if active=='analytics' }}">◔ التحليلات</a>
<a href="/admin/settings" class="{{ 'on' if active=='settings' }}">⚙ الإعدادات</a>
</nav>
<div class="navt">منصة الموزّعين</div>
<nav class="nav">
<a href="/admin/clients" class="{{ 'on' if active=='clients' }}">♙ الزبائن والأرصدة</a>
<a href="/admin/inventory" class="{{ 'on' if active=='inventory' }}">▦ المخزون</a>
<a href="/admin/price-groups" class="{{ 'on' if active=='groups' }}">％ مجموعات الأسعار</a>
<a href="/admin/apps" class="{{ 'on' if active=='apps' }}">▤ متجر التطبيقات</a>
<a href="/client" target="_blank">↗ بوابة الزبون</a>
</nav>
<div class="navt">المال والتشغيل</div>
<nav class="nav">
<a href="/admin/customers">♙ الزبائن</a><a href="/admin/finance">◈ المالية</a>
<a href="/admin/wallet">▣ المحفظة</a><a href="/admin/wallet/deposits">＋ شحن المحفظة</a>
<a href="/admin/expenses">↗ المصاريف</a><a href="/admin/deliveries">⇢ التسليم</a>
<a href="/admin/subscriptions">◷ الاشتراكات</a>
</nav></aside>
<main class="main">
<div class="top"><div><h1>{{ title }}</h1>{% if subtitle %}<div class="sub">{{ subtitle }}</div>{% endif %}</div>
<form method="post" action="/admin/logout" class="inline"><input type="hidden" name="_csrf_token" value="{{ csrf_token_value }}"><button class="ghost" type="submit">تسجيل الخروج ↗</button></form></div>
{% if flash %}<div class="flash {{ flash[0] }}">{{ flash[1] }}</div>{% endif %}
<!--BODY-->
</main></div></body></html>"""

CSRF = '<input type="hidden" name="_csrf_token" value="{{ csrf_token_value }}">'


# =====================================================
# أدوات مساعدة
# =====================================================

def safe_int(value, default=1, minimum=1):
    try:
        return max(minimum, int(value))
    except (TypeError, ValueError):
        return default


def pages_list(page, pages):
    """أرقام الصفحات المعروضة (مع اختصار)."""
    keep = sorted({1, pages, page - 1, page, page + 1} & set(range(1, pages + 1)))
    return keep


def csv_safe(value):
    text = "" if value is None else str(value)
    if text[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text   # يمنع تنفيذ الصيغ عند فتح الملف في Excel
    return text


def csv_response(filename, header, rows):
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(header)
    for row in rows:
        writer.writerow([csv_safe(v) for v in row])
    return Response(
        "\ufeff" + buf.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


def safe_next(default):
    target = request.form.get("next", "")
    if target.startswith("/admin") and "//" not in target and "\\" not in target:
        return target
    return default


def flash(kind, message):
    session["_flash"] = (kind, message)


def status_cls(value):
    return {"مكتمل": "good", "قيد المعالجة": "warn", "جديد": "info", "مرفوض": "bad"}.get(value, "")


def pay_cls(value):
    return {"مدفوع بالكامل": "good", "دفع جزئي": "warn", "غير مدفوع": "bad"}.get(value, "")


def dt(value, fmt="%Y-%m-%d %H:%M"):
    return value.strftime(fmt) if value else "—"


# =====================================================
# التركيب
# =====================================================

def install(app, *, db, admin_page, money, categories, bot_token, webhook_secret, admin_chat_id):

    app.jinja_env.filters.update(
        gdsmoney=fmt_amount, gdsdt=dt, status_cls=status_cls, pay_cls=pay_cls
    )

    def page(title, active, body, subtitle="", status=200, **ctx):
        template = BASE.replace("<!--BODY-->", body)
        html_out = render_template_string(
            template, title=title, active=active, subtitle=subtitle,
            flash=session.pop("_flash", None), **ctx,
        )
        return html_out, status

    # ------------------------------------------------------------
    # الطلبات
    # ------------------------------------------------------------

    def order_filters():
        q = request.args.get("q", "").strip()[:80]
        status = request.args.get("status", "")
        pay = request.args.get("pay", "")
        where, params = ["TRUE"], []
        if q:
            number = q.lstrip("#")
            if number.isdigit():
                where.append("(o.id=%s OR o.user_id=%s)")
                params += [int(number), number]
            else:
                pattern = like_pattern(q)
                where.append("(o.product ILIKE %s OR o.username ILIKE %s OR o.customer_name ILIKE %s "
                             "OR o.customer_contact ILIKE %s)")
                params += [pattern] * 4
        if status in ORDER_STATUSES:
            where.append("o.status=%s")
            params.append(status)
        if pay in ("غير مدفوع", "دفع جزئي", "مدفوع بالكامل"):
            where.append("o.payment_status=%s")
            params.append(pay)
        return " AND ".join(where), params, {"q": q, "status": status, "pay": pay}

    ORDERS_BODY = """
<div class="stats">
 <div class="stat"><small>كل الطلبات</small><strong>{{ counts.total }}</strong></div>
 <div class="stat"><small>🆕 جديدة</small><strong>{{ counts.new }}</strong></div>
 <div class="stat"><small>⚙️ قيد المعالجة</small><strong>{{ counts.proc }}</strong></div>
 <div class="stat"><small>⏳ بانتظار الدفع</small><strong>{{ counts.unpaid }}</strong></div>
</div>
<div class="panel">
<form class="filters" method="get">
 <input type="search" name="q" value="{{ f.q }}" placeholder="بحث: رقم الطلب، المنتج، الزبون، @username، Telegram ID">
 <select name="status"><option value="">كل الحالات</option>{% for s in statuses %}<option {{ 'selected' if f.status==s }}>{{ s }}</option>{% endfor %}</select>
 <select name="pay"><option value="">كل حالات الدفع</option>{% for s in ['غير مدفوع','دفع جزئي','مدفوع بالكامل'] %}<option {{ 'selected' if f.pay==s }}>{{ s }}</option>{% endfor %}</select>
 <button class="gold" type="submit">تصفية</button>
 <a class="btn ghost" href="/admin/orders">مسح</a>
 <a class="btn ghost" href="/admin/orders.csv?{{ qs }}">⬇ CSV</a>
</form>
<div class="tw"><table><thead><tr><th>#</th><th>التاريخ</th><th>الزبون</th><th>المنتج</th><th>الإجمالي</th><th>الحالة</th><th>الدفع</th><th>إجراءات</th></tr></thead><tbody>
{% for o in orders %}<tr>
 <td><b>#{{ o.id }}</b></td><td>{{ o.created_at|gdsdt }}</td>
 <td>{% if o.customer_name %}{{ o.customer_name }}{% elif o.username %}@{{ o.username }}{% else %}{{ o.user_id }}{% endif %}</td>
 <td>{{ o.product }}</td>
 <td>{% if o.total_amount is not none %}{{ o.total_amount|gdsmoney }} {{ o.currency }}{% else %}—{% endif %}</td>
 <td><span class="pill {{ o.status|status_cls }}">{{ o.status }}</span></td>
 <td><span class="pill {{ o.payment_status|pay_cls }}">{{ o.payment_status }}</span></td>
 <td>
  {% for code,label,cls,show in [('proc','قبول','ok', o.status=='جديد'),('done','إكمال','ok', o.status=='قيد المعالجة' and o.payment_status=='مدفوع بالكامل'),('rej','رفض','bad', o.status in ['جديد','قيد المعالجة'])] %}{% if show %}
  <form class="inline" method="post" action="/admin/orders/{{ o.id }}/status">""" + CSRF + """<input type="hidden" name="code" value="{{ code }}"><input type="hidden" name="next" value="{{ here }}"><button class="sm {{ cls }}" type="submit">{{ label }}</button></form>{% endif %}{% endfor %}
  {% if o.payment_method=='GDS Wallet' and o.status!='مرفوض' %}<form class="inline" method="post" action="/admin/orders/{{ o.id }}/refund">""" + CSRF + """<input type="hidden" name="next" value="{{ here }}"><button class="sm bad" type="submit" onclick="return confirm('استرداد المبلغ إلى رصيد الزبون؟')">استرداد</button></form>{% endif %}
  <a class="btn sm ghost" href="/admin/invoices/{{ o.id }}">فاتورة</a>
 </td></tr>{% else %}<tr><td colspan="8" style="text-align:center;color:#7c8798;padding:24px">لا توجد طلبات مطابقة.</td></tr>{% endfor %}
</tbody></table></div>
{% if pages > 1 %}<div class="pg">{% for n in nums %}{% if n==pg %}<span>{{ n }}</span>{% else %}<a href="?{{ qs }}&page={{ n }}">{{ n }}</a>{% endif %}{% endfor %}</div>{% endif %}
<p class="muted">إكمال الطلب يتطلب تأكيد الدفع بالكامل أولاً (من صفحة الزبائن/المالية). تغيير الحالة يرسل إشعاراً تلقائياً للزبون على التلغرام.</p>
</div>"""

    @app.route("/admin/orders")
    @admin_page
    def pro_orders():
        where, params, f = order_filters()
        pg = safe_int(request.args.get("page"))
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("""
                    SELECT COUNT(*) AS total,
                           COUNT(*) FILTER (WHERE status='جديد') AS new,
                           COUNT(*) FILTER (WHERE status='قيد المعالجة') AS proc,
                           COUNT(*) FILTER (WHERE payment_status='غير مدفوع' AND status<>'مرفوض') AS unpaid
                    FROM orders
                """)
                counts = cur.fetchone()
                cur.execute(f"SELECT COUNT(*) AS n FROM orders o WHERE {where}", params)
                total = cur.fetchone()["n"]
                pages = max(1, -(-total // PER_PAGE))
                pg = min(pg, pages)
                cur.execute(f"""
                    SELECT o.id,o.created_at,o.user_id,o.username,o.customer_name,o.product,
                           o.total_amount,o.currency,o.status,o.payment_status,o.payment_method
                    FROM orders o WHERE {where} ORDER BY o.id DESC LIMIT %s OFFSET %s
                """, params + [PER_PAGE, (pg - 1) * PER_PAGE])
                orders = cur.fetchall()
        finally:
            con.close()
        qs = urlencode({k: v for k, v in f.items() if v})
        return page("إدارة الطلبات", "orders", ORDERS_BODY, "بحث وتصفية وتغيير حالة الطلبات في مكان واحد",
                    orders=orders, counts=counts, f=f, statuses=ORDER_STATUSES, qs=qs, pages=pages,
                    pg=pg, nums=pages_list(pg, pages), here=request.full_path.rstrip("?"))

    @app.route("/admin/orders.csv")
    @admin_page
    def pro_orders_csv():
        where, params, _ = order_filters()
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute(f"""
                    SELECT o.id,o.created_at,o.user_id,o.username,o.customer_name,o.customer_contact,o.product,
                           o.total_amount,o.currency,o.status,o.payment_status,o.verified_amount_paid
                    FROM orders o WHERE {where} ORDER BY o.id DESC LIMIT 5000
                """, params)
                rows = cur.fetchall()
        finally:
            con.close()
        return csv_response("orders.csv",
            ["id", "date", "telegram_id", "username", "name", "contact", "product", "total", "currency",
             "status", "payment_status", "verified_paid"],
            [[r["id"], dt(r["created_at"], "%Y-%m-%d %H:%M:%S"), r["user_id"], r["username"], r["customer_name"],
              r["customer_contact"], r["product"], r["total_amount"], r["currency"], r["status"],
              r["payment_status"], r["verified_amount_paid"]] for r in rows])

    @app.route("/admin/orders/<int:order_id>/status", methods=["POST"])
    @admin_page
    def pro_order_status(order_id):
        ok, message = set_order_status(order_id, request.form.get("code", ""))
        flash("ok" if ok else "err", message)
        return redirect(safe_next("/admin/orders"))

    # ------------------------------------------------------------
    # المنتجات
    # ------------------------------------------------------------

    def product_filters():
        q = request.args.get("q", "").strip()[:80]
        category = request.args.get("category", "")
        state = request.args.get("state", "")
        where, params = ["TRUE"], []
        if q:
            pattern = like_pattern(q)
            where.append("(name ILIKE %s OR sku ILIKE %s OR description ILIKE %s)")
            params += [pattern] * 3
        if category:
            where.append("category=%s")
            params.append(category)
        if state == "active":
            where.append("active=TRUE")
        elif state == "draft":
            where.append("active=FALSE")
        return " AND ".join(where), params, {"q": q, "category": category, "state": state}

    PRODUCTS_BODY = """
<div class="stats">
 <div class="stat"><small>كل المنتجات</small><strong>{{ counts.total }}</strong></div>
 <div class="stat"><small>🟢 منشورة</small><strong>{{ counts.active }}</strong></div>
 <div class="stat"><small>⚪ مسودات</small><strong>{{ counts.draft }}</strong></div>
 <div class="stat"><small>جاهزة للنشر</small><strong>{{ counts.ready }}</strong></div>
</div>
<div class="panel">
<form class="filters" method="get">
 <input type="search" name="q" value="{{ f.q }}" placeholder="بحث بالاسم أو SKU أو الوصف">
 <select name="category"><option value="">كل الأقسام</option>{% for c in categories %}<option {{ 'selected' if f.category==c }}>{{ c }}</option>{% endfor %}</select>
 <select name="state"><option value="">كل الحالات</option><option value="active" {{ 'selected' if f.state=='active' }}>منشورة</option><option value="draft" {{ 'selected' if f.state=='draft' }}>مسودات</option></select>
 <button class="gold" type="submit">تصفية</button><a class="btn ghost" href="/admin/products">مسح</a>
 <a class="btn ghost" href="/admin/products.csv?{{ qs }}">⬇ CSV</a><a class="btn gold" href="/admin/products/new">＋ منتج جديد</a>
</form>
<form method="post" action="/admin/products/bulk">""" + CSRF + """<input type="hidden" name="next" value="{{ here }}">
<div class="filters"><button class="ok sm" name="op" value="publish" type="submit">نشر المحدد</button>
<button class="ghost sm" name="op" value="hide" type="submit">إخفاء المحدد</button>
<span class="muted">النشر يتجاوز أي منتج بلا سعر موجب أو بلا رابط مورد.</span></div>
<div class="tw"><table><thead><tr><th><input type="checkbox" onclick="document.querySelectorAll('.pick').forEach(c=>c.checked=this.checked)"></th><th>#</th><th>المنتج</th><th>SKU</th><th>القسم</th><th>السعر</th><th>الحالة</th><th>إجراءات</th></tr></thead><tbody>
{% for p in products %}<tr>
 <td><input class="pick" type="checkbox" name="ids" value="{{ p.id }}"></td><td>{{ p.id }}</td><td><b>{{ p.name }}</b></td>
 <td>{{ p.sku or '—' }}</td><td>{{ p.category }}</td><td>{{ p.price|gdsmoney }} {{ p.currency }}</td>
 <td><span class="pill {{ 'good' if p.active else '' }}">{{ 'منشور' if p.active else 'مسودة' }}</span></td>
 <td><a class="btn sm ghost" href="/admin/products/{{ p.id }}">تعديل</a>
  <button class="sm {{ 'bad' if p.active else 'ok' }}" formaction="/admin/products/{{ p.id }}/toggle" type="submit">{{ 'إخفاء' if p.active else 'نشر' }}</button></td>
</tr>{% else %}<tr><td colspan="8" style="text-align:center;color:#7c8798;padding:24px">لا توجد منتجات مطابقة.</td></tr>{% endfor %}
</tbody></table></div></form>
{% if pages > 1 %}<div class="pg">{% for n in nums %}{% if n==pg %}<span>{{ n }}</span>{% else %}<a href="?{{ qs }}&page={{ n }}">{{ n }}</a>{% endif %}{% endfor %}</div>{% endif %}
</div>"""

    @app.route("/admin/products")
    @admin_page
    def pro_products():
        where, params, f = product_filters()
        pg = safe_int(request.args.get("page"))
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("""
                    SELECT COUNT(*) AS total, COUNT(*) FILTER (WHERE active) AS active,
                           COUNT(*) FILTER (WHERE NOT active) AS draft,
                           COUNT(*) FILTER (WHERE NOT active AND COALESCE(supplier_url,'')<>''
                                            AND price ~ '^[0-9]+([.,][0-9]+)?$' AND price !~ '^0+([.,]0+)?$') AS ready
                    FROM products
                """)
                counts = cur.fetchone()
                cur.execute(f"SELECT COUNT(*) AS n FROM products WHERE {where}", params)
                total = cur.fetchone()["n"]
                pages = max(1, -(-total // PER_PAGE))
                pg = min(pg, pages)
                cur.execute(f"""
                    SELECT id,name,sku,category,price,currency,active FROM products
                    WHERE {where} ORDER BY active DESC, id LIMIT %s OFFSET %s
                """, params + [PER_PAGE, (pg - 1) * PER_PAGE])
                products = cur.fetchall()
        finally:
            con.close()
        qs = urlencode({k: v for k, v in f.items() if v})
        return page("إدارة المنتجات", "products", PRODUCTS_BODY, "أضف وعدّل وانشر منتجات المتجر والبوت معاً",
                    products=products, counts=counts, f=f, categories=categories, qs=qs, pages=pages,
                    pg=pg, nums=pages_list(pg, pages), here=request.full_path.rstrip("?"))

    @app.route("/admin/products.csv")
    @admin_page
    def pro_products_csv():
        where, params, _ = product_filters()
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute(f"""
                    SELECT id,name,sku,category,price,currency,active,supplier_url,purchase_cost_dzd,purchase_cost_usd
                    FROM products WHERE {where} ORDER BY id LIMIT 5000
                """, params)
                rows = cur.fetchall()
        finally:
            con.close()
        return csv_response("products.csv",
            ["id", "name", "sku", "category", "price", "currency", "published", "supplier_url", "cost_dzd", "cost_usd"],
            [[r["id"], r["name"], r["sku"], r["category"], r["price"], r["currency"], r["active"],
              r["supplier_url"], r["purchase_cost_dzd"], r["purchase_cost_usd"]] for r in rows])

    def publishable(price_text, supplier_url):
        try:
            price = money(price_text)
        except ValueError:
            return False
        return price > 0 and bool((supplier_url or "").strip())

    @app.route("/admin/products/<int:pid>/toggle", methods=["POST"])
    @admin_page
    def pro_product_toggle(pid):
        message = bot.admin_toggle_product(pid)
        flash("err" if message else "ok", message or "تم تحديث حالة النشر.")
        return redirect(safe_next("/admin/products"))

    @app.route("/admin/products/bulk", methods=["POST"])
    @admin_page
    def pro_product_bulk():
        op = request.form.get("op")
        ids = [int(i) for i in request.form.getlist("ids") if i.isdigit()][:200]
        if op not in ("publish", "hide") or not ids:
            flash("err", "حدد منتجاً واحداً على الأقل واختر إجراءً.")
            return redirect(safe_next("/admin/products"))
        changed = skipped = 0
        con = db()
        try:
            with con.cursor() as cur:
                for pid in ids:
                    cur.execute("SELECT price, supplier_url FROM products WHERE id=%s FOR UPDATE", (pid,))
                    row = cur.fetchone()
                    if not row:
                        continue
                    if op == "publish" and not publishable(row["price"], row["supplier_url"]):
                        skipped += 1
                        continue
                    new_active = op == "publish"
                    cur.execute("""UPDATE products SET active=%s, listing_status=%s, availability_status=%s
                                   WHERE id=%s""",
                                (new_active, "منشور" if new_active else "مسودة - غير منشور",
                                 "متاح" if new_active else "قيد التحقق", pid))
                    changed += 1
            con.commit()
        except Exception:
            con.rollback()
            app.logger.exception("bulk product update failed")
            flash("err", "تعذّر تنفيذ العملية.")
            return redirect(safe_next("/admin/products"))
        finally:
            con.close()
        flash("ok", f"تم تحديث {changed} منتج" + (f" · تم تجاوز {skipped} (سعر/مورد ناقص)" if skipped else ""))
        return redirect(safe_next("/admin/products"))

    FORM_BODY = """
{% if error %}<div class="flash err">{{ error }}</div>{% endif %}
<div class="panel"><form method="post" action="/admin/products/save">""" + CSRF + """
<input type="hidden" name="id" value="{{ p.id or '' }}">
<div class="fgrid">
 <label>اسم المنتج *<input name="name" value="{{ p.name }}" maxlength="160" required></label>
 <label>القسم *<select name="category" required>{% for c in categories %}<option {{ 'selected' if p.category==c }}>{{ c }}</option>{% endfor %}</select></label>
 <label>سعر البيع *<input name="price" value="{{ p.price }}" inputmode="decimal" required></label>
 <label>العملة<select name="currency"><option {{ 'selected' if p.currency=='DZD' }}>DZD</option><option {{ 'selected' if p.currency=='USD' }}>USD</option></select></label>
 <label>SKU<input name="sku" value="{{ p.sku or '' }}" maxlength="80"></label>
 <label>رابط الصورة (https)<input name="image_url" value="{{ p.image_url or '' }}" maxlength="1000"></label>
 <label>رابط المورد (https) — مطلوب للنشر<input name="supplier_url" value="{{ p.supplier_url or '' }}" maxlength="1000"></label>
 <label>التكلفة بالدينار<input name="purchase_cost_dzd" value="{{ p.purchase_cost_dzd or '' }}"></label>
 <label>التكلفة بالدولار<input name="purchase_cost_usd" value="{{ p.purchase_cost_usd or '' }}"></label>
 <label style="display:flex;align-items:end;gap:8px"><input type="checkbox" name="active" value="1" style="width:auto" {{ 'checked' if p.active }}> منشور للزبائن</label>
 <label class="full">الوصف (يظهر في البوت والموقع)<textarea name="description" maxlength="1500">{{ p.description or '' }}</textarea></label>
</div>
<p><button class="gold" type="submit">💾 حفظ</button> <a class="btn ghost" href="/admin/products">رجوع</a></p>
</form></div>"""

    def blank_product():
        return {"id": None, "name": "", "category": categories[0], "price": "", "currency": "DZD", "sku": "",
                "image_url": "", "supplier_url": "", "purchase_cost_dzd": "", "purchase_cost_usd": "",
                "description": "", "active": False}

    def product_form(p, title, error=None, status=200):
        return page(title, "products", FORM_BODY, "", status, p=p, categories=categories, error=error)

    @app.route("/admin/products/new")
    @admin_page
    def pro_product_new():
        return product_form(blank_product(), "منتج جديد")

    @app.route("/admin/products/<int:pid>")
    @admin_page
    def pro_product_edit(pid):
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("SELECT * FROM products WHERE id=%s", (pid,))
                p = cur.fetchone()
        finally:
            con.close()
        if not p:
            flash("err", "المنتج غير موجود.")
            return redirect("/admin/products")
        return product_form(p, f"تعديل: {p['name']}")

    @app.route("/admin/products/save", methods=["POST"])
    @admin_page
    def pro_product_save():
        form = request.form
        pid = int(form["id"]) if form.get("id", "").isdigit() else None
        p = {
            "id": pid, "name": form.get("name", "").strip()[:160], "category": form.get("category", ""),
            "price": form.get("price", "").strip(), "currency": form.get("currency", "DZD").strip().upper(),
            "sku": form.get("sku", "").strip()[:80], "image_url": form.get("image_url", "").strip()[:1000],
            "supplier_url": form.get("supplier_url", "").strip()[:1000],
            "purchase_cost_dzd": form.get("purchase_cost_dzd", "").strip()[:40],
            "purchase_cost_usd": form.get("purchase_cost_usd", "").strip()[:40],
            "description": form.get("description", "").strip()[:1500], "active": form.get("active") == "1",
        }
        title = "تعديل منتج" if pid else "منتج جديد"
        try:
            price = money(p["price"])
        except ValueError:
            return product_form(p, title, "السعر غير صحيح.", 400)
        if not p["name"] or p["category"] not in categories or p["currency"] not in ("DZD", "USD"):
            return product_form(p, title, "تحقق من الاسم والقسم والعملة.", 400)
        for field, label in (("image_url", "الصورة"), ("supplier_url", "المورد")):
            if p[field] and not p[field].startswith("https://"):
                return product_form(p, title, f"رابط {label} يجب أن يبدأ بـ https://", 400)
        if p["active"] and (price <= 0 or not p["supplier_url"]):
            return product_form(p, title, "لا يمكن النشر قبل تحديد سعر موجب ورابط مورد.", 400)

        values = (p["name"], p["category"], str(price), p["currency"], p["description"],
                  p["image_url"] or None, p["active"], p["sku"] or None, p["supplier_url"] or None,
                  p["purchase_cost_dzd"] or None, p["purchase_cost_usd"] or None,
                  "منشور" if p["active"] else "مسودة - غير منشور", "متاح" if p["active"] else "قيد التحقق")
        con = db()
        try:
            with con.cursor() as cur:
                if pid:
                    cur.execute("""UPDATE products SET name=%s,category=%s,price=%s,currency=%s,description=%s,
                                   image_url=%s,active=%s,sku=%s,supplier_url=%s,purchase_cost_dzd=%s,
                                   purchase_cost_usd=%s,listing_status=%s,availability_status=%s
                                   WHERE id=%s""", values + (pid,))
                else:
                    cur.execute("""INSERT INTO products(name,category,price,currency,description,image_url,active,
                                   sku,supplier_url,purchase_cost_dzd,purchase_cost_usd,listing_status,
                                   availability_status) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", values)
            con.commit()
        except Exception as exc:
            con.rollback()
            if getattr(exc, "pgcode", None) == "23505":
                return product_form(p, title, "هذا الـ SKU مستخدم لمنتج آخر.", 400)
            app.logger.exception("product save failed")
            return product_form(p, title, "تعذّر حفظ المنتج.", 500)
        finally:
            con.close()
        flash("ok", "تم حفظ المنتج.")
        return redirect("/admin/products")

    # ------------------------------------------------------------
    # التحليلات
    # ------------------------------------------------------------

    ANALYTICS_BODY = """
<div class="stats">
 <div class="stat"><small>طلبات آخر 30 يوماً</small><strong>{{ k.orders30 }}</strong></div>
 <div class="stat"><small>إيراد مؤكد (30 يوماً) DZD</small><strong>{{ k.rev_dzd|gdsmoney }}</strong></div>
 <div class="stat"><small>إيراد مؤكد (30 يوماً) USD</small><strong>{{ k.rev_usd|gdsmoney }}</strong></div>
 <div class="stat"><small>زبائن البوت</small><strong>{{ k.users }}</strong></div>
 <div class="stat"><small>نسبة من اشترى</small><strong>{{ k.conv }}%</strong></div>
</div>
<div class="grid2">
<div class="panel"><h3>الطلبات يومياً (آخر 30 يوماً)</h3>
 <div class="bars">{% for d in daily %}<div title="{{ d.label }}: {{ d.n }}" style="height:{{ d.h }}%"></div>{% endfor %}</div>
 <p class="muted">كل عمود = يوم. مرّر المؤشر لرؤية العدد.</p></div>
<div class="panel"><h3>انضمام زبائن جدد للبوت (آخر 14 يوماً)</h3>
 <div class="bars">{% for d in joins %}<div title="{{ d.label }}: {{ d.n }}" style="height:{{ d.h }}%"></div>{% endfor %}</div></div>
</div>
<div class="grid2">
<div class="panel"><h3>الأكثر طلباً</h3>
 {% for t in top %}<div class="hbar"><span class="n">{{ t.product }}</span><span class="b"><i style="width:{{ t.w }}%"></i></span><b>{{ t.n }}</b></div>
 {% else %}<p class="muted">لا بيانات بعد.</p>{% endfor %}</div>
<div class="panel"><h3>توزيع حالات الطلبات</h3>
 {% for s in statuses %}<div class="hbar"><span class="n"><span class="pill {{ s.status|status_cls }}">{{ s.status }}</span></span><span class="b"><i style="width:{{ s.w }}%"></i></span><b>{{ s.n }}</b></div>
 {% else %}<p class="muted">لا بيانات بعد.</p>{% endfor %}</div>
</div>"""

    def scale(rows, key, out="h", floor=3):
        peak = max([float(r[key] or 0) for r in rows] or [0])
        for r in rows:
            r[out] = max(floor, int(float(r[key] or 0) / peak * 100)) if peak > 0 else floor
        return rows

    @app.route("/admin/analytics")
    @admin_page
    def pro_analytics():
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("""
                    SELECT to_char(d,'MM-DD') AS label, COUNT(o.id) AS n
                    FROM generate_series((CURRENT_DATE-INTERVAL '29 days')::timestamp, CURRENT_DATE::timestamp, INTERVAL '1 day') d
                    LEFT JOIN orders o ON o.created_at::date = d::date GROUP BY d ORDER BY d
                """)
                daily = scale(cur.fetchall(), "n")
                cur.execute("""
                    SELECT to_char(d,'MM-DD') AS label, COUNT(u.chat_id) AS n
                    FROM generate_series((CURRENT_DATE-INTERVAL '13 days')::timestamp, CURRENT_DATE::timestamp, INTERVAL '1 day') d
                    LEFT JOIN bot_users u ON u.joined_at::date = d::date GROUP BY d ORDER BY d
                """)
                joins = scale(cur.fetchall(), "n")
                cur.execute("""
                    SELECT product, COUNT(*) AS n FROM orders WHERE status<>'مرفوض'
                    GROUP BY product ORDER BY n DESC LIMIT 8
                """)
                top = scale(cur.fetchall(), "n", "w", 4)
                cur.execute("SELECT status, COUNT(*) AS n FROM orders GROUP BY status ORDER BY n DESC")
                statuses = scale(cur.fetchall(), "n", "w", 4)
                cur.execute("""
                    SELECT COUNT(*) AS orders30 FROM orders WHERE created_at >= CURRENT_DATE-INTERVAL '29 days'
                """)
                orders30 = cur.fetchone()["orders30"]
                cur.execute("""
                    SELECT currency, COALESCE(SUM(amount),0) AS s FROM payment_transactions
                    WHERE verified=TRUE AND amount>0 AND created_at >= CURRENT_DATE-INTERVAL '29 days'
                    GROUP BY currency
                """)
                rev = {r["currency"]: r["s"] for r in cur.fetchall()}
                cur.execute("SELECT COUNT(*) AS n FROM bot_users")
                users = cur.fetchone()["n"]
                cur.execute("""SELECT COUNT(DISTINCT user_id) AS n FROM orders
                               WHERE user_id IN (SELECT chat_id FROM bot_users)""")
                buyers = cur.fetchone()["n"]
        finally:
            con.close()
        k = {"orders30": orders30, "rev_dzd": rev.get("DZD", 0), "rev_usd": rev.get("USD", 0),
             "users": users, "conv": round(buyers * 100 / users, 1) if users else 0}
        return page("التحليلات", "analytics", ANALYTICS_BODY, "أداء المبيعات ونمو البوت",
                    k=k, daily=daily, joins=joins, top=top, statuses=statuses)

    # ------------------------------------------------------------
    # البوت والزبائن
    # ------------------------------------------------------------

    BOT_BODY = """
<div class="stats">
 <div class="stat"><small>زبائن البوت</small><strong>{{ c.total }}</strong></div>
 <div class="stat"><small>جدد اليوم</small><strong>{{ c.today }}</strong></div>
 <div class="stat"><small>حظروا البوت</small><strong>{{ c.blocked }}</strong></div>
 <div class="stat"><small>دعم غير معالج</small><strong>{{ inbox|length }}</strong></div>
</div>
<div class="grid2">
<div class="panel"><h3>💬 صندوق الدعم</h3>
 {% for m in inbox %}<div style="padding:10px 0;border-bottom:1px solid #e8edf4">
  <b>{% if m.username %}@{{ m.username }}{% else %}{{ m.chat_id }}{% endif %}</b> <span class="muted">{{ m.created_at|gdsdt }}</span>
  <div style="margin:6px 0;white-space:pre-wrap">{{ m.message }}</div>
  <form method="post" action="/admin/bot/reply">""" + CSRF + """<input type="hidden" name="chat_id" value="{{ m.chat_id }}">
   <div class="filters"><input type="text" name="text" placeholder="اكتب الرد..." maxlength="3000" required><button class="gold sm" type="submit">إرسال</button></div></form></div>
 {% else %}<p class="muted">لا توجد رسائل غير معالجة ✅</p>{% endfor %}</div>
<div class="panel"><h3>📣 إذاعة لكل الزبائن</h3>
 <form method="post" action="/admin/bot/broadcast">""" + CSRF + """
  <textarea name="text" maxlength="3500" placeholder="نص الإعلان (عرض، منتج جديد، تنبيه...)" required></textarea>
  <p><label><input type="checkbox" name="confirm" value="1" required> أؤكد الإرسال إلى {{ c.total - c.blocked }} زبون</label></p>
  <button class="gold" type="submit">🚀 إرسال الإذاعة</button></form>
 <h3 style="margin-top:18px">آخر الإذاعات</h3>
 {% for b in broadcasts %}<div class="muted">#{{ b.id }} · {{ b.created_at|gdsdt }} · {{ b.status }} · وصلت {{ b.sent }}/{{ b.total }}</div>{% else %}<p class="muted">لا توجد إذاعات سابقة.</p>{% endfor %}</div>
</div>
<div class="panel"><h3>👥 آخر الزبائن</h3><div class="tw"><table><thead><tr><th>الاسم</th><th>المستخدم</th><th>Telegram ID</th><th>انضم</th><th>آخر نشاط</th><th>الحالة</th></tr></thead><tbody>
{% for u in users %}<tr><td>{{ u.first_name or '—' }}</td><td>{% if u.username %}@{{ u.username }}{% else %}—{% endif %}</td><td>{{ u.chat_id }}</td><td>{{ u.joined_at|gdsdt }}</td><td>{{ u.last_seen|gdsdt }}</td><td><span class="pill {{ 'bad' if u.blocked else 'good' }}">{{ 'حظر البوت' if u.blocked else 'نشط' }}</span></td></tr>{% endfor %}
</tbody></table></div></div>"""

    @app.route("/admin/bot")
    @admin_page
    def pro_bot():
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("""SELECT COUNT(*) AS total, COUNT(*) FILTER (WHERE joined_at::date=CURRENT_DATE) AS today,
                               COUNT(*) FILTER (WHERE blocked) AS blocked FROM bot_users""")
                c = cur.fetchone()
                cur.execute("""SELECT id,chat_id,username,message,created_at FROM support_messages
                               WHERE direction='in' AND NOT handled ORDER BY id DESC LIMIT 20""")
                inbox = cur.fetchall()
                cur.execute("""SELECT chat_id,username,first_name,joined_at,last_seen,blocked FROM bot_users
                               ORDER BY last_seen DESC LIMIT 30""")
                users = cur.fetchall()
                cur.execute("SELECT id,status,sent,total,created_at FROM broadcasts ORDER BY id DESC LIMIT 8")
                broadcasts = cur.fetchall()
        finally:
            con.close()
        return page("البوت والزبائن", "bot", BOT_BODY, "زبائن التلغرام والدعم والإذاعة",
                    c=c, inbox=inbox, users=users, broadcasts=broadcasts)

    @app.route("/admin/bot/reply", methods=["POST"])
    @admin_page
    def pro_bot_reply():
        chat_id = request.form.get("chat_id", "")
        text = request.form.get("text", "").strip()[:3000]
        if not chat_id.isdigit() or not text:
            flash("err", "بيانات الرد غير صحيحة.")
            return redirect("/admin/bot")
        from gds_bot import esc, ik, btn
        data = send_text(chat_id, f"💬 <b>رد من فريق المتجر</b>\n\n{esc(text)}",
                         ik([[btn("💬 متابعة المحادثة", "m:support")]]))
        if not data.get("ok"):
            flash("err", "تعذّر الإرسال (ربما حظر الزبون البوت).")
            return redirect("/admin/bot")
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("INSERT INTO support_messages(chat_id,direction,message,handled) VALUES(%s,'out',%s,TRUE)",
                            (chat_id, text))
                cur.execute("UPDATE support_messages SET handled=TRUE WHERE chat_id=%s AND direction='in'", (chat_id,))
            con.commit()
        finally:
            con.close()
        flash("ok", "تم إرسال الرد للزبون.")
        return redirect("/admin/bot")

    @app.route("/admin/bot/broadcast", methods=["POST"])
    @admin_page
    def pro_bot_broadcast():
        text = request.form.get("text", "").strip()[:3500]
        if not text or request.form.get("confirm") != "1":
            flash("err", "اكتب النص وأكّد الإرسال.")
            return redirect("/admin/bot")
        bid, total = start_broadcast(text, "web-admin")
        flash("ok", f"بدأت الإذاعة #{bid} إلى {total} زبون. سيصلك إشعار على التلغرام عند الانتهاء.")
        return redirect("/admin/bot")

    # ------------------------------------------------------------
    # الإعدادات
    # ------------------------------------------------------------

    SETTINGS_BODY = """
<div class="grid2">
<div class="panel"><h3>⚙️ إعدادات المتجر والبوت</h3>
<form method="post" action="/admin/settings">""" + CSRF + """
 <p><label>حالة المتجر<br><select name="store_open"><option value="1" {{ 'selected' if s.store_open=='1' }}>🟢 مفتوح — يستقبل الطلبات</option><option value="0" {{ 'selected' if s.store_open!='1' }}>🔴 مغلق مؤقتاً</option></select></label></p>
 {% for key,label,kind in fields %}<p><label>{{ label }}<br>
 {% if kind=='area' %}<textarea name="{{ key }}" maxlength="1500">{{ s[key] }}</textarea>{% else %}<input name="{{ key }}" value="{{ s[key] }}" maxlength="200" style="width:100%">{% endif %}</label></p>{% endfor %}
 <button class="gold" type="submit">💾 حفظ الإعدادات</button></form></div>
<div class="panel"><h3>🤖 حالة البوت</h3>
 <table style="min-width:0"><tbody>
 <tr><td>BOT_TOKEN</td><td>{{ '✅ مضبوط' if env.token else '❌ ناقص' }}</td></tr>
 <tr><td>WEBHOOK_SECRET</td><td>{{ '✅ مضبوط' if env.secret else '❌ ناقص' }}</td></tr>
 <tr><td>ADMIN_CHAT_ID</td><td>{{ '✅ مضبوط' if env.admin else '❌ ناقص' }}</td></tr>
 <tr><td>اسم البوت</td><td>{% if me %}@{{ me.username }}{% else %}— تعذّر الجلب{% endif %}</td></tr>
 <tr><td>Webhook</td><td>{% if hook and hook.url %}✅ {{ hook.url }}{% else %}❌ غير مضبوط{% endif %}</td></tr>
 <tr><td>تحديثات معلّقة</td><td>{{ hook.pending_update_count if hook else '—' }}</td></tr>
 <tr><td>آخر خطأ تسليم</td><td>{{ (hook.last_error_message if hook and hook.last_error_message else 'لا يوجد') }}</td></tr>
 </tbody></table>
 <form method="post" action="/admin/settings/commands" style="margin-top:12px">""" + CSRF + """<button class="ghost" type="submit">🔄 تحديث قائمة أوامر البوت</button></form>
 <p class="muted">الإعدادات تُطبَّق فوراً على رسائل البوت. حدّد في «تعليمات الدفع» بيانات حسابك الحقيقية (PayPal / BaridiMob) كما تريد أن يراها الزبون.</p></div>
</div>"""

    def telegram_info():
        if not bot_token:
            return None, None
        info = []
        for method in ("getMe", "getWebhookInfo"):
            try:
                r = requests.post(f"https://api.telegram.org/bot{bot_token}/{method}", timeout=6).json()
                info.append(r.get("result") if r.get("ok") else None)
            except (requests.RequestException, ValueError):
                info.append(None)
        return info[0], info[1]

    @app.route("/admin/settings", methods=["GET", "POST"])
    @admin_page
    def pro_settings():
        if request.method == "POST":
            set_setting("store_open", "1" if request.form.get("store_open") == "1" else "0")
            for key, _label, _kind in SETTING_FIELDS:
                value = request.form.get(key, "").strip()[:1500]
                if value:
                    set_setting(key, value)
            flash("ok", "تم حفظ الإعدادات.")
            return redirect("/admin/settings")
        me, hook = telegram_info()
        env = {"token": bool(bot_token), "secret": bool(webhook_secret), "admin": bool(admin_chat_id)}
        return page("الإعدادات", "settings", SETTINGS_BODY, "تحكم بالمتجر والبوت دون تعديل الكود",
                    s=get_settings(), fields=SETTING_FIELDS, env=env, me=me, hook=hook)

    @app.route("/admin/settings/commands", methods=["POST"])
    @admin_page
    def pro_settings_commands():
        data = tg("setMyCommands", {"commands": bot_commands()})
        flash("ok" if data.get("ok") else "err",
              "تم تحديث أوامر البوت." if data.get("ok") else "تعذّر تحديث الأوامر.")
        return redirect("/admin/settings")
