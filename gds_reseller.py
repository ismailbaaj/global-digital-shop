"""
gds_reseller.py — منصة الموزّعين لـ Global Digital Shop (على نمط لوحات الريسيلر الاحترافية)

يضيف:
  1) الشراء من الرصيد مع دفتر حركات (خصم ذرّي داخل معاملة واحدة + استرداد من الإدارة)
  2) المخزون (أكواد) والتسليم التلقائي الفوري + تنبيه المخزون المنخفض
  3) مجموعات الأسعار (نسبة خصم + سعر خاص لكل منتج)
  4) بوابة الزبون الداكنة: /client (لوحة، خدمات، طلباتي، المحفظة، متجر التطبيقات، الأمان)
  5) صفحات الإدارة: /admin/clients  /admin/inventory  /admin/price-groups  /admin/apps
  6) مفاتيح API للموزّعين (/api/v1/...) — تُخزَّن مشفّرة (SHA-256) ولا تُعرض إلا مرة واحدة
  7) المصادقة الثنائية TOTP (متوافقة مع Google Authenticator) + سجل أمني
"""

import base64
import hashlib
import hmac
import logging
import secrets
import struct
import time
import uuid
from decimal import Decimal, ROUND_HALF_UP
from urllib.parse import quote, urlencode

from flask import jsonify, redirect, render_template_string, request, session

import gds_bot
from gds_panel import BASE as ADMIN_BASE, CSRF, pages_list, safe_int

log = logging.getLogger("gds.reseller")

CTX = {}
CENT = Decimal("0.01")
MAX_QTY = 20
PER_PAGE = 20
CURRENCIES = ("DZD", "USD")


class PurchaseError(Exception):
    def __init__(self, message, kind="invalid"):
        super().__init__(message)
        self.message = message
        self.kind = kind  # invalid | balance | stock | auth


# =====================================================
# قاعدة البيانات
# =====================================================

def init_tables():
    con = CTX["db"]()
    try:
        with con.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(727276)")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS price_groups (
                    id SERIAL PRIMARY KEY,
                    name TEXT NOT NULL UNIQUE,
                    discount_percent NUMERIC(5,2) NOT NULL DEFAULT 0
                        CHECK (discount_percent >= 0 AND discount_percent <= 100),
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            cur.execute("""INSERT INTO price_groups(name, discount_percent) VALUES ('عادي', 0)
                           ON CONFLICT (name) DO NOTHING""")
            cur.execute("""ALTER TABLE customer_accounts
                           ADD COLUMN IF NOT EXISTS price_group_id INTEGER REFERENCES price_groups(id) ON DELETE SET NULL""")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS group_product_prices (
                    group_id INTEGER NOT NULL REFERENCES price_groups(id) ON DELETE CASCADE,
                    product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
                    price NUMERIC(12,2) NOT NULL CHECK (price > 0),
                    PRIMARY KEY (group_id, product_id)
                )
            """)
            cur.execute("ALTER TABLE products ADD COLUMN IF NOT EXISTS fulfillment TEXT NOT NULL DEFAULT 'manual'")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS stock_items (
                    id BIGSERIAL PRIMARY KEY,
                    product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
                    code TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'available' CHECK (status IN ('available','sold','void')),
                    order_id INTEGER REFERENCES orders(id) ON DELETE SET NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    sold_at TIMESTAMP,
                    UNIQUE (product_id, code)
                )
            """)
            cur.execute("""CREATE INDEX IF NOT EXISTS idx_stock_available
                           ON stock_items(product_id) WHERE status='available'""")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS app_catalog (
                    id SERIAL PRIMARY KEY,
                    name TEXT NOT NULL,
                    platform TEXT NOT NULL DEFAULT 'Android',
                    code TEXT,
                    download_url TEXT NOT NULL,
                    logo_url TEXT,
                    active BOOLEAN NOT NULL DEFAULT TRUE,
                    downloads INTEGER NOT NULL DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS api_keys (
                    id BIGSERIAL PRIMARY KEY,
                    customer_account_id BIGINT NOT NULL REFERENCES customer_accounts(id) ON DELETE CASCADE,
                    label TEXT,
                    key_prefix TEXT NOT NULL,
                    key_hash TEXT NOT NULL UNIQUE,
                    revoked BOOLEAN NOT NULL DEFAULT FALSE,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    last_used_at TIMESTAMP
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS customer_security (
                    customer_account_id BIGINT PRIMARY KEY REFERENCES customer_accounts(id) ON DELETE CASCADE,
                    totp_secret TEXT,
                    totp_enabled BOOLEAN NOT NULL DEFAULT FALSE,
                    last_step BIGINT NOT NULL DEFAULT 0
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS security_log (
                    id BIGSERIAL PRIMARY KEY,
                    customer_account_id BIGINT REFERENCES customer_accounts(id) ON DELETE CASCADE,
                    event TEXT NOT NULL,
                    ip TEXT,
                    user_agent TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            cur.execute("""CREATE INDEX IF NOT EXISTS idx_security_log_account
                           ON security_log(customer_account_id, created_at DESC)""")
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def log_event(cur, account_id, event):
    cur.execute("""INSERT INTO security_log(customer_account_id, event, ip, user_agent)
                   VALUES (%s, %s, %s, %s)""",
                (account_id, event, CTX["client_ip"](), (request.headers.get("User-Agent", "") or "")[:200]))


# =====================================================
# الأسعار (مجموعات الأسعار)
# =====================================================

def make_price_resolver(cur, group_id):
    """يرجع دالة (product_id, base_price) -> سعر الزبون. تحمّل بيانات المجموعة مرة واحدة."""
    money = CTX["money"]
    discount = Decimal("0")
    overrides = {}
    if group_id:
        cur.execute("SELECT discount_percent FROM price_groups WHERE id=%s", (group_id,))
        row = cur.fetchone()
        if row:
            discount = Decimal(str(row["discount_percent"]))
        cur.execute("SELECT product_id, price FROM group_product_prices WHERE group_id=%s", (group_id,))
        overrides = {r["product_id"]: Decimal(str(r["price"])) for r in cur.fetchall()}

    def resolve(product_id, base_price):
        if product_id in overrides:
            return overrides[product_id]
        base = money(base_price)
        if discount <= 0:
            return base
        price = (base * (Decimal("100") - discount) / Decimal("100")).quantize(CENT, rounding=ROUND_HALF_UP)
        return max(price, CENT) if base > 0 else base

    return resolve


# =====================================================
# الشراء من الرصيد (ذرّي) + التسليم التلقائي
# =====================================================

def purchase(account_id, product_id, qty):
    try:
        qty = int(qty)
    except (TypeError, ValueError):
        raise PurchaseError("الكمية غير صحيحة.")
    if not 1 <= qty <= MAX_QTY:
        raise PurchaseError(f"الكمية يجب أن تكون بين 1 و{MAX_QTY}.")

    con = CTX["db"]()
    result = None
    try:
        with con.cursor() as cur:
            cur.execute("""SELECT id, full_name, email, is_active, price_group_id
                           FROM customer_accounts WHERE id=%s""", (account_id,))
            account = cur.fetchone()
            if not account or not account["is_active"]:
                raise PurchaseError("الحساب غير مفعّل.", "auth")

            cur.execute("""SELECT id, name, price, currency, active, fulfillment
                           FROM products WHERE id=%s""", (product_id,))
            product = cur.fetchone()
            if not product or not product["active"]:
                raise PurchaseError("هذه الخدمة غير متاحة.")
            currency = product["currency"] or "DZD"
            resolve = make_price_resolver(cur, account["price_group_id"])
            unit = resolve(product["id"], product["price"])
            if unit <= 0:
                raise PurchaseError("هذه الخدمة غير متاحة للطلب حالياً.")
            total = (unit * qty).quantize(CENT, rounding=ROUND_HALF_UP)

            # قفل المحفظة: يمنع الخصم المزدوج عند الضغط المتزامن.
            cur.execute("""INSERT INTO customer_wallet_accounts(customer_account_id, currency, balance)
                           VALUES (%s, %s, 0) ON CONFLICT (customer_account_id, currency) DO NOTHING""",
                        (account_id, currency))
            cur.execute("""SELECT id, balance FROM customer_wallet_accounts
                           WHERE customer_account_id=%s AND currency=%s FOR UPDATE""", (account_id, currency))
            wallet = cur.fetchone()
            if wallet["balance"] < total:
                raise PurchaseError(
                    f"رصيدك غير كافٍ. المتاح {gds_bot.fmt_amount(wallet['balance'])} {currency} "
                    f"والمطلوب {gds_bot.fmt_amount(total)} {currency}.", "balance")

            items = []
            if product["fulfillment"] == "stock":
                cur.execute("""SELECT id, code FROM stock_items
                               WHERE product_id=%s AND status='available'
                               ORDER BY id LIMIT %s FOR UPDATE SKIP LOCKED""", (product_id, qty))
                items = cur.fetchall()
                if len(items) < qty:
                    raise PurchaseError("نفد المخزون أو لا يكفي للكمية المطلوبة.", "stock")

            label = product["name"] if qty == 1 else f"{product['name']} × {qty}"
            token = secrets.token_urlsafe(32)
            status = "مكتمل" if items else "جديد"
            cur.execute("""
                INSERT INTO orders(user_id, product, status, total_amount, amount_paid, payment_status, currency,
                                   customer_name, customer_contact, customer_token, customer_payment_method,
                                   customer_account_id)
                VALUES (%s, %s, %s, %s, 0, 'غير مدفوع', %s, %s, %s, %s, 'GDS Wallet', %s)
                RETURNING id
            """, ("webaccount:" + str(account_id), label, status, total, currency,
                  account["full_name"], account["email"], token, account_id))
            order_id = cur.fetchone()["id"]
            ref = f"wallet-order:{order_id}"

            cur.execute("""UPDATE customer_wallet_accounts SET balance=balance-%s, updated_at=CURRENT_TIMESTAMP
                           WHERE id=%s""", (total, wallet["id"]))
            cur.execute("""INSERT INTO customer_wallet_transactions(wallet_account_id, transaction_type, amount,
                                                                    reference, description)
                           VALUES (%s, 'شراء', %s, %s, %s)""",
                        (wallet["id"], total, ref, f"دفع الطلب #{order_id} — {label}"))
            cur.execute("""UPDATE orders SET amount_paid=%s, verified_amount_paid=%s, payment_status='مدفوع بالكامل',
                           payment_method='GDS Wallet', payment_reference=%s, payment_updated_at=CURRENT_TIMESTAMP
                           WHERE id=%s""", (total, total, ref, order_id))
            cur.execute("""INSERT INTO payment_transactions(order_id, amount, payment_method, payment_reference,
                                                            currency, verified, verified_at, verified_by)
                           VALUES (%s, %s, 'GDS Wallet', %s, %s, TRUE, CURRENT_TIMESTAMP, 'wallet-system')""",
                        (order_id, total, ref, currency))

            codes = None
            if items:
                codes = [i["code"] for i in items]
                cur.execute("""UPDATE stock_items SET status='sold', order_id=%s, sold_at=CURRENT_TIMESTAMP
                               WHERE id = ANY(%s)""", (order_id, [i["id"] for i in items]))
                cur.execute("""INSERT INTO deliveries(order_id, user_id, delivery_content, status, sent_at)
                               VALUES (%s, %s, %s, 'تم الإرسال', CURRENT_TIMESTAMP)""",
                            (order_id, "webaccount:" + str(account_id), "\n".join(codes)))
            remaining = None
            if product["fulfillment"] == "stock":
                cur.execute("SELECT COUNT(*) AS n FROM stock_items WHERE product_id=%s AND status='available'",
                            (product_id,))
                remaining = cur.fetchone()["n"]
            try:
                log_event(cur, account_id, f"شراء الطلب #{order_id} ({total} {currency})")
            except RuntimeError:
                pass  # خارج سياق طلب HTTP
        con.commit()
        result = dict(order_id=order_id, total=total, currency=currency, product=product["name"],
                      status=status, codes=codes, token=token, remaining=remaining,
                      client=account["full_name"])
    except PurchaseError:
        con.rollback()
        raise
    except Exception:
        con.rollback()
        log.exception("purchase failed")
        raise PurchaseError("تعذّر إتمام الشراء. لم يُخصم أي مبلغ.", "invalid")
    finally:
        con.close()

    notify_after_purchase(result, product_id)
    return result


def notify_after_purchase(r, product_id):
    try:
        s = gds_bot.get_settings()
        admin = gds_bot.CTX.get("admin")
        if not admin:
            return
        if s.get("alert_purchase", "1") == "1":
            gds_bot.send_text(admin, (
                f"🛒 <b>شراء من الرصيد #{r['order_id']}</b>\n{gds_bot.esc(r['client'])}\n"
                f"{gds_bot.esc(r['product'])} — {gds_bot.fmt_amount(r['total'])} {r['currency']}\n"
                f"{'✅ سُلّم تلقائياً' if r['codes'] else '⏳ يحتاج تسليماً يدوياً'}"))
        threshold = gds_bot.to_int(s.get("low_stock_threshold", "3"), 3)
        if r["remaining"] is not None and r["remaining"] <= threshold and s.get("alert_low_stock", "1") == "1":
            gds_bot.send_text(admin, f"⚠️ <b>مخزون منخفض</b>\n{gds_bot.esc(r['product'])}: المتبقي {r['remaining']}")
    except Exception:
        log.exception("purchase notification failed")


def refund_order(order_id):
    """استرداد طلب مدفوع من الرصيد ولم يُسلَّم بعد. يرجع (نجح؟، رسالة)."""
    con = CTX["db"]()
    try:
        with con.cursor() as cur:
            cur.execute("SELECT * FROM orders WHERE id=%s FOR UPDATE", (order_id,))
            o = cur.fetchone()
            if not o:
                return False, "الطلب غير موجود."
            if o["payment_method"] != "GDS Wallet" or not o["customer_account_id"]:
                return False, "الاسترداد التلقائي للطلبات المدفوعة من رصيد الزبون فقط."
            if o["status"] == "مرفوض":
                return False, "الطلب مرفوض/مسترد مسبقاً."
            cur.execute("SELECT 1 FROM deliveries WHERE order_id=%s AND status='تم الإرسال'", (order_id,))
            if cur.fetchone():
                return False, "تم تسليم هذا الطلب؛ لا يمكن استرداده تلقائياً."
            ref = f"wallet-refund:{order_id}"
            cur.execute("SELECT 1 FROM customer_wallet_transactions WHERE reference=%s", (ref,))
            if cur.fetchone():
                return False, "تم استرداد هذا الطلب سابقاً."
            amount = o["verified_amount_paid"] or Decimal("0")
            if amount <= 0:
                return False, "لا مبلغ مؤكد لاسترداده."
            cur.execute("""SELECT id FROM customer_wallet_accounts
                           WHERE customer_account_id=%s AND currency=%s FOR UPDATE""",
                        (o["customer_account_id"], o["currency"]))
            wallet = cur.fetchone()
            if not wallet:
                return False, "محفظة الزبون غير موجودة."
            cur.execute("UPDATE customer_wallet_accounts SET balance=balance+%s, updated_at=CURRENT_TIMESTAMP WHERE id=%s",
                        (amount, wallet["id"]))
            cur.execute("""INSERT INTO customer_wallet_transactions(wallet_account_id, transaction_type, amount,
                                                                    reference, description)
                           VALUES (%s, 'استرداد', %s, %s, %s)""",
                        (wallet["id"], amount, ref, f"استرداد الطلب #{order_id}"))
            cur.execute("UPDATE orders SET status='مرفوض' WHERE id=%s", (order_id,))
            cur.execute("UPDATE stock_items SET status='available', order_id=NULL, sold_at=NULL WHERE order_id=%s",
                        (order_id,))
        con.commit()
    except Exception:
        con.rollback()
        log.exception("refund failed")
        return False, "تعذّر تنفيذ الاسترداد."
    finally:
        con.close()
    gds_bot.notify_order_status(order_id, "مرفوض")
    return True, f"تم استرداد {gds_bot.fmt_amount(amount)} إلى رصيد الزبون."


# =====================================================
# TOTP (RFC 6238) بدون مكتبات خارجية
# =====================================================

def totp_at(secret_b32, step):
    key = base64.b32decode(secret_b32.upper() + "=" * (-len(secret_b32) % 8))
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return f"{value:06d}"


def verify_totp(secret_b32, code, last_step=0, now=None):
    """يرجع رقم الخطوة المقبولة أو None. يمنع إعادة استعمال نفس الرمز."""
    code = (code or "").strip().replace(" ", "")
    if not (code.isdigit() and len(code) == 6):
        return None
    current = int((now if now is not None else time.time()) // 30)
    for step in (current - 1, current, current + 1):
        if step > last_step and hmac.compare_digest(totp_at(secret_b32, step), code):
            return step
    return None


def new_totp_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


TOTP_FAILS = {}


def totp_blocked(account_id):
    now = time.time()
    fails = [t for t in TOTP_FAILS.get(account_id, []) if now - t < 600]
    TOTP_FAILS[account_id] = fails
    return len(fails) >= 5


# =====================================================
# قوالب بوابة الزبون (داكنة + برتقالي)
# =====================================================

CLIENT_BASE = """<!doctype html>
<html lang="ar" dir="rtl" data-theme="dark"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{{ title }} | GDS</title>
<style>
:root{--bg:#0b0c10;--surface:#141827;--surface2:#1a2036;--line:#262d47;--ink:#eef1f8;--muted:#8d97b0;--orange:#ff7a1a;--orange2:#ff9a4a;--green:#2fbf85;--red:#ee5d66;--yellow:#e7b94a}
[data-theme=light]{--bg:#f4f5f9;--surface:#fff;--surface2:#f0f2f8;--line:#e2e6f0;--ink:#161b2e;--muted:#667089}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font-family:Arial,"Segoe UI",sans-serif;font-size:14px}
a{color:inherit;text-decoration:none}.wrap{max-width:1180px;margin:auto;padding:0 18px 60px}
header{position:sticky;top:0;z-index:10;background:color-mix(in srgb,var(--bg) 88%,transparent);backdrop-filter:blur(10px);border-bottom:1px solid var(--line)}
.bar{max-width:1180px;margin:auto;padding:12px 18px;display:flex;align-items:center;gap:16px;flex-wrap:wrap}
.logo{display:flex;align-items:center;gap:9px;font-weight:900}.logo i{width:34px;height:34px;border-radius:10px;background:var(--orange);color:#fff;display:grid;place-items:center;font-style:normal}
nav{display:flex;gap:4px;flex-wrap:wrap;flex:1}nav a{padding:8px 12px;border-radius:9px;color:var(--muted);font-size:13px}nav a:hover{color:var(--ink)}nav a.on{background:var(--surface2);color:var(--ink)}
.pill-bal{display:flex;align-items:center;gap:10px;background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:6px 8px 6px 12px}
.pill-bal small{display:block;color:var(--muted);font-size:10px}.pill-bal b{font-size:14px}
.btn,button{border:0;border-radius:10px;padding:10px 16px;font-weight:700;font-size:13px;cursor:pointer;background:var(--orange);color:#fff;display:inline-block}
.btn.ghost,button.ghost{background:var(--surface2);color:var(--ink);border:1px solid var(--line)}button.bad{background:transparent;color:var(--red);border:1px solid var(--red)}
button.sm,.btn.sm{padding:6px 11px;font-size:12px}
h1{font-size:30px;margin:30px 0 6px}.sub{color:var(--muted);margin-bottom:22px}.eyebrow{color:var(--orange);font-size:11px;letter-spacing:1.5px;font-weight:700}
.card{background:var(--surface);border:1px solid var(--line);border-radius:16px;padding:20px;margin-bottom:16px}
.card h3{margin:0 0 4px;font-size:16px}.hint{color:var(--muted);font-size:12px;margin-bottom:14px}
.hero{background:linear-gradient(135deg,#b3450a,#ff7a1a 70%,#ffa05a);border-radius:20px;padding:28px;color:#fff;display:flex;justify-content:space-between;gap:16px;flex-wrap:wrap;margin-bottom:16px}
.hero small{opacity:.85}.hero .amt{font-size:42px;font-weight:900;margin:6px 0}.hero .btn{background:#fff;color:#b3450a}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:14px}.grid3{display:grid;grid-template-columns:repeat(3,1fr);gap:14px}
.stat small{color:var(--muted)}.stat b{display:block;font-size:24px;margin-top:8px}
.svc{display:flex;flex-direction:column;gap:10px}.svc h4{margin:0;font-size:15px}.svc .price{font-size:20px;font-weight:900}.svc .price s{color:var(--muted);font-size:12px;font-weight:400}
.tag{display:inline-block;padding:3px 9px;border-radius:20px;font-size:11px;background:var(--surface2);color:var(--muted)}
.tag.ok{background:#12372b;color:var(--green)}.tag.warn{background:#3b2f10;color:var(--yellow)}.tag.bad{background:#3b1519;color:var(--red)}
[data-theme=light] .tag.ok{background:#dff5ec}[data-theme=light] .tag.warn{background:#fcf1d2}[data-theme=light] .tag.bad{background:#fde3e5}
input,select,textarea{font:inherit;background:var(--surface2);color:var(--ink);border:1px solid var(--line);border-radius:10px;padding:10px 12px;max-width:100%}
input:focus,select:focus{outline:none;border-color:var(--orange)}.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.tw{overflow-x:auto}table{width:100%;border-collapse:collapse;min-width:560px}th,td{text-align:right;padding:11px 10px;border-bottom:1px solid var(--line);font-size:13px;white-space:nowrap}th{color:var(--muted);font-weight:600;font-size:12px}
.plus{color:var(--green)}.minus{color:var(--red)}.notice{border-radius:12px;padding:13px 16px;margin-bottom:16px;display:flex;justify-content:space-between;gap:12px;align-items:center;flex-wrap:wrap}
.notice.warn{background:#2c2410;border:1px solid #5b4a1c;color:#f3d98b}.notice.ok{background:#10281f;border:1px solid #1e5b43;color:#8be0bc}.notice.err{background:#2d1114;border:1px solid #6b2229;color:#f4a5ab}
[data-theme=light] .notice.warn{background:#fff6dc;color:#80620f}[data-theme=light] .notice.ok{background:#e4f7ee;color:#18704f}[data-theme=light] .notice.err{background:#fde9eb;color:#a1303a}
pre.code{background:var(--surface2);border:1px dashed var(--line);border-radius:10px;padding:12px;white-space:pre-wrap;word-break:break-all;margin:8px 0;font-size:13px}
.pg{display:flex;gap:6px;justify-content:center;margin-top:14px}.pg a,.pg span{padding:7px 12px;border-radius:8px;border:1px solid var(--line);background:var(--surface)}.pg span{background:var(--orange);border-color:var(--orange);color:#fff}
.app{display:flex;flex-direction:column;gap:8px;align-items:flex-start}.app img{width:100%;height:110px;object-fit:cover;border-radius:10px;background:var(--surface2)}
.muted{color:var(--muted)}.mono{font-family:monospace;direction:ltr;display:inline-block}
@media(max-width:800px){.grid3{grid-template-columns:1fr}.hero .amt{font-size:32px}h1{font-size:24px}}
</style></head><body>
<header><div class="bar"><a class="logo" href="/client"><i>G</i>GLOBAL DIGITAL</a>
<nav>
<a href="/client" class="{{ 'on' if active=='home' }}">لوحتي</a>
<a href="/client/services" class="{{ 'on' if active=='services' }}">الخدمات</a>
<a href="/client/apps" class="{{ 'on' if active=='apps' }}">متجر التطبيقات</a>
<a href="/client/orders" class="{{ 'on' if active=='orders' }}">طلباتي</a>
<a href="/client/wallet" class="{{ 'on' if active=='wallet' }}">المحفظة</a>
<a href="/client/security" class="{{ 'on' if active=='security' }}">الأمان و API</a></nav>
<div class="pill-bal"><div><small>الرصيد</small><b>{{ me.dzd|gdsmoney }} DZD</b></div><a class="btn sm" href="/wallet/deposit">اطلب رصيداً</a></div>
<button class="ghost sm" type="button" onclick="gdsTheme()" title="الوضع">◐</button>
<form method="post" action="/logout" style="margin:0"><input type="hidden" name="_csrf_token" value="{{ csrf_token_value }}"><button class="ghost sm" type="submit">خروج ↗</button></form>
</div></header>
<main class="wrap">
{% if flash %}<div class="notice {{ flash[0] }}" style="margin-top:18px">{{ flash[1] }}</div>{% endif %}
<!--BODY-->
</main>
<script>
function gdsTheme(){var h=document.documentElement,t=h.dataset.theme==='dark'?'light':'dark';h.dataset.theme=t;try{localStorage.setItem('gds-theme',t)}catch(e){}}
try{var t=localStorage.getItem('gds-theme');if(t)document.documentElement.dataset.theme=t}catch(e){}
function gdsCopy(b,text){if(navigator.clipboard){navigator.clipboard.writeText(text).then(function(){var o=b.textContent;b.textContent='✓ تم النسخ';setTimeout(function(){b.textContent=o},1500)})}}
function gdsFilter(inp,sel){var q=inp.value.trim().toLowerCase();document.querySelectorAll(sel).forEach(function(el){el.style.display=el.dataset.name.indexOf(q)>-1?'':'none'})}
</script></body></html>"""

CSRF_C = '<input type="hidden" name="_csrf_token" value="{{ csrf_token_value }}">'

DASH_BODY = """
<div class="eyebrow">CLIENT ACCOUNT</div><h1>أهلاً، {{ me.name }}</h1><div class="sub">رصيدك ونشاط حسابك في مكان واحد.</div>
{% if not security.enabled %}<div class="notice warn"><div><b>حسابك غير محمي — فعّل التحقق بخطوتين</b><br><span class="muted">أضف تطبيق مصادقة لحماية رصيدك.</span></div><a class="btn sm" href="/client/security">تفعيل الآن ←</a></div>{% endif %}
<div class="hero"><div><small>الرصيد المتاح</small><div class="amt">{{ me.dzd|gdsmoney }} DZD</div>
<small>مجموعة الأسعار: <b>{{ me.group }}</b>{% if me.usd and me.usd>0 %} &nbsp;·&nbsp; رصيد الدولار: <b>{{ me.usd|gdsmoney }} USD</b>{% endif %}</small></div>
<div style="align-self:flex-end"><a class="btn" href="/wallet/deposit">＋ طلب رصيد</a></div></div>
<div class="grid3"><div class="card stat"><small>طلباتي</small><b>{{ counts.orders }}</b></div>
<div class="card stat"><small>طلبات رصيد قيد المراجعة</small><b>{{ counts.pending }}</b></div>
<div class="card stat"><small>خدمات متاحة</small><b>{{ counts.services }}</b></div></div>
<div class="card"><h3>آخر الحركات</h3><div class="hint">حركات رصيدك الأخيرة</div><div class="tw"><table><thead><tr><th>النوع</th><th>المبلغ</th><th>البيان</th><th>التاريخ</th></tr></thead><tbody>
{% for t in moves %}<tr><td><span class="tag">{{ t.transaction_type }}</span></td>
<td class="{{ 'minus' if t.transaction_type=='شراء' else 'plus' }}">{{ '−' if t.transaction_type=='شراء' else '+' }}{{ t.amount|gdsmoney }} {{ t.currency }}</td>
<td>{{ t.description or '—' }}</td><td>{{ t.created_at|gdsdt }}</td></tr>
{% else %}<tr><td colspan="4" class="muted" style="text-align:center;padding:24px">لا توجد حركات بعد.</td></tr>{% endfor %}
</tbody></table></div><p><a class="muted" href="/client/wallet">السجل الكامل ←</a></p></div>"""

SERVICES_BODY = """
<div class="eyebrow">SERVICES</div><h1>الخدمات</h1><div class="sub">اطلب مباشرة من رصيدك. أسعارك حسب مجموعتك: <b>{{ me.group }}</b></div>
<div class="row" style="margin-bottom:16px"><input type="search" placeholder="ابحث عن خدمة..." style="flex:1;min-width:200px" oninput="gdsFilter(this,'.svc-card')">
<a class="btn ghost" href="/client/services" style="{{ '' if cat else 'background:var(--orange);color:#fff' }}">الكل</a>
{% for c in cats %}<a class="btn ghost" href="/client/services?cat={{ c|urlencode }}" style="{{ 'background:var(--orange);color:#fff' if c==cat }}">{{ c }}</a>{% endfor %}</div>
<div class="grid">{% for p in products %}
<div class="card svc svc-card" data-name="{{ (p.name ~ ' ' ~ p.category)|lower }}">
 <span class="tag">{{ p.category }}</span><h4>{{ p.name }}</h4>
 {% if p.description and not p.description.startswith('عنصر من الكتالوج') %}<div class="muted" style="font-size:12px">{{ p.description[:110] }}</div>{% endif %}
 <div>{% if p.auto %}{% if p.stock>0 %}<span class="tag ok">⚡ تسليم تلقائي · متوفر {{ p.stock }}</span>{% else %}<span class="tag bad">نفد المخزون</span>{% endif %}{% else %}<span class="tag warn">تسليم يدوي</span>{% endif %}</div>
 <div class="price">{{ p.my_price|gdsmoney }} <small>{{ p.currency }}</small>{% if p.my_price != p.base %} <s>{{ p.base|gdsmoney }}</s>{% endif %}</div>
 <form method="post" action="/client/buy/{{ p.id }}" class="row" onsubmit="if(!confirm('تأكيد الشراء؟ سيُخصم المبلغ من رصيدك.'))return false;this.querySelector('button').disabled=true">""" + CSRF_C + """
  <input type="number" name="qty" value="1" min="1" max="20" style="width:70px"><button type="submit" {{ 'disabled' if p.auto and p.stock<=0 }}>اطلب ↗</button></form>
</div>{% else %}<div class="card muted">لا توجد خدمات منشورة حالياً.</div>{% endfor %}</div>"""

ORDERS_BODY = """
<div class="eyebrow">ORDERS</div><h1>طلباتي</h1><div class="sub">حالة طلباتك وبيانات التسليم.</div>
{% for o in orders %}<div class="card"><div class="row" style="justify-content:space-between">
<div><b>#{{ o.id }} · {{ o.product }}</b><div class="muted" style="font-size:12px">{{ o.created_at|gdsdt }}</div></div>
<div class="row"><span class="tag {{ 'ok' if o.status=='مكتمل' else ('bad' if o.status=='مرفوض' else 'warn') }}">{{ o.status }}</span>
<span class="tag">{{ o.total_amount|gdsmoney }} {{ o.currency }}</span></div></div>
{% if o.delivery %}<div class="hint" style="margin-top:12px">🎉 بيانات التسليم</div><pre class="code">{{ o.delivery }}</pre>
<button class="ghost sm" type="button" onclick="gdsCopy(this, this.dataset.t)" data-t="{{ o.delivery }}">نسخ</button>
{% elif o.status=='جديد' %}<div class="muted" style="margin-top:10px">⏳ طلبك قيد المعالجة اليدوية وسنوافيك قريباً.</div>{% endif %}</div>
{% else %}<div class="card muted">لا توجد طلبات بعد. <a href="/client/services" style="color:var(--orange)">تصفّح الخدمات ←</a></div>{% endfor %}
{% if pages>1 %}<div class="pg">{% for n in nums %}{% if n==pg %}<span>{{ n }}</span>{% else %}<a href="?page={{ n }}">{{ n }}</a>{% endif %}{% endfor %}</div>{% endif %}"""

WALLET_BODY = """
<div class="eyebrow">WALLET</div><h1>المحفظة</h1><div class="sub">رصيدك وسجل حركاته الكامل.</div>
<div class="grid3"><div class="card stat"><small>رصيد الدينار</small><b>{{ me.dzd|gdsmoney }} DZD</b></div>
<div class="card stat"><small>رصيد الدولار</small><b>{{ me.usd|gdsmoney }} USD</b></div>
<div class="card stat"><small>طلب رصيد</small><a class="btn sm" href="/wallet/deposit" style="margin-top:10px">＋ طلب رصيد</a></div></div>
<div class="card"><h3>الحركات</h3><div class="tw"><table><thead><tr><th>النوع</th><th>المبلغ</th><th>البيان</th><th>التاريخ</th></tr></thead><tbody>
{% for t in moves %}<tr><td><span class="tag">{{ t.transaction_type }}</span></td><td class="{{ 'minus' if t.transaction_type=='شراء' else 'plus' }}">{{ '−' if t.transaction_type=='شراء' else '+' }}{{ t.amount|gdsmoney }} {{ t.currency }}</td><td>{{ t.description or '—' }}</td><td>{{ t.created_at|gdsdt }}</td></tr>
{% else %}<tr><td colspan="4" class="muted" style="text-align:center;padding:24px">لا توجد حركات.</td></tr>{% endfor %}</tbody></table></div>
{% if pages>1 %}<div class="pg">{% for n in nums %}{% if n==pg %}<span>{{ n }}</span>{% else %}<a href="?page={{ n }}">{{ n }}</a>{% endif %}{% endfor %}</div>{% endif %}</div>
<div class="card"><h3>طلبات الرصيد</h3><div class="tw"><table><thead><tr><th>المبلغ</th><th>الوسيلة</th><th>الحالة</th><th>التاريخ</th></tr></thead><tbody>
{% for d in deposits %}<tr><td>{{ d.amount|gdsmoney }} {{ d.currency }}</td><td>{{ d.payment_method }}</td><td><span class="tag {{ 'ok' if d.status=='approved' else ('bad' if d.status=='rejected' else 'warn') }}">{{ {'pending':'قيد المراجعة','approved':'معتمد','rejected':'مرفوض'}.get(d.status, d.status) }}</span></td><td>{{ d.created_at|gdsdt }}</td></tr>
{% else %}<tr><td colspan="4" class="muted" style="text-align:center;padding:20px">لا توجد طلبات.</td></tr>{% endfor %}</tbody></table></div></div>"""

APPS_BODY = """
<div class="eyebrow">APP LIBRARY</div><h1>متجر التطبيقات</h1><div class="sub">التطبيقات المرافقة لخدماتك، جاهزة متى احتجتها.</div>
<input type="search" placeholder="ابحث عن تطبيق..." style="width:100%;max-width:360px;margin-bottom:16px" oninput="gdsFilter(this,'.app-card')">
<div class="grid">{% for a in apps %}<div class="card app app-card" data-name="{{ (a.name ~ ' ' ~ a.platform)|lower }}">
{% if a.logo_url %}<img src="{{ a.logo_url }}" alt="{{ a.name }}" loading="lazy">{% endif %}
<span class="tag">{{ a.platform }}</span><b>{{ a.name }}</b>
{% if a.code %}<div class="row"><span class="muted">الكود</span><span class="mono">{{ a.code }}</span><button class="ghost sm" type="button" onclick="gdsCopy(this, this.dataset.t)" data-t="{{ a.code }}">نسخ</button></div>{% endif %}
<a class="btn sm" href="/client/apps/{{ a.id }}/go" rel="noopener">⬇ تحميل</a></div>
{% else %}<div class="card muted">لا توجد تطبيقات بعد.</div>{% endfor %}</div>"""

SECURITY_BODY = """
<div class="eyebrow">SECURITY</div><h1>الأمان و API</h1><div class="sub">احمِ حسابك وأدِر مفاتيح الربط.</div>
{% if new_key %}<div class="notice ok" style="display:block"><b>مفتاح API الجديد — انسخه الآن، لن يظهر مرة أخرى:</b><pre class="code">{{ new_key }}</pre>
<button class="ghost sm" type="button" onclick="gdsCopy(this, this.dataset.t)" data-t="{{ new_key }}">نسخ</button></div>{% endif %}
<div class="card"><h3>التحقق بخطوتين (2FA)</h3>
{% if sec.enabled %}<p><span class="tag ok">✓ مفعّل</span></p>
<form method="post" action="/client/security/2fa/disable" class="row">""" + CSRF_C + """<input name="code" placeholder="رمز التطبيق (6 أرقام)" inputmode="numeric" maxlength="6" required><button class="bad" type="submit">تعطيل</button></form>
{% elif sec.secret %}<p class="muted">1) أضف هذا المفتاح في تطبيق المصادقة (Google Authenticator / Authy). 2) أدخل الرمز المكوّن من 6 أرقام لتأكيد التفعيل.</p>
<pre class="code">{{ sec.secret }}</pre><p><a class="mono" href="{{ sec.uri }}" style="color:var(--orange)">فتح في تطبيق المصادقة (otpauth)</a></p>
<form method="post" action="/client/security/2fa/enable" class="row">""" + CSRF_C + """<input name="code" placeholder="الرمز" inputmode="numeric" maxlength="6" required><button type="submit">تأكيد وتفعيل</button></form>
{% else %}<p class="muted">يضيف طبقة حماية: لن يُسمح بالدخول إلى رصيدك دون رمز من هاتفك.</p>
<form method="post" action="/client/security/2fa/start">""" + CSRF_C + """<button type="submit">إعداد 2FA</button></form>{% endif %}</div>
<div class="card"><h3>مفاتيح API</h3><div class="hint">اربط نظامك بالمتجر: عرض الرصيد والخدمات وإنشاء الطلبات.</div>
<div class="tw"><table><thead><tr><th>الاسم</th><th>البادئة</th><th>أُنشئ</th><th>آخر استعمال</th><th></th></tr></thead><tbody>
{% for k in keys %}<tr><td>{{ k.label or '—' }}</td><td class="mono">{{ k.key_prefix }}…</td><td>{{ k.created_at|gdsdt }}</td><td>{{ k.last_used_at|gdsdt }}</td><td>
<form method="post" action="/client/security/api/revoke">""" + CSRF_C + """<input type="hidden" name="id" value="{{ k.id }}"><button class="bad sm" type="submit">إلغاء</button></form></td></tr>
{% else %}<tr><td colspan="5" class="muted" style="text-align:center;padding:18px">لا توجد مفاتيح.</td></tr>{% endfor %}</tbody></table></div>
<form method="post" action="/client/security/api/create" class="row" style="margin-top:12px">""" + CSRF_C + """<input name="label" placeholder="اسم المفتاح (مثلاً: موقعي)" maxlength="60"><button type="submit">＋ إنشاء مفتاح</button></form>
<pre class="code">curl -H "Authorization: Bearer YOUR_KEY" {{ base }}/api/v1/balance
curl -H "Authorization: Bearer YOUR_KEY" {{ base }}/api/v1/services
curl -X POST -H "Authorization: Bearer YOUR_KEY" -H "Content-Type: application/json" \\
  -d '{"product_id": 12, "quantity": 1}' {{ base }}/api/v1/orders</pre></div>
<div class="card"><h3>السجل الأمني</h3><div class="tw"><table><thead><tr><th>الحدث</th><th>IP</th><th>التاريخ</th></tr></thead><tbody>
{% for e in events %}<tr><td>{{ e.event }}</td><td class="mono">{{ e.ip or '—' }}</td><td>{{ e.created_at|gdsdt }}</td></tr>
{% else %}<tr><td colspan="3" class="muted" style="text-align:center;padding:18px">لا أحداث.</td></tr>{% endfor %}</tbody></table></div></div>"""

TWOFA_BODY = """
<div style="max-width:420px;margin:60px auto"><div class="card"><h3>التحقق بخطوتين</h3><div class="hint">أدخل الرمز المكوّن من 6 أرقام من تطبيق المصادقة.</div>
{% if error %}<div class="notice err">{{ error }}</div>{% endif %}
<form method="post">""" + CSRF_C + """<input type="hidden" name="next" value="{{ nxt }}"><input name="code" inputmode="numeric" maxlength="6" autofocus required style="width:100%;font-size:22px;text-align:center;letter-spacing:8px"><button type="submit" style="width:100%;margin-top:12px">تأكيد</button></form></div></div>"""


# =====================================================
# التركيب
# =====================================================

def install(app, *, db, admin_page, money, client_ip, base_url):
    CTX.update(db=db, money=money, client_ip=client_ip, base=base_url.rstrip("/"))

    def cflash(kind, message):
        session["_cflash"] = (kind, message)

    def client_page(title, active, body, cur, account_id, status=200, **ctx):
        cur.execute("""SELECT a.full_name, g.name AS gname,
                       COALESCE((SELECT balance FROM customer_wallet_accounts WHERE customer_account_id=a.id AND currency='DZD'),0) AS dzd,
                       COALESCE((SELECT balance FROM customer_wallet_accounts WHERE customer_account_id=a.id AND currency='USD'),0) AS usd
                       FROM customer_accounts a LEFT JOIN price_groups g ON g.id=a.price_group_id WHERE a.id=%s""",
                    (account_id,))
        row = cur.fetchone() or {}
        me = {"name": row.get("full_name", ""), "group": row.get("gname") or "عادي",
              "dzd": row.get("dzd", 0), "usd": row.get("usd", 0)}
        html_out = render_template_string(CLIENT_BASE.replace("<!--BODY-->", body), title=title, active=active,
                                          me=me, flash=session.pop("_cflash", None), **ctx)
        return html_out, status

    def client_required(fn):
        from functools import wraps

        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not session.get("customer_account_id"):
                return redirect("/login?next=" + quote(request.path))
            return fn(*args, **kwargs)
        return wrapper

    def logged_login_once(cur, account_id):
        if session.get("gds_login_logged") != account_id:
            log_event(cur, account_id, "تسجيل دخول")
            session["gds_login_logged"] = account_id
            return True
        return False

    def security_state(cur, account_id):
        cur.execute("SELECT totp_enabled, totp_secret FROM customer_security WHERE customer_account_id=%s",
                    (account_id,))
        row = cur.fetchone()
        return {"enabled": bool(row and row["totp_enabled"]), "secret": row["totp_secret"] if row else None}

    # ------------------------------------------------------------
    # بوابة 2FA: تحمي صفحات الرصيد والدفع مهما كانت طريقة تسجيل الدخول
    # ------------------------------------------------------------

    @app.before_request
    def twofa_gate():
        path = request.path
        protected = (path.startswith("/client") or path in ("/account", "/checkout")
                     or path.startswith("/wallet/deposit"))
        if not protected or path.startswith("/client/2fa"):
            return None
        account_id = session.get("customer_account_id")
        if not account_id or session.get("gds_2fa_ok") == account_id:
            return None
        con = db()
        try:
            with con.cursor() as cur:
                enabled = security_state(cur, account_id)["enabled"]
        finally:
            con.close()
        if not enabled:
            return None
        if request.method != "GET":
            return "يلزم التحقق بخطوتين أولاً.", 403
        return redirect("/client/2fa?next=" + quote(path))

    @app.route("/client/2fa", methods=["GET", "POST"])
    def client_2fa():
        account_id = session.get("customer_account_id")
        if not account_id:
            return redirect("/login")
        nxt = request.values.get("next", "/client")
        if not nxt.startswith("/") or nxt.startswith("//") or "\\" in nxt:
            nxt = "/client"
        error = None
        if request.method == "POST":
            if totp_blocked(account_id):
                error = "محاولات كثيرة. انتظر 10 دقائق."
            else:
                con = db()
                try:
                    with con.cursor() as cur:
                        cur.execute("""SELECT totp_secret, last_step FROM customer_security
                                       WHERE customer_account_id=%s AND totp_enabled=TRUE FOR UPDATE""", (account_id,))
                        row = cur.fetchone()
                        step = verify_totp(row["totp_secret"], request.form.get("code"), row["last_step"]) if row else None
                        if step:
                            cur.execute("UPDATE customer_security SET last_step=%s WHERE customer_account_id=%s",
                                        (step, account_id))
                            log_event(cur, account_id, "تحقق 2FA ناجح")
                        else:
                            TOTP_FAILS.setdefault(account_id, []).append(time.time())
                            log_event(cur, account_id, "رمز 2FA خاطئ")
                    con.commit()
                finally:
                    con.close()
                if step:
                    session["gds_2fa_ok"] = account_id
                    return redirect(nxt)
                error = "الرمز غير صحيح."
        con = db()
        try:
            with con.cursor() as cur:
                return client_page("التحقق بخطوتين", "security", TWOFA_BODY, cur, account_id,
                                   error=error, nxt=nxt)
        finally:
            con.close()

    # ------------------------------------------------------------
    # صفحات البوابة
    # ------------------------------------------------------------

    @app.route("/client")
    @client_required
    def client_home():
        account_id = session["customer_account_id"]
        con = db()
        try:
            with con.cursor() as cur:
                if logged_login_once(cur, account_id):
                    con.commit()
                cur.execute("""SELECT t.transaction_type, t.amount, t.description, t.created_at, w.currency
                               FROM customer_wallet_transactions t JOIN customer_wallet_accounts w ON w.id=t.wallet_account_id
                               WHERE w.customer_account_id=%s ORDER BY t.id DESC LIMIT 8""", (account_id,))
                moves = cur.fetchall()
                cur.execute("SELECT COUNT(*) AS n FROM orders WHERE customer_account_id=%s", (account_id,))
                orders = cur.fetchone()["n"]
                cur.execute("""SELECT COUNT(*) AS n FROM wallet_deposit_requests
                               WHERE customer_account_id=%s AND status='pending'""", (account_id,))
                pending = cur.fetchone()["n"]
                cur.execute("SELECT COUNT(*) AS n FROM products WHERE active=TRUE")
                services = cur.fetchone()["n"]
                sec = security_state(cur, account_id)
                return client_page("لوحتي", "home", DASH_BODY, cur, account_id, moves=moves, security=sec,
                                   counts={"orders": orders, "pending": pending, "services": services})
        finally:
            con.close()

    @app.route("/client/services")
    @client_required
    def client_services():
        account_id = session["customer_account_id"]
        cat = request.args.get("cat", "")
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("SELECT price_group_id FROM customer_accounts WHERE id=%s", (account_id,))
                group_id = cur.fetchone()["price_group_id"]
                resolve = make_price_resolver(cur, group_id)
                cur.execute("""SELECT p.id, p.name, p.category, p.price, p.currency, p.description, p.fulfillment,
                                      COALESCE(s.n,0) AS stock
                               FROM products p LEFT JOIN (SELECT product_id, COUNT(*) AS n FROM stock_items
                                    WHERE status='available' GROUP BY product_id) s ON s.product_id=p.id
                               WHERE p.active=TRUE ORDER BY p.category, p.name""")
                rows = cur.fetchall()
                cats = sorted({r["category"] for r in rows})
                products = []
                for r in rows:
                    if cat and r["category"] != cat:
                        continue
                    try:
                        base = money(r["price"])
                        mine = resolve(r["id"], r["price"])
                    except ValueError:
                        continue
                    if mine <= 0:
                        continue
                    r["base"], r["my_price"], r["auto"] = base, mine, r["fulfillment"] == "stock"
                    products.append(r)
                return client_page("الخدمات", "services", SERVICES_BODY, cur, account_id,
                                   products=products, cats=cats, cat=cat)
        finally:
            con.close()

    @app.route("/client/buy/<int:product_id>", methods=["POST"])
    @client_required
    def client_buy(product_id):
        account_id = session["customer_account_id"]
        try:
            r = purchase(account_id, product_id, request.form.get("qty", 1))
        except PurchaseError as exc:
            cflash("err", exc.message)
            return redirect("/client/services")
        cflash("ok", f"تم الطلب #{r['order_id']} بنجاح" + (" وتم التسليم فوراً ✅" if r["codes"] else "."))
        return redirect("/client/orders")

    @app.route("/client/orders")
    @client_required
    def client_orders():
        account_id = session["customer_account_id"]
        pg = safe_int(request.args.get("page"))
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS n FROM orders WHERE customer_account_id=%s", (account_id,))
                total = cur.fetchone()["n"]
                pages = max(1, -(-total // 10))
                pg = min(pg, pages)
                cur.execute("""SELECT o.id, o.product, o.status, o.total_amount, o.currency, o.created_at,
                                      CASE WHEN o.verified_amount_paid >= COALESCE(o.total_amount,0)
                                                AND d.status='تم الإرسال' THEN d.delivery_content END AS delivery
                               FROM orders o LEFT JOIN deliveries d ON d.order_id=o.id
                               WHERE o.customer_account_id=%s ORDER BY o.id DESC LIMIT 10 OFFSET %s""",
                            (account_id, (pg - 1) * 10))
                orders = cur.fetchall()
                return client_page("طلباتي", "orders", ORDERS_BODY, cur, account_id, orders=orders,
                                   pages=pages, pg=pg, nums=pages_list(pg, pages))
        finally:
            con.close()

    @app.route("/client/wallet")
    @client_required
    def client_wallet():
        account_id = session["customer_account_id"]
        pg = safe_int(request.args.get("page"))
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("""SELECT COUNT(*) AS n FROM customer_wallet_transactions t
                               JOIN customer_wallet_accounts w ON w.id=t.wallet_account_id
                               WHERE w.customer_account_id=%s""", (account_id,))
                total = cur.fetchone()["n"]
                pages = max(1, -(-total // PER_PAGE))
                pg = min(pg, pages)
                cur.execute("""SELECT t.transaction_type, t.amount, t.description, t.created_at, w.currency
                               FROM customer_wallet_transactions t JOIN customer_wallet_accounts w ON w.id=t.wallet_account_id
                               WHERE w.customer_account_id=%s ORDER BY t.id DESC LIMIT %s OFFSET %s""",
                            (account_id, PER_PAGE, (pg - 1) * PER_PAGE))
                moves = cur.fetchall()
                cur.execute("""SELECT amount, currency, payment_method, status, created_at FROM wallet_deposit_requests
                               WHERE customer_account_id=%s ORDER BY created_at DESC LIMIT 10""", (account_id,))
                deposits = cur.fetchall()
                return client_page("المحفظة", "wallet", WALLET_BODY, cur, account_id, moves=moves,
                                   deposits=deposits, pages=pages, pg=pg, nums=pages_list(pg, pages))
        finally:
            con.close()

    @app.route("/client/apps")
    @client_required
    def client_apps():
        account_id = session["customer_account_id"]
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("""SELECT id, name, platform, code, logo_url FROM app_catalog
                               WHERE active=TRUE ORDER BY name""")
                return client_page("متجر التطبيقات", "apps", APPS_BODY, cur, account_id, apps=cur.fetchall())
        finally:
            con.close()

    @app.route("/client/apps/<int:app_id>/go")
    @client_required
    def client_app_go(app_id):
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("""UPDATE app_catalog SET downloads=downloads+1 WHERE id=%s AND active=TRUE
                               RETURNING download_url""", (app_id,))
                row = cur.fetchone()
            con.commit()
        finally:
            con.close()
        if not row or not row["download_url"].startswith("https://"):
            return redirect("/client/apps")
        return redirect(row["download_url"])

    # ------------------------------------------------------------
    # الأمان: 2FA + مفاتيح API
    # ------------------------------------------------------------

    def security_page(account_id, new_key=None):
        con = db()
        try:
            with con.cursor() as cur:
                sec = security_state(cur, account_id)
                cur.execute("SELECT email FROM customer_accounts WHERE id=%s", (account_id,))
                email = cur.fetchone()["email"]
                sec["uri"] = ("otpauth://totp/" + quote(f"GDS:{email}") + "?" +
                              urlencode({"secret": sec["secret"] or "", "issuer": "GDS"}))
                cur.execute("""SELECT id, label, key_prefix, created_at, last_used_at FROM api_keys
                               WHERE customer_account_id=%s AND NOT revoked ORDER BY id DESC""", (account_id,))
                keys = cur.fetchall()
                cur.execute("""SELECT event, ip, created_at FROM security_log
                               WHERE customer_account_id=%s ORDER BY id DESC LIMIT 15""", (account_id,))
                events = cur.fetchall()
                return client_page("الأمان و API", "security", SECURITY_BODY, cur, account_id, sec=sec,
                                   keys=keys, events=events, new_key=new_key, base=CTX["base"])
        finally:
            con.close()

    @app.route("/client/security")
    @client_required
    def client_security():
        return security_page(session["customer_account_id"])

    @app.route("/client/security/2fa/start", methods=["POST"])
    @client_required
    def client_2fa_start():
        account_id = session["customer_account_id"]
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("""INSERT INTO customer_security(customer_account_id, totp_secret, totp_enabled, last_step)
                               VALUES (%s, %s, FALSE, 0)
                               ON CONFLICT (customer_account_id) DO UPDATE SET totp_secret=EXCLUDED.totp_secret
                               WHERE customer_security.totp_enabled=FALSE""", (account_id, new_totp_secret()))
            con.commit()
        finally:
            con.close()
        return redirect("/client/security")

    @app.route("/client/security/2fa/enable", methods=["POST"])
    @client_required
    def client_2fa_enable():
        account_id = session["customer_account_id"]
        con = db()
        ok = False
        try:
            with con.cursor() as cur:
                cur.execute("""SELECT totp_secret FROM customer_security
                               WHERE customer_account_id=%s AND totp_enabled=FALSE FOR UPDATE""", (account_id,))
                row = cur.fetchone()
                step = verify_totp(row["totp_secret"], request.form.get("code")) if row and row["totp_secret"] else None
                if step:
                    cur.execute("""UPDATE customer_security SET totp_enabled=TRUE, last_step=%s
                                   WHERE customer_account_id=%s""", (step, account_id))
                    log_event(cur, account_id, "تفعيل 2FA")
                    ok = True
            con.commit()
        finally:
            con.close()
        if ok:
            session["gds_2fa_ok"] = account_id
        cflash("ok" if ok else "err", "تم تفعيل التحقق بخطوتين ✅" if ok else "الرمز غير صحيح. حاول مجدداً.")
        return redirect("/client/security")

    @app.route("/client/security/2fa/disable", methods=["POST"])
    @client_required
    def client_2fa_disable():
        account_id = session["customer_account_id"]
        if totp_blocked(account_id):
            cflash("err", "محاولات كثيرة. انتظر 10 دقائق.")
            return redirect("/client/security")
        con = db()
        ok = False
        try:
            with con.cursor() as cur:
                cur.execute("""SELECT totp_secret, last_step FROM customer_security
                               WHERE customer_account_id=%s AND totp_enabled=TRUE FOR UPDATE""", (account_id,))
                row = cur.fetchone()
                step = verify_totp(row["totp_secret"], request.form.get("code"), row["last_step"]) if row else None
                if step:
                    cur.execute("""UPDATE customer_security SET totp_enabled=FALSE, totp_secret=NULL, last_step=0
                                   WHERE customer_account_id=%s""", (account_id,))
                    log_event(cur, account_id, "تعطيل 2FA")
                    ok = True
                else:
                    TOTP_FAILS.setdefault(account_id, []).append(time.time())
            con.commit()
        finally:
            con.close()
        cflash("ok" if ok else "err", "تم تعطيل التحقق بخطوتين." if ok else "الرمز غير صحيح.")
        return redirect("/client/security")

    @app.route("/client/security/api/create", methods=["POST"])
    @client_required
    def client_api_create():
        account_id = session["customer_account_id"]
        label = request.form.get("label", "").strip()[:60]
        key = "gds_" + secrets.token_urlsafe(32)
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS n FROM api_keys WHERE customer_account_id=%s AND NOT revoked",
                            (account_id,))
                if cur.fetchone()["n"] >= 5:
                    cflash("err", "الحد الأقصى 5 مفاتيح نشطة. ألغِ مفتاحاً أولاً.")
                    return redirect("/client/security")
                cur.execute("""INSERT INTO api_keys(customer_account_id, label, key_prefix, key_hash)
                               VALUES (%s, %s, %s, %s)""",
                            (account_id, label, key[:10], hashlib.sha256(key.encode()).hexdigest()))
                log_event(cur, account_id, "إنشاء مفتاح API")
            con.commit()
        finally:
            con.close()
        return security_page(account_id, new_key=key)

    @app.route("/client/security/api/revoke", methods=["POST"])
    @client_required
    def client_api_revoke():
        account_id = session["customer_account_id"]
        key_id = request.form.get("id", "")
        if key_id.isdigit():
            con = db()
            try:
                with con.cursor() as cur:
                    cur.execute("""UPDATE api_keys SET revoked=TRUE WHERE id=%s AND customer_account_id=%s
                                   AND NOT revoked""", (int(key_id), account_id))
                    if cur.rowcount:
                        log_event(cur, account_id, "إلغاء مفتاح API")
                con.commit()
            finally:
                con.close()
        cflash("ok", "تم إلغاء المفتاح.")
        return redirect("/client/security")

    # ------------------------------------------------------------
    # API للموزّعين
    # ------------------------------------------------------------

    API_HITS = {}

    def api_auth():
        header = request.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            return None
        digest = hashlib.sha256(header[7:].strip().encode()).hexdigest()
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("""SELECT k.id, k.customer_account_id FROM api_keys k
                               JOIN customer_accounts a ON a.id=k.customer_account_id
                               WHERE k.key_hash=%s AND NOT k.revoked AND a.is_active=TRUE""", (digest,))
                row = cur.fetchone()
                if row:
                    cur.execute("UPDATE api_keys SET last_used_at=CURRENT_TIMESTAMP WHERE id=%s", (row["id"],))
            con.commit()
        finally:
            con.close()
        if not row:
            return None
        now = time.time()
        hits = [t for t in API_HITS.get(row["id"], []) if now - t < 60]
        hits.append(now)
        API_HITS[row["id"]] = hits
        if len(hits) > 60:
            return "rate"
        return row["customer_account_id"]

    def api_guard():
        auth = api_auth()
        if auth is None:
            return None, (jsonify(error="invalid_api_key"), 401)
        if auth == "rate":
            return None, (jsonify(error="rate_limited"), 429)
        return auth, None

    @app.route("/api/v1/balance")
    def api_balance():
        account_id, err = api_guard()
        if err:
            return err
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("""SELECT currency, balance FROM customer_wallet_accounts
                               WHERE customer_account_id=%s""", (account_id,))
                data = {c: "0.00" for c in CURRENCIES}
                data.update({r["currency"]: str(r["balance"]) for r in cur.fetchall()})
        finally:
            con.close()
        return jsonify(balances=data)

    @app.route("/api/v1/services")
    def api_services():
        account_id, err = api_guard()
        if err:
            return err
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("SELECT price_group_id FROM customer_accounts WHERE id=%s", (account_id,))
                resolve = make_price_resolver(cur, cur.fetchone()["price_group_id"])
                cur.execute("""SELECT p.id, p.name, p.category, p.price, p.currency, p.fulfillment, COALESCE(s.n,0) AS stock
                               FROM products p LEFT JOIN (SELECT product_id, COUNT(*) AS n FROM stock_items
                                    WHERE status='available' GROUP BY product_id) s ON s.product_id=p.id
                               WHERE p.active=TRUE ORDER BY p.id""")
                out = []
                for r in cur.fetchall():
                    try:
                        price = resolve(r["id"], r["price"])
                    except ValueError:
                        continue
                    if price <= 0:
                        continue
                    auto = r["fulfillment"] == "stock"
                    out.append({"id": r["id"], "name": r["name"], "category": r["category"],
                                "price": str(price), "currency": r["currency"],
                                "fulfillment": "automatic" if auto else "manual",
                                "in_stock": (r["stock"] > 0) if auto else None})
        finally:
            con.close()
        return jsonify(services=out)

    @app.route("/api/v1/orders", methods=["POST"])
    def api_create_order():
        account_id, err = api_guard()
        if err:
            return err
        body = request.get_json(silent=True) or {}
        try:
            product_id = int(body.get("product_id"))
        except (TypeError, ValueError):
            return jsonify(error="invalid_product_id"), 400
        try:
            r = purchase(account_id, product_id, body.get("quantity", 1))
        except PurchaseError as exc:
            code = {"balance": 402, "stock": 409, "auth": 403}.get(exc.kind, 400)
            return jsonify(error=exc.kind, message=exc.message), code
        return jsonify(order_id=r["order_id"], status=r["status"], total=str(r["total"]),
                       currency=r["currency"], delivery=r["codes"]), 201

    @app.route("/api/v1/orders/<int:order_id>")
    def api_get_order(order_id):
        account_id, err = api_guard()
        if err:
            return err
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("""SELECT o.id, o.product, o.status, o.total_amount, o.currency,
                                      CASE WHEN o.verified_amount_paid >= COALESCE(o.total_amount,0)
                                                AND d.status='تم الإرسال' THEN d.delivery_content END AS delivery
                               FROM orders o LEFT JOIN deliveries d ON d.order_id=o.id
                               WHERE o.id=%s AND o.customer_account_id=%s""", (order_id, account_id))
                o = cur.fetchone()
        finally:
            con.close()
        if not o:
            return jsonify(error="not_found"), 404
        return jsonify(order_id=o["id"], product=o["product"], status=o["status"], total=str(o["total_amount"]),
                       currency=o["currency"], delivery=o["delivery"].split("\n") if o["delivery"] else None)

    # ------------------------------------------------------------
    # صفحات الإدارة
    # ------------------------------------------------------------

    def apage(title, active, body, subtitle="", status=200, **ctx):
        html_out = render_template_string(ADMIN_BASE.replace("<!--BODY-->", body), title=title, active=active,
                                          subtitle=subtitle, flash=session.pop("_flash", None), **ctx)
        return html_out, status

    def aflash(kind, message):
        session["_flash"] = (kind, message)

    def back(default):
        target = request.form.get("next", "")
        return redirect(target if target.startswith("/admin") and "//" not in target else default)

    # ---- الزبائن ----

    CLIENTS_BODY = """
<div class="stats">
 <div class="stat"><small>إجمالي الزبائن</small><strong>{{ k.total }}</strong></div>
 <div class="stat"><small>نشطون</small><strong>{{ k.active }}</strong></div>
 <div class="stat"><small>أرصدة متداولة DZD</small><strong>{{ k.dzd|gdsmoney }}</strong></div>
 <div class="stat"><small>أرصدة متداولة USD</small><strong>{{ k.usd|gdsmoney }}</strong></div>
 <div class="stat"><small>إجمالي الشحن DZD</small><strong>{{ k.credited|gdsmoney }}</strong></div>
 <div class="stat"><small>طلبات رصيد معلّقة</small><strong>{{ k.pending }}</strong></div>
 <div class="stat"><small>أكواد متاحة بالمخزون</small><strong>{{ k.stock }}</strong></div>
</div>
<div class="panel"><form class="filters" method="get"><input type="search" name="q" value="{{ q }}" placeholder="بحث بالاسم أو البريد">
<button class="gold" type="submit">بحث</button><a class="btn ghost" href="/admin/clients">مسح</a><a class="btn ghost" href="/admin/wallet/deposits">طلبات الرصيد ({{ k.pending }})</a></form>
<div class="tw"><table><thead><tr><th>#</th><th>الزبون</th><th>رصيد DZD</th><th>رصيد USD</th><th>الطلبات</th><th>المجموعة</th><th>الحالة</th><th>إضافة رصيد</th></tr></thead><tbody>
{% for c in clients %}<tr><td>{{ c.id }}</td><td><b>{{ c.full_name }}</b><br><span class="muted">{{ c.email }}</span></td>
<td>{{ c.dzd|gdsmoney }}</td><td>{{ c.usd|gdsmoney }}</td><td>{{ c.orders }}</td>
<td><form class="inline" method="post" action="/admin/clients/{{ c.id }}/group">""" + CSRF + """<select name="group_id" onchange="this.form.submit()">{% for g in groups %}<option value="{{ g.id }}" {{ 'selected' if g.id==c.price_group_id }}>{{ g.name }}</option>{% endfor %}</select></form></td>
<td><form class="inline" method="post" action="/admin/clients/{{ c.id }}/active">""" + CSRF + """<button class="sm {{ 'ok' if c.is_active else 'bad' }}" type="submit">{{ 'نشط' if c.is_active else 'موقوف' }}</button></form></td>
<td><form class="inline" method="post" action="/admin/clients/{{ c.id }}/credit">""" + CSRF + """<input name="amount" placeholder="المبلغ" inputmode="decimal" style="width:90px" required><select name="currency"><option>DZD</option><option>USD</option></select><input name="note" placeholder="السبب" style="width:110px" required><button class="sm gold" type="submit">＋</button></form></td></tr>
{% else %}<tr><td colspan="8" style="text-align:center;padding:24px;color:#7c8798">لا زبائن.</td></tr>{% endfor %}
</tbody></table></div>
{% if pages > 1 %}<div class="pg">{% for n in nums %}{% if n==pg %}<span>{{ n }}</span>{% else %}<a href="?q={{ q|urlencode }}&page={{ n }}">{{ n }}</a>{% endif %}{% endfor %}</div>{% endif %}
<p class="muted">إضافة الرصيد اليدوية تُسجَّل في دفتر الحركات كـ«تسوية» مع السبب. شحن الرصيد العادي يتم عبر اعتماد طلبات الرصيد.</p></div>"""

    @app.route("/admin/clients")
    @admin_page
    def admin_clients():
        q = request.args.get("q", "").strip()[:80]
        pg = safe_int(request.args.get("page"))
        where, params = "TRUE", []
        if q:
            where, params = "(a.full_name ILIKE %s OR a.email ILIKE %s)", [gds_bot.like_pattern(q)] * 2
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("""SELECT COUNT(*) AS total, COUNT(*) FILTER (WHERE is_active) AS active
                               FROM customer_accounts""")
                k = dict(cur.fetchone())
                cur.execute("""SELECT currency, COALESCE(SUM(balance),0) AS s FROM customer_wallet_accounts GROUP BY currency""")
                bal = {r["currency"]: r["s"] for r in cur.fetchall()}
                k["dzd"], k["usd"] = bal.get("DZD", 0), bal.get("USD", 0)
                cur.execute("""SELECT COALESCE(SUM(t.amount),0) AS s FROM customer_wallet_transactions t
                               JOIN customer_wallet_accounts w ON w.id=t.wallet_account_id
                               WHERE w.currency='DZD' AND t.transaction_type IN ('إيداع','تسوية')""")
                k["credited"] = cur.fetchone()["s"]
                cur.execute("SELECT COUNT(*) AS n FROM wallet_deposit_requests WHERE status='pending'")
                k["pending"] = cur.fetchone()["n"]
                cur.execute("SELECT COUNT(*) AS n FROM stock_items WHERE status='available'")
                k["stock"] = cur.fetchone()["n"]
                cur.execute(f"SELECT COUNT(*) AS n FROM customer_accounts a WHERE {where}", params)
                total = cur.fetchone()["n"]
                pages = max(1, -(-total // 25))
                pg = min(pg, pages)
                cur.execute(f"""
                    SELECT a.id, a.full_name, a.email, a.is_active, a.price_group_id,
                           COALESCE(MAX(w.balance) FILTER (WHERE w.currency='DZD'),0) AS dzd,
                           COALESCE(MAX(w.balance) FILTER (WHERE w.currency='USD'),0) AS usd,
                           (SELECT COUNT(*) FROM orders o WHERE o.customer_account_id=a.id) AS orders
                    FROM customer_accounts a LEFT JOIN customer_wallet_accounts w ON w.customer_account_id=a.id
                    WHERE {where} GROUP BY a.id ORDER BY a.id DESC LIMIT 25 OFFSET %s""",
                            params + [(pg - 1) * 25])
                clients = cur.fetchall()
                cur.execute("SELECT id, name FROM price_groups ORDER BY id")
                groups = cur.fetchall()
        finally:
            con.close()
        return apage("الزبائن والأرصدة", "clients", CLIENTS_BODY, "إدارة حسابات الزبائن وأرصدتهم ومجموعات أسعارهم",
                     k=k, clients=clients, groups=groups, q=q, pages=pages, pg=pg, nums=pages_list(pg, pages))

    @app.route("/admin/clients/<int:cid>/group", methods=["POST"])
    @admin_page
    def admin_client_group(cid):
        gid = request.form.get("group_id", "")
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("UPDATE customer_accounts SET price_group_id=%s WHERE id=%s",
                            (int(gid) if gid.isdigit() else None, cid))
            con.commit()
        finally:
            con.close()
        aflash("ok", "تم تحديث مجموعة الأسعار.")
        return back("/admin/clients")

    @app.route("/admin/clients/<int:cid>/active", methods=["POST"])
    @admin_page
    def admin_client_active(cid):
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("UPDATE customer_accounts SET is_active=NOT is_active WHERE id=%s", (cid,))
            con.commit()
        finally:
            con.close()
        aflash("ok", "تم تحديث حالة الحساب.")
        return back("/admin/clients")

    @app.route("/admin/clients/<int:cid>/credit", methods=["POST"])
    @admin_page
    def admin_client_credit(cid):
        currency = request.form.get("currency", "")
        note = request.form.get("note", "").strip()[:200]
        try:
            amount = money(request.form.get("amount", ""))
        except ValueError:
            amount = Decimal("0")
        if currency not in CURRENCIES or amount <= 0 or amount > Decimal("1000000") or not note:
            aflash("err", "تحقق من المبلغ والعملة والسبب.")
            return back("/admin/clients")
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("SELECT 1 FROM customer_accounts WHERE id=%s", (cid,))
                if not cur.fetchone():
                    aflash("err", "الزبون غير موجود.")
                    return back("/admin/clients")
                cur.execute("""INSERT INTO customer_wallet_accounts(customer_account_id, currency, balance)
                               VALUES (%s,%s,0) ON CONFLICT (customer_account_id, currency) DO NOTHING""", (cid, currency))
                cur.execute("""SELECT id FROM customer_wallet_accounts WHERE customer_account_id=%s AND currency=%s
                               FOR UPDATE""", (cid, currency))
                wid = cur.fetchone()["id"]
                cur.execute("UPDATE customer_wallet_accounts SET balance=balance+%s, updated_at=CURRENT_TIMESTAMP WHERE id=%s",
                            (amount, wid))
                cur.execute("""INSERT INTO customer_wallet_transactions(wallet_account_id, transaction_type, amount,
                                                                        reference, description)
                               VALUES (%s,'تسوية',%s,%s,%s)""",
                            (wid, amount, "admin-credit:" + uuid.uuid4().hex, f"إضافة من الإدارة: {note}"))
                log_event(cur, cid, f"إضافة رصيد من الإدارة ({amount} {currency})")
            con.commit()
        finally:
            con.close()
        aflash("ok", f"تمت إضافة {gds_bot.fmt_amount(amount)} {currency}.")
        return back("/admin/clients")

    @app.route("/admin/orders/<int:order_id>/refund", methods=["POST"])
    @admin_page
    def admin_order_refund(order_id):
        ok, message = refund_order(order_id)
        aflash("ok" if ok else "err", message)
        return back("/admin/orders")

    # ---- المخزون ----

    INVENTORY_BODY = """
<div class="panel"><form class="filters" method="get"><input type="search" name="q" value="{{ q }}" placeholder="بحث باسم المنتج أو SKU">
<select name="mode"><option value="">كل المنتجات</option><option value="auto" {{ 'selected' if mode=='auto' }}>التسليم التلقائي فقط</option></select>
<button class="gold" type="submit">تصفية</button></form>
<div class="tw"><table><thead><tr><th>#</th><th>المنتج</th><th>التسليم</th><th>متاح</th><th>مباع</th><th></th></tr></thead><tbody>
{% for p in products %}<tr><td>{{ p.id }}</td><td><b>{{ p.name }}</b><br><span class="muted">{{ p.sku or '' }}</span></td>
<td><span class="pill {{ 'good' if p.fulfillment=='stock' else '' }}">{{ 'تلقائي من المخزون' if p.fulfillment=='stock' else 'يدوي' }}</span></td>
<td>{% if p.avail<=threshold and p.fulfillment=='stock' %}<span class="pill bad">{{ p.avail }}</span>{% else %}{{ p.avail }}{% endif %}</td><td>{{ p.sold }}</td>
<td><a class="btn sm ghost" href="/admin/inventory/{{ p.id }}">إدارة المخزون</a></td></tr>
{% else %}<tr><td colspan="6" style="text-align:center;padding:24px;color:#7c8798">لا منتجات.</td></tr>{% endfor %}</tbody></table></div>
{% if pages > 1 %}<div class="pg">{% for n in nums %}{% if n==pg %}<span>{{ n }}</span>{% else %}<a href="?q={{ q|urlencode }}&mode={{ mode }}&page={{ n }}">{{ n }}</a>{% endif %}{% endfor %}</div>{% endif %}</div>"""

    @app.route("/admin/inventory")
    @admin_page
    def admin_inventory():
        q = request.args.get("q", "").strip()[:80]
        mode = request.args.get("mode", "")
        pg = safe_int(request.args.get("page"))
        where, params = ["TRUE"], []
        if q:
            where.append("(p.name ILIKE %s OR p.sku ILIKE %s)")
            params += [gds_bot.like_pattern(q)] * 2
        if mode == "auto":
            where.append("p.fulfillment='stock'")
        clause = " AND ".join(where)
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute(f"SELECT COUNT(*) AS n FROM products p WHERE {clause}", params)
                total = cur.fetchone()["n"]
                pages = max(1, -(-total // 25))
                pg = min(pg, pages)
                cur.execute(f"""
                    SELECT p.id, p.name, p.sku, p.fulfillment,
                           COUNT(s.id) FILTER (WHERE s.status='available') AS avail,
                           COUNT(s.id) FILTER (WHERE s.status='sold') AS sold
                    FROM products p LEFT JOIN stock_items s ON s.product_id=p.id
                    WHERE {clause} GROUP BY p.id
                    ORDER BY (p.fulfillment='stock') DESC, p.id LIMIT 25 OFFSET %s""", params + [(pg - 1) * 25])
                products = cur.fetchall()
        finally:
            con.close()
        threshold = gds_bot.to_int(gds_bot.get_settings().get("low_stock_threshold", "3"), 3)
        return apage("المخزون", "inventory", INVENTORY_BODY, "أكواد التسليم التلقائي لكل منتج",
                     products=products, q=q, mode=mode, pages=pages, pg=pg, nums=pages_list(pg, pages),
                     threshold=threshold)

    ITEM_BODY = """
<div class="panel"><h3>{{ p.name }}</h3>
<form class="inline" method="post" action="/admin/inventory/{{ p.id }}/mode">""" + CSRF + """
<span class="pill {{ 'good' if p.fulfillment=='stock' else '' }}">{{ 'تسليم تلقائي من المخزون' if p.fulfillment=='stock' else 'تسليم يدوي' }}</span>
<button class="sm ghost" type="submit">{{ 'تحويل إلى يدوي' if p.fulfillment=='stock' else 'تفعيل التسليم التلقائي' }}</button></form>
<p class="muted">عند التسليم التلقائي يُسلَّم الكود فوراً للزبون بعد الشراء من رصيده، وإذا نفد المخزون يُمنع الشراء.</p></div>
<div class="panel"><h3>إضافة أكواد (كود في كل سطر)</h3>
<form method="post" action="/admin/inventory/{{ p.id }}/add">""" + CSRF + """<textarea name="codes" rows="6" placeholder="CODE-1&#10;CODE-2" required></textarea>
<p><button class="gold" type="submit">＋ إضافة للمخزون</button> <a class="btn ghost" href="/admin/inventory">رجوع</a></p></form></div>
<div class="panel"><h3>آخر العناصر (متاح {{ avail }} · مباع {{ sold }})</h3><div class="tw"><table><thead><tr><th>#</th><th>الكود</th><th>الحالة</th><th>الطلب</th><th>أُضيف</th><th></th></tr></thead><tbody>
{% for s in items %}<tr><td>{{ s.id }}</td><td class="muted">{{ s.masked }}</td><td><span class="pill {{ 'good' if s.status=='available' else ('bad' if s.status=='void' else '') }}">{{ {'available':'متاح','sold':'مباع','void':'ملغى'}[s.status] }}</span></td>
<td>{% if s.order_id %}#{{ s.order_id }}{% else %}—{% endif %}</td><td>{{ s.created_at|gdsdt }}</td>
<td>{% if s.status=='available' %}<form class="inline" method="post" action="/admin/inventory/item/{{ s.id }}/void">""" + CSRF + """<input type="hidden" name="pid" value="{{ p.id }}"><button class="sm bad" type="submit">إلغاء</button></form>{% endif %}</td></tr>
{% else %}<tr><td colspan="6" style="text-align:center;padding:20px;color:#7c8798">لا عناصر.</td></tr>{% endfor %}</tbody></table></div></div>"""

    def mask(code):
        return code[:2] + "•••" + code[-2:] if len(code) > 6 else "•••"

    @app.route("/admin/inventory/<int:pid>")
    @admin_page
    def admin_inventory_item(pid):
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("SELECT id, name, fulfillment FROM products WHERE id=%s", (pid,))
                p = cur.fetchone()
                if not p:
                    aflash("err", "المنتج غير موجود.")
                    return redirect("/admin/inventory")
                cur.execute("""SELECT COUNT(*) FILTER (WHERE status='available') AS a,
                                      COUNT(*) FILTER (WHERE status='sold') AS s FROM stock_items WHERE product_id=%s""", (pid,))
                c = cur.fetchone()
                cur.execute("""SELECT id, code, status, order_id, created_at FROM stock_items
                               WHERE product_id=%s ORDER BY id DESC LIMIT 50""", (pid,))
                items = cur.fetchall()
        finally:
            con.close()
        for s in items:
            s["masked"] = mask(s["code"])
            del s["code"]
        return apage("مخزون: " + p["name"], "inventory", ITEM_BODY, "", p=p, items=items, avail=c["a"], sold=c["s"])

    @app.route("/admin/inventory/<int:pid>/add", methods=["POST"])
    @admin_page
    def admin_inventory_add(pid):
        seen, codes = set(), []
        for line in request.form.get("codes", "").splitlines():
            code = line.strip()[:500]
            if code and code not in seen:
                seen.add(code)
                codes.append(code)
        codes = codes[:2000]
        if not codes:
            aflash("err", "لم يتم إدخال أي كود.")
            return redirect(f"/admin/inventory/{pid}")
        added = 0
        con = db()
        try:
            with con.cursor() as cur:
                for code in codes:
                    cur.execute("""INSERT INTO stock_items(product_id, code) VALUES (%s,%s)
                                   ON CONFLICT (product_id, code) DO NOTHING""", (pid, code))
                    added += cur.rowcount
            con.commit()
        finally:
            con.close()
        aflash("ok", f"أُضيف {added} كود" + (f" · تم تجاهل {len(codes) - added} مكرر" if added < len(codes) else ""))
        return redirect(f"/admin/inventory/{pid}")

    @app.route("/admin/inventory/<int:pid>/mode", methods=["POST"])
    @admin_page
    def admin_inventory_mode(pid):
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("""UPDATE products SET fulfillment=CASE WHEN fulfillment='stock' THEN 'manual' ELSE 'stock' END
                               WHERE id=%s""", (pid,))
            con.commit()
        finally:
            con.close()
        aflash("ok", "تم تغيير نمط التسليم.")
        return redirect(f"/admin/inventory/{pid}")

    @app.route("/admin/inventory/item/<int:item_id>/void", methods=["POST"])
    @admin_page
    def admin_inventory_void(item_id):
        pid = request.form.get("pid", "")
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("UPDATE stock_items SET status='void' WHERE id=%s AND status='available'", (item_id,))
            con.commit()
        finally:
            con.close()
        return redirect(f"/admin/inventory/{pid}" if pid.isdigit() else "/admin/inventory")

    # ---- مجموعات الأسعار ----

    GROUPS_BODY = """
<div class="grid2">
<div class="panel"><h3>المجموعات</h3><div class="tw"><table style="min-width:0"><thead><tr><th>الاسم</th><th>الخصم %</th><th>الزبائن</th><th></th></tr></thead><tbody>
{% for g in groups %}<tr><td><b>{{ g.name }}</b></td><td><form class="inline" method="post" action="/admin/price-groups/{{ g.id }}/update">""" + CSRF + """<input name="discount" value="{{ g.discount_percent }}" style="width:70px" inputmode="decimal"><button class="sm ghost" type="submit">حفظ</button></form></td>
<td>{{ g.clients }}</td><td><a class="btn sm ghost" href="/admin/price-groups?group={{ g.id }}">أسعار خاصة</a>
{% if g.name!='عادي' %}<form class="inline" method="post" action="/admin/price-groups/{{ g.id }}/delete">""" + CSRF + """<button class="sm bad" type="submit" onclick="return confirm('حذف المجموعة؟ سيعود زبائنها للسعر العادي.')">حذف</button></form>{% endif %}</td></tr>{% endfor %}</tbody></table></div>
<form method="post" action="/admin/price-groups/create" class="filters" style="margin-top:12px">""" + CSRF + """<input name="name" placeholder="اسم المجموعة (VIP)" required maxlength="60"><input name="discount" placeholder="خصم %" inputmode="decimal" style="width:90px"><button class="gold" type="submit">＋ إنشاء</button></form>
<p class="muted">الخصم % يُطبَّق على سعر البيع الأساسي لكل الخدمات. السعر الخاص لمنتج معيّن يتقدّم على الخصم.</p></div>
{% if sel %}<div class="panel"><h3>أسعار خاصة — {{ sel.name }}</h3>
<form method="post" action="/admin/price-groups/{{ sel.id }}/override" class="filters">""" + CSRF + """<input name="product_id" placeholder="رقم المنتج" inputmode="numeric" style="width:110px" required><input name="price" placeholder="السعر" inputmode="decimal" style="width:110px" required><button class="gold" type="submit">حفظ</button></form>
<div class="tw"><table style="min-width:0"><thead><tr><th>المنتج</th><th>السعر الأساسي</th><th>سعر المجموعة</th><th></th></tr></thead><tbody>
{% for o in overrides %}<tr><td>#{{ o.product_id }} {{ o.name }}</td><td>{{ o.base }} {{ o.currency }}</td><td><b>{{ o.price|gdsmoney }}</b></td>
<td><form class="inline" method="post" action="/admin/price-groups/{{ sel.id }}/override/{{ o.product_id }}/delete">""" + CSRF + """<button class="sm bad" type="submit">حذف</button></form></td></tr>
{% else %}<tr><td colspan="4" style="text-align:center;padding:18px;color:#7c8798">لا أسعار خاصة.</td></tr>{% endfor %}</tbody></table></div></div>{% endif %}
</div>"""

    @app.route("/admin/price-groups")
    @admin_page
    def admin_price_groups():
        sel_id = request.args.get("group", "")
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("""SELECT g.id, g.name, g.discount_percent,
                               (SELECT COUNT(*) FROM customer_accounts a WHERE a.price_group_id=g.id) AS clients
                               FROM price_groups g ORDER BY g.id""")
                groups = cur.fetchall()
                sel = next((g for g in groups if str(g["id"]) == sel_id), None)
                overrides = []
                if sel:
                    cur.execute("""SELECT o.product_id, o.price, p.name, p.price AS base, p.currency
                                   FROM group_product_prices o JOIN products p ON p.id=o.product_id
                                   WHERE o.group_id=%s ORDER BY o.product_id""", (sel["id"],))
                    overrides = cur.fetchall()
        finally:
            con.close()
        return apage("مجموعات الأسعار", "groups", GROUPS_BODY, "أسعار مختلفة حسب فئة الزبون (VIP، جملة...)",
                     groups=groups, sel=sel, overrides=overrides)

    def parse_percent(value):
        try:
            d = Decimal(str(value).replace(",", ".").strip() or "0")
        except Exception:
            return None
        return d.quantize(CENT) if 0 <= d <= 100 else None

    @app.route("/admin/price-groups/create", methods=["POST"])
    @admin_page
    def admin_group_create():
        name = request.form.get("name", "").strip()[:60]
        pct = parse_percent(request.form.get("discount", "0"))
        if not name or pct is None:
            aflash("err", "تحقق من الاسم ونسبة الخصم (0–100).")
            return redirect("/admin/price-groups")
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("""INSERT INTO price_groups(name, discount_percent) VALUES (%s,%s)
                               ON CONFLICT (name) DO NOTHING""", (name, pct))
                created = cur.rowcount
            con.commit()
        finally:
            con.close()
        aflash("ok" if created else "err", "تم إنشاء المجموعة." if created else "الاسم مستخدم.")
        return redirect("/admin/price-groups")

    @app.route("/admin/price-groups/<int:gid>/update", methods=["POST"])
    @admin_page
    def admin_group_update(gid):
        pct = parse_percent(request.form.get("discount", ""))
        if pct is None:
            aflash("err", "نسبة الخصم يجب أن تكون بين 0 و100.")
            return redirect("/admin/price-groups")
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("UPDATE price_groups SET discount_percent=%s WHERE id=%s", (pct, gid))
            con.commit()
        finally:
            con.close()
        aflash("ok", "تم حفظ الخصم.")
        return redirect("/admin/price-groups")

    @app.route("/admin/price-groups/<int:gid>/delete", methods=["POST"])
    @admin_page
    def admin_group_delete(gid):
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("DELETE FROM price_groups WHERE id=%s AND name<>'عادي'", (gid,))
            con.commit()
        finally:
            con.close()
        aflash("ok", "تم حذف المجموعة.")
        return redirect("/admin/price-groups")

    @app.route("/admin/price-groups/<int:gid>/override", methods=["POST"])
    @admin_page
    def admin_group_override(gid):
        pid = request.form.get("product_id", "")
        try:
            price = money(request.form.get("price", ""))
        except ValueError:
            price = Decimal("0")
        if not pid.isdigit() or price <= 0:
            aflash("err", "تحقق من رقم المنتج والسعر.")
            return redirect(f"/admin/price-groups?group={gid}")
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("SELECT 1 FROM products WHERE id=%s", (int(pid),))
                if not cur.fetchone():
                    aflash("err", "المنتج غير موجود.")
                    return redirect(f"/admin/price-groups?group={gid}")
                cur.execute("""INSERT INTO group_product_prices(group_id, product_id, price) VALUES (%s,%s,%s)
                               ON CONFLICT (group_id, product_id) DO UPDATE SET price=EXCLUDED.price""",
                            (gid, int(pid), price))
            con.commit()
        finally:
            con.close()
        aflash("ok", "تم حفظ السعر الخاص.")
        return redirect(f"/admin/price-groups?group={gid}")

    @app.route("/admin/price-groups/<int:gid>/override/<int:pid>/delete", methods=["POST"])
    @admin_page
    def admin_group_override_delete(gid, pid):
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("DELETE FROM group_product_prices WHERE group_id=%s AND product_id=%s", (gid, pid))
            con.commit()
        finally:
            con.close()
        return redirect(f"/admin/price-groups?group={gid}")

    # ---- متجر التطبيقات ----

    APPS_ADMIN_BODY = """
<div class="grid2">
<div class="panel"><h3>{{ 'تعديل تطبيق' if e else 'إضافة تطبيق' }}</h3>
<form method="post" action="/admin/apps/save">""" + CSRF + """<input type="hidden" name="id" value="{{ e.id if e else '' }}">
<div class="fgrid"><label>الاسم *<input name="name" value="{{ e.name if e else '' }}" required maxlength="120"></label>
<label>المنصة<select name="platform">{% for p in ['Android','iOS','Windows','Smart TV','Other'] %}<option {{ 'selected' if e and e.platform==p }}>{{ p }}</option>{% endfor %}</select></label>
<label>كود التطبيق<input name="code" value="{{ (e.code or '') if e else '' }}" maxlength="80"></label>
<label>رابط التحميل (https) *<input name="download_url" value="{{ e.download_url if e else '' }}" required maxlength="1000"></label>
<label class="full">رابط الشعار (https)<input name="logo_url" value="{{ (e.logo_url or '') if e else '' }}" maxlength="1000"></label>
<label style="display:flex;gap:8px;align-items:center"><input type="checkbox" name="active" value="1" style="width:auto" {{ 'checked' if (not e) or e.active }}> منشور</label></div>
<p><button class="gold" type="submit">💾 حفظ</button> {% if e %}<a class="btn ghost" href="/admin/apps">إلغاء</a>{% endif %}</p></form></div>
<div class="panel"><h3>التطبيقات ({{ apps|length }}) · إجمالي التحميلات {{ total_dl }}</h3><div class="tw"><table style="min-width:0"><thead><tr><th>الاسم</th><th>المنصة</th><th>تحميلات</th><th></th></tr></thead><tbody>
{% for a in apps %}<tr><td><b>{{ a.name }}</b>{% if not a.active %} <span class="pill">مخفي</span>{% endif %}</td><td>{{ a.platform }}</td><td>{{ a.downloads }}</td>
<td><a class="btn sm ghost" href="/admin/apps?edit={{ a.id }}">تعديل</a>
<form class="inline" method="post" action="/admin/apps/{{ a.id }}/delete">""" + CSRF + """<button class="sm bad" type="submit" onclick="return confirm('حذف التطبيق؟')">حذف</button></form></td></tr>
{% else %}<tr><td colspan="4" style="text-align:center;padding:18px;color:#7c8798">لا تطبيقات.</td></tr>{% endfor %}</tbody></table></div></div></div>"""

    @app.route("/admin/apps")
    @admin_page
    def admin_apps():
        edit_id = request.args.get("edit", "")
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("SELECT * FROM app_catalog ORDER BY name")
                apps = cur.fetchall()
        finally:
            con.close()
        e = next((a for a in apps if str(a["id"]) == edit_id), None)
        return apage("متجر التطبيقات", "apps", APPS_ADMIN_BODY, "التطبيقات المرافقة لخدماتك",
                     apps=apps, e=e, total_dl=sum(a["downloads"] for a in apps))

    @app.route("/admin/apps/save", methods=["POST"])
    @admin_page
    def admin_apps_save():
        f = request.form
        name = f.get("name", "").strip()[:120]
        url = f.get("download_url", "").strip()[:1000]
        logo = f.get("logo_url", "").strip()[:1000]
        if not name or not url.startswith("https://") or (logo and not logo.startswith("https://")):
            aflash("err", "تحقق من الاسم، وأن الروابط تبدأ بـ https://")
            return redirect("/admin/apps")
        platform = f.get("platform", "Other")
        platform = platform if platform in ("Android", "iOS", "Windows", "Smart TV", "Other") else "Other"
        values = (name, platform, f.get("code", "").strip()[:80] or None, url, logo or None, f.get("active") == "1")
        con = db()
        try:
            with con.cursor() as cur:
                if f.get("id", "").isdigit():
                    cur.execute("""UPDATE app_catalog SET name=%s, platform=%s, code=%s, download_url=%s, logo_url=%s,
                                   active=%s WHERE id=%s""", values + (int(f["id"]),))
                else:
                    cur.execute("""INSERT INTO app_catalog(name, platform, code, download_url, logo_url, active)
                                   VALUES (%s,%s,%s,%s,%s,%s)""", values)
            con.commit()
        finally:
            con.close()
        aflash("ok", "تم حفظ التطبيق.")
        return redirect("/admin/apps")

    @app.route("/admin/apps/<int:app_id>/delete", methods=["POST"])
    @admin_page
    def admin_apps_delete(app_id):
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("DELETE FROM app_catalog WHERE id=%s", (app_id,))
            con.commit()
        finally:
            con.close()
        aflash("ok", "تم حذف التطبيق.")
        return redirect("/admin/apps")
