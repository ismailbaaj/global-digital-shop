import os
import time
import secrets
import logging
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from datetime import date, datetime, timedelta
from functools import wraps
import jwt
from authlib.integrations.flask_client import OAuth

import psycopg2
import requests

from flask import (
    Flask, request, jsonify, session, redirect,
    render_template_string, abort
)
from psycopg2.extras import RealDictCursor
from werkzeug.security import generate_password_hash, check_password_hash


# =====================================================
# CONFIGURATION
# =====================================================

logging.basicConfig(level=logging.INFO)

app = Flask(__name__)

SECRET_KEY = os.getenv("SECRET_KEY")
if not SECRET_KEY:
    raise RuntimeError(
        "SECRET_KEY is missing. Configure a permanent SECRET_KEY in Render."
    )

app.secret_key = SECRET_KEY

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE", "true").lower() == "true",
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
    MAX_CONTENT_LENGTH=2 * 1024 * 1024,
)

# OAuth sign-in (providers remain hidden until their credentials are configured).
OAUTH_BASE_URL = os.getenv("OAUTH_REDIRECT_BASE_URL", "https://global-digital-shop.onrender.com").rstrip("/")
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
APPLE_CLIENT_ID = os.getenv("APPLE_CLIENT_ID", "").strip()
APPLE_TEAM_ID = os.getenv("APPLE_TEAM_ID", "").strip()
APPLE_KEY_ID = os.getenv("APPLE_KEY_ID", "").strip()
APPLE_PRIVATE_KEY = os.getenv("APPLE_PRIVATE_KEY", "").replace("\\n", "\n").strip()
oauth = OAuth(app)
if GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET:
    oauth.register(
        name="google",
        client_id=GOOGLE_CLIENT_ID,
        client_secret=GOOGLE_CLIENT_SECRET,
        server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
        client_kwargs={"scope": "openid email profile"},
    )
if APPLE_CLIENT_ID and APPLE_TEAM_ID and APPLE_KEY_ID and APPLE_PRIVATE_KEY:
    try:
        _apple_now = int(time.time())
        _apple_client_secret = jwt.encode(
            {"iss": APPLE_TEAM_ID, "iat": _apple_now, "exp": _apple_now + 60 * 60 * 24 * 150,
             "aud": "https://appleid.apple.com", "sub": APPLE_CLIENT_ID},
            APPLE_PRIVATE_KEY, algorithm="ES256", headers={"kid": APPLE_KEY_ID}
        )
        oauth.register(
            name="apple", client_id=APPLE_CLIENT_ID, client_secret=_apple_client_secret,
            server_metadata_url="https://appleid.apple.com/.well-known/openid-configuration",
            client_kwargs={"scope": "openid email"},
        )
    except Exception:
        app.logger.exception("Apple Sign-In configuration is invalid; Apple button disabled")

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_CHAT_ID = str(os.getenv("ADMIN_CHAT_ID", ""))
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")
DATABASE_URL = os.getenv("DATABASE_URL", "")
CRON_SECRET = os.getenv("CRON_SECRET", "")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")

GDS_CATALOG_SEED = [('GDS-AI-001', 'الذكاء الاصطناعي', 'ChatGPT Plus', 'اشتراك'), ('GDS-AI-002', 'الذكاء الاصطناعي', 'ChatGPT Business', 'اشتراك أعمال'), ('GDS-AI-003', 'الذكاء الاصطناعي', 'Claude Pro', 'اشتراك'), ('GDS-AI-004', 'الذكاء الاصطناعي', 'Google AI Pro', 'اشتراك'), ('GDS-AI-005', 'الذكاء الاصطناعي', 'Microsoft Copilot', 'اشتراك/خدمة'), ('GDS-AI-006', 'الذكاء الاصطناعي', 'Perplexity Pro', 'اشتراك'), ('GDS-AI-007', 'الذكاء الاصطناعي', 'Midjourney', 'اشتراك'), ('GDS-AI-008', 'الذكاء الاصطناعي', 'Runway AI', 'اشتراك/رصيد'), ('GDS-AI-009', 'الذكاء الاصطناعي', 'ElevenLabs', 'اشتراك/رصيد'), ('GDS-AI-010', 'الذكاء الاصطناعي', 'Leonardo AI', 'اشتراك/رصيد'), ('GDS-AI-011', 'الذكاء الاصطناعي', 'Gamma', 'اشتراك'), ('GDS-AI-012', 'الذكاء الاصطناعي', 'AI API Credits', 'رصيد استخدام'), ('GDS-AI-013', 'الذكاء الاصطناعي', 'تحويل النص إلى صوت', 'خدمة رقمية'), ('GDS-AI-014', 'الذكاء الاصطناعي', 'توليد الصور بالذكاء الاصطناعي', 'خدمة رقمية'), ('GDS-DES-015', 'التصميم والمونتاج', 'Canva Pro', 'اشتراك'), ('GDS-DES-016', 'التصميم والمونتاج', 'Adobe Creative Cloud', 'اشتراك'), ('GDS-DES-017', 'التصميم والمونتاج', 'Adobe Photoshop', 'اشتراك/ترخيص'), ('GDS-DES-018', 'التصميم والمونتاج', 'Adobe Illustrator', 'اشتراك/ترخيص'), ('GDS-DES-019', 'التصميم والمونتاج', 'Adobe Premiere Pro', 'اشتراك/ترخيص'), ('GDS-DES-020', 'التصميم والمونتاج', 'CapCut Pro', 'اشتراك'), ('GDS-DES-021', 'التصميم والمونتاج', 'Filmora', 'ترخيص'), ('GDS-DES-022', 'التصميم والمونتاج', 'Envato Elements', 'اشتراك'), ('GDS-DES-023', 'التصميم والمونتاج', 'Freepik Premium', 'اشتراك'), ('GDS-DES-024', 'التصميم والمونتاج', 'Motion Array', 'اشتراك'), ('GDS-DES-025', 'التصميم والمونتاج', 'Shutterstock', 'رصيد/ترخيص'), ('GDS-DES-026', 'التصميم والمونتاج', 'قوالب Canva أصلية', 'منتج رقمي'), ('GDS-DES-027', 'التصميم والمونتاج', 'قوالب مونتاج أصلية', 'منتج رقمي'), ('GDS-DES-028', 'التصميم والمونتاج', 'ملفات تصميم جاهزة', 'منتج رقمي'), ('GDS-WEB-029', 'المواقع والاستضافة', 'استضافة مواقع', 'خدمة/اشتراك'), ('GDS-WEB-030', 'المواقع والاستضافة', 'تسجيل النطاقات', 'خدمة'), ('GDS-WEB-031', 'المواقع والاستضافة', 'SSL Certificate', 'ترخيص/خدمة'), ('GDS-WEB-032', 'المواقع والاستضافة', 'VPS Hosting', 'اشتراك'), ('GDS-WEB-033', 'المواقع والاستضافة', 'Cloud Hosting', 'اشتراك'), ('GDS-WEB-034', 'المواقع والاستضافة', 'WordPress Hosting', 'اشتراك'), ('GDS-WEB-035', 'المواقع والاستضافة', 'قوالب WordPress', 'ترخيص'), ('GDS-WEB-036', 'المواقع والاستضافة', 'إضافات WordPress', 'ترخيص'), ('GDS-WEB-037', 'المواقع والاستضافة', 'إنشاء موقع إلكتروني', 'خدمة'), ('GDS-WEB-038', 'المواقع والاستضافة', 'تصميم متجر إلكتروني', 'خدمة'), ('GDS-WEB-039', 'المواقع والاستضافة', 'إعداد البريد الاحترافي', 'خدمة'), ('GDS-WEB-040', 'المواقع والاستضافة', 'صيانة المواقع', 'خدمة'), ('GDS-MAR-041', 'التسويق الإلكتروني', 'إعداد حملات إعلانية', 'خدمة'), ('GDS-MAR-042', 'التسويق الإلكتروني', 'تصميم إعلانات', 'خدمة'), ('GDS-MAR-043', 'التسويق الإلكتروني', 'إدارة صفحات التواصل', 'خدمة'), ('GDS-MAR-044', 'التسويق الإلكتروني', 'تصميم منشورات', 'خدمة'), ('GDS-MAR-045', 'التسويق الإلكتروني', 'كتابة محتوى تسويقي', 'خدمة'), ('GDS-MAR-046', 'التسويق الإلكتروني', 'SEO Optimization', 'خدمة'), ('GDS-MAR-047', 'التسويق الإلكتروني', 'Email Marketing', 'خدمة'), ('GDS-MAR-048', 'التسويق الإلكتروني', 'أدوات تحليل المواقع', 'اشتراك/خدمة'), ('GDS-MAR-049', 'التسويق الإلكتروني', 'قوالب إعلانات أصلية', 'منتج رقمي'), ('GDS-MAR-050', 'التسويق الإلكتروني', 'إعداد Google Ads', 'خدمة'), ('GDS-MAR-051', 'التسويق الإلكتروني', 'إعداد Meta Ads', 'خدمة'), ('GDS-EDU-052', 'التعليم والعمل الحر', 'دورات البرمجة', 'دورة رقمية'), ('GDS-EDU-053', 'التعليم والعمل الحر', 'دورات التصميم', 'دورة رقمية'), ('GDS-EDU-054', 'التعليم والعمل الحر', 'دورات التسويق', 'دورة رقمية'), ('GDS-EDU-055', 'التعليم والعمل الحر', 'دورات الذكاء الاصطناعي', 'دورة رقمية'), ('GDS-EDU-056', 'التعليم والعمل الحر', 'دورات اللغة الإنجليزية', 'دورة رقمية'), ('GDS-EDU-057', 'التعليم والعمل الحر', 'قوالب CV احترافية', 'منتج رقمي'), ('GDS-EDU-058', 'التعليم والعمل الحر', 'قوالب Portfolio', 'منتج رقمي'), ('GDS-EDU-059', 'التعليم والعمل الحر', 'قوالب Excel', 'منتج رقمي'), ('GDS-EDU-060', 'التعليم والعمل الحر', 'كتب إلكترونية مرخصة', 'منتج رقمي'), ('GDS-EDU-061', 'التعليم والعمل الحر', 'إعداد السيرة الذاتية', 'خدمة'), ('GDS-EDU-062', 'التعليم والعمل الحر', 'الترجمة', 'خدمة'), ('GDS-ENT-063', 'الترفيه والاشتراكات', 'Spotify Premium', 'اشتراك'), ('GDS-ENT-064', 'الترفيه والاشتراكات', 'YouTube Premium', 'اشتراك'), ('GDS-ENT-065', 'الترفيه والاشتراكات', 'Netflix', 'اشتراك/بطاقة'), ('GDS-ENT-066', 'الترفيه والاشتراكات', 'Disney+', 'اشتراك/بطاقة'), ('GDS-ENT-067', 'الترفيه والاشتراكات', 'Crunchyroll', 'اشتراك'), ('GDS-ENT-068', 'الترفيه والاشتراكات', 'Apple Music', 'اشتراك/بطاقة'), ('GDS-ENT-069', 'الترفيه والاشتراكات', 'Amazon Prime Video', 'اشتراك/بطاقة'), ('GDS-ENT-070', 'الترفيه والاشتراكات', 'خدمات الكتب الصوتية', 'اشتراك/بطاقة'), ('GDS-GAM-071', 'البطاقات وشحن الألعاب', 'Steam Gift Card', 'بطاقة رقمية'), ('GDS-GAM-072', 'البطاقات وشحن الألعاب', 'PlayStation Store', 'بطاقة رقمية'), ('GDS-GAM-073', 'البطاقات وشحن الألعاب', 'Xbox Gift Card', 'بطاقة رقمية'), ('GDS-GAM-074', 'البطاقات وشحن الألعاب', 'Nintendo eShop', 'بطاقة رقمية'), ('GDS-GAM-075', 'البطاقات وشحن الألعاب', 'Google Play', 'بطاقة رقمية'), ('GDS-GAM-076', 'البطاقات وشحن الألعاب', 'Apple Gift Card', 'بطاقة رقمية'), ('GDS-GAM-077', 'البطاقات وشحن الألعاب', 'PUBG Mobile UC', 'شحن لعبة'), ('GDS-GAM-078', 'البطاقات وشحن الألعاب', 'Free Fire Diamonds', 'شحن لعبة'), ('GDS-GAM-079', 'البطاقات وشحن الألعاب', 'Mobile Legends Diamonds', 'شحن لعبة'), ('GDS-GAM-080', 'البطاقات وشحن الألعاب', 'Roblox Gift Card', 'بطاقة رقمية'), ('GDS-GAM-081', 'البطاقات وشحن الألعاب', 'Valorant Points', 'شحن لعبة'), ('GDS-GAM-082', 'البطاقات وشحن الألعاب', 'EA FC Points', 'شحن لعبة'), ('GDS-BUS-083', 'أدوات الأعمال والإنتاجية', 'Microsoft 365', 'اشتراك'), ('GDS-BUS-084', 'أدوات الأعمال والإنتاجية', 'Google Workspace', 'اشتراك أعمال'), ('GDS-BUS-085', 'أدوات الأعمال والإنتاجية', 'Notion', 'اشتراك'), ('GDS-BUS-086', 'أدوات الأعمال والإنتاجية', 'Trello', 'اشتراك'), ('GDS-BUS-087', 'أدوات الأعمال والإنتاجية', 'Monday.com', 'اشتراك'), ('GDS-BUS-088', 'أدوات الأعمال والإنتاجية', 'Zoom Pro', 'اشتراك'), ('GDS-BUS-089', 'أدوات الأعمال والإنتاجية', 'Dropbox', 'اشتراك'), ('GDS-BUS-090', 'أدوات الأعمال والإنتاجية', 'Grammarly', 'اشتراك'), ('GDS-BUS-091', 'أدوات الأعمال والإنتاجية', 'إدارة البريد الإلكتروني', 'خدمة'), ('GDS-BUS-092', 'أدوات الأعمال والإنتاجية', 'قوالب إدارة المشاريع', 'منتج رقمي'), ('GDS-BUS-093', 'أدوات الأعمال والإنتاجية', 'قوالب الفواتير', 'منتج رقمي'), ('GDS-BUS-094', 'أدوات الأعمال والإنتاجية', 'قوالب المحاسبة', 'منتج رقمي')]

CATEGORIES = [
    "الذكاء الاصطناعي",
    "التصميم والمونتاج",
    "المواقع والاستضافة",
    "التسويق الإلكتروني",
    "التعليم والعمل الحر",
    "الترفيه والاشتراكات",
    "البطاقات وشحن الألعاب",
    "أدوات الأعمال والإنتاجية",
    "المونتاج",
    "الاشتراكات الرقمية",
    "خدمات التصميم",
    "شحن الألعاب والبطاقات",
    "خدمات الذكاء الاصطناعي",
    "الاستضافة والنطاقات",
    "الإعلانات والتسويق",
    "الدورات والتعليم",
    "برامج وأدوات الأعمال"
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

PAYMENT_METHODS = ["PayPal", "BaridiMob"]
PAYMENT_CURRENCIES = {"PayPal": "USD", "BaridiMob": "DZD"}

MERCHANT_PAYMENT_PROVIDERS = ["PayPal", "BaridiMob"]
MERCHANT_CURRENCIES = ["DZD", "USD"]


# =====================================================
# DATABASE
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
                ALTER TABLE products ADD COLUMN IF NOT EXISTS currency TEXT NOT NULL DEFAULT 'DZD'
            """)
            cur.execute("""
                ALTER TABLE products ADD COLUMN IF NOT EXISTS description TEXT NOT NULL DEFAULT ''
            """)
            cur.execute("""
                ALTER TABLE products ADD COLUMN IF NOT EXISTS product_type TEXT NOT NULL DEFAULT 'digital'
            """)
            cur.execute("""
                ALTER TABLE products ADD COLUMN IF NOT EXISTS active BOOLEAN NOT NULL DEFAULT TRUE
            """)
            cur.execute("ALTER TABLE products ADD COLUMN IF NOT EXISTS image_url TEXT")
            # Commercial catalog metadata; additive migrations preserve existing rows.
            cur.execute("ALTER TABLE products ADD COLUMN IF NOT EXISTS sku TEXT")
            cur.execute("ALTER TABLE products ADD COLUMN IF NOT EXISTS purchase_cost_dzd TEXT")
            cur.execute("ALTER TABLE products ADD COLUMN IF NOT EXISTS purchase_cost_usd TEXT")
            cur.execute("ALTER TABLE products ADD COLUMN IF NOT EXISTS supplier_url TEXT")
            cur.execute("ALTER TABLE products ADD COLUMN IF NOT EXISTS availability_status TEXT NOT NULL DEFAULT 'قيد التحقق'")
            cur.execute("ALTER TABLE products ADD COLUMN IF NOT EXISTS listing_status TEXT NOT NULL DEFAULT 'مسودة - غير منشور'")
            cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS products_sku_unique_idx ON products(sku) WHERE sku IS NOT NULL")
            # Seed the 94 catalog entries once as unpublished drafts. No prices or suppliers are invented.
            for sku, category, name, product_type in GDS_CATALOG_SEED:
                cur.execute("""
                    INSERT INTO products(name,category,price,currency,description,product_type,active,sku,
                                         availability_status,listing_status)
                    VALUES(%s,%s,'0','DZD',%s,%s,FALSE,%s,'قيد التحقق','مسودة - غير منشور')
                    ON CONFLICT (sku) WHERE sku IS NOT NULL DO NOTHING
                """, (name, category,
                      'عنصر من الكتالوج التجاري لـ GDS. يلزم التحقق من المورد والتكلفة وسعر البيع وشروط إعادة البيع قبل النشر.',
                      product_type, sku))

            cur.execute("""
                CREATE TABLE IF NOT EXISTS telegram_cart_items (
                    chat_id TEXT NOT NULL,
                    product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
                    quantity INTEGER NOT NULL DEFAULT 1 CHECK(quantity BETWEEN 1 AND 20),
                    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(chat_id, product_id)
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

            cur.execute("""
                ALTER TABLE orders ADD COLUMN IF NOT EXISTS customer_name TEXT
            """)
            cur.execute("""
                ALTER TABLE orders ADD COLUMN IF NOT EXISTS customer_contact TEXT
            """)
            cur.execute("""
                ALTER TABLE orders ADD COLUMN IF NOT EXISTS customer_token TEXT
            """)
            cur.execute("""
                ALTER TABLE orders ADD COLUMN IF NOT EXISTS customer_payment_method TEXT
            """)
            cur.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS uq_orders_customer_token
                ON orders(customer_token) WHERE customer_token IS NOT NULL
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
                ALTER TABLE orders
                ADD COLUMN IF NOT EXISTS currency TEXT NOT NULL DEFAULT 'DZD'
            """)
            cur.execute("""
                ALTER TABLE orders
                ADD COLUMN IF NOT EXISTS verified_amount_paid NUMERIC(12,2) NOT NULL DEFAULT 0
            """)
            # Legacy amount_paid values were editable in the previous admin UI.
            # They remain in the database for audit/history, but are not trusted
            # for payment status or delivery until independently verified here.
            cur.execute("""
                UPDATE orders SET payment_status='غير مدفوع'
                WHERE verified_amount_paid=0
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
                ALTER TABLE payment_transactions
                ADD COLUMN IF NOT EXISTS currency TEXT NOT NULL DEFAULT 'DZD'
            """)
            cur.execute("""
                ALTER TABLE payment_transactions
                ADD COLUMN IF NOT EXISTS verified BOOLEAN NOT NULL DEFAULT FALSE
            """)
            cur.execute("""
                ALTER TABLE payment_transactions
                ADD COLUMN IF NOT EXISTS verified_at TIMESTAMP
            """)
            cur.execute("""
                ALTER TABLE payment_transactions
                ADD COLUMN IF NOT EXISTS verified_by TEXT
            """)

            # Merchant-only wallet ledger. This records funds held at external
            # providers; it does not create customer balances or issue e-money.
            cur.execute("""
                CREATE TABLE IF NOT EXISTS merchant_wallet_accounts (
                    id SERIAL PRIMARY KEY,
                    provider TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    account_label TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(provider, currency)
                )
            """)

            # Initialize the store's two selected external receiving accounts.
            # These are accounting buckets only; they do not hold customer balances.
            cur.execute("""
                INSERT INTO merchant_wallet_accounts(provider,currency,account_label)
                VALUES ('PayPal','USD','PayPal الشخصي للمتجر'),
                       ('BaridiMob','DZD','BaridiMob للمتجر')
                ON CONFLICT(provider,currency) DO NOTHING
            """)

            cur.execute("""
                CREATE TABLE IF NOT EXISTS merchant_wallet_transactions (
                    id BIGSERIAL PRIMARY KEY,
                    account_id INTEGER NOT NULL REFERENCES merchant_wallet_accounts(id),
                    transaction_type TEXT NOT NULL CHECK (
                        transaction_type IN ('قبض', 'سحب', 'رسوم', 'استرداد', 'تسوية')
                    ),
                    amount NUMERIC(18,2) NOT NULL CHECK(amount > 0),
                    provider_reference TEXT,
                    order_id INTEGER REFERENCES orders(id) ON DELETE SET NULL,
                    note TEXT,
                    verified_by TEXT NOT NULL DEFAULT 'admin',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)

            cur.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS uq_merchant_wallet_reference
                ON merchant_wallet_transactions(account_id, provider_reference)
                WHERE provider_reference IS NOT NULL AND provider_reference <> ''
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_merchant_wallet_tx_date
                ON merchant_wallet_transactions(created_at DESC)
            """)

            # Customer wallet top-up requests. Requests are pending until
            # an administrator independently verifies receipt of funds.
            cur.execute("""
                CREATE TABLE IF NOT EXISTS wallet_deposit_requests (
                    id BIGSERIAL PRIMARY KEY,
                    customer_id TEXT NOT NULL,
                    provider TEXT NOT NULL CHECK(provider IN ('PayPal','BaridiMob')),
                    currency TEXT NOT NULL CHECK(currency IN ('USD','DZD')),
                    amount NUMERIC(18,2) NOT NULL CHECK(amount > 0),
                    customer_reference TEXT,
                    verified_reference TEXT,
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK(status IN ('pending','approved','rejected')),
                    admin_note TEXT,
                    reviewed_by TEXT,
                    reviewed_at TIMESTAMP,
                    wallet_transaction_id BIGINT UNIQUE
                        REFERENCES merchant_wallet_transactions(id),
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    CHECK ((provider='PayPal' AND currency='USD') OR
                           (provider='BaridiMob' AND currency='DZD'))
                )
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_wallet_deposit_status_date
                ON wallet_deposit_requests(status, created_at DESC)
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

            # Customer accounts: additive migration, preserving all existing orders.
            cur.execute("""
                CREATE TABLE IF NOT EXISTS customer_accounts (
                    id BIGSERIAL PRIMARY KEY,
                    full_name TEXT NOT NULL,
                    email TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    phone TEXT,
                    is_active BOOLEAN NOT NULL DEFAULT TRUE,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    last_login_at TIMESTAMP
                )
            """)
            cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_customer_accounts_email_lower ON customer_accounts(LOWER(email))")
            # Additive OAuth identity mapping; one customer can link Google and Apple.
            cur.execute("""
                CREATE TABLE IF NOT EXISTS customer_oauth_identities (
                    id BIGSERIAL PRIMARY KEY,
                    customer_account_id BIGINT NOT NULL REFERENCES customer_accounts(id) ON DELETE CASCADE,
                    provider TEXT NOT NULL CHECK (provider IN ('google','apple')),
                    provider_subject TEXT NOT NULL,
                    provider_email TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(provider, provider_subject)
                )
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS idx_customer_oauth_account ON customer_oauth_identities(customer_account_id)")
            # Link future wallet deposit requests to signed-in web customer accounts.
            # Existing requests remain untouched and retain their original customer_id.
            cur.execute("ALTER TABLE wallet_deposit_requests ADD COLUMN IF NOT EXISTS customer_account_id BIGINT REFERENCES customer_accounts(id) ON DELETE SET NULL")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_wallet_deposit_customer_account ON wallet_deposit_requests(customer_account_id, created_at DESC)")
            cur.execute("ALTER TABLE orders ADD COLUMN IF NOT EXISTS customer_account_id BIGINT REFERENCES customer_accounts(id) ON DELETE SET NULL")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_orders_customer_account ON orders(customer_account_id, created_at DESC)")
            # Individual customer wallets. Balances are derived from an immutable ledger.
            cur.execute("""
                CREATE TABLE IF NOT EXISTS customer_wallet_accounts (
                    id BIGSERIAL PRIMARY KEY,
                    customer_account_id BIGINT NOT NULL REFERENCES customer_accounts(id) ON DELETE CASCADE,
                    currency TEXT NOT NULL CHECK(currency IN ('DZD','USD')),
                    balance NUMERIC(18,2) NOT NULL DEFAULT 0 CHECK(balance >= 0),
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(customer_account_id,currency)
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS customer_wallet_transactions (
                    id BIGSERIAL PRIMARY KEY,
                    wallet_account_id BIGINT NOT NULL REFERENCES customer_wallet_accounts(id) ON DELETE CASCADE,
                    transaction_type TEXT NOT NULL CHECK(transaction_type IN ('إيداع','شراء','استرداد','تسوية')),
                    amount NUMERIC(18,2) NOT NULL CHECK(amount > 0),
                    reference TEXT NOT NULL UNIQUE,
                    description TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS idx_customer_wallet_tx_account_date ON customer_wallet_transactions(wallet_account_id,created_at DESC)")

        con.commit()

    except Exception:
        con.rollback()
        raise

    finally:
        con.close()


# =====================================================
# GENERAL HELPERS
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
# CSRF PROTECTION
# =====================================================

@app.after_request
def gds_premium_admin_theme(response):
    """Apply a consistent black-and-gold responsive skin to HTML admin/customer pages.

    This is presentation-only: it does not alter routes, forms, database operations,
    CSRF fields, or payment state transitions.
    """
    try:
        path = request.path or ""
        is_html = "text/html" in (response.content_type or "").lower()
        if is_html and (path.startswith("/admin") or path in ("/account", "/cart", "/login", "/register", "/wallet/deposit") or path.startswith("/order/")):
            css = r"""
<style id="gds-premium-shell">
:root{color-scheme:dark;--gds-bg:#090b10;--gds-panel:#151a22;--gds-panel2:#10151c;--gds-line:#303640;--gds-gold:#d8b45d;--gds-gold2:#f3dda0;--gds-text:#f1f0eb;--gds-muted:#a5adba}
html{background:var(--gds-bg)!important}body{background:radial-gradient(ellipse at 50% -15%,#282116 0,transparent 43%),var(--gds-bg)!important;color:var(--gds-text)!important;font-family:Arial,"Segoe UI",sans-serif!important}
body a{color:#e6c879}body a:hover{color:#ffdfa0}body input,body select,body textarea{background:#0d1219!important;color:#f2f0e9!important;border:1px solid #343b46!important;border-radius:10px!important}body input::placeholder,body textarea::placeholder{color:#858e9b!important}body button{background:linear-gradient(135deg,#f2dc9a,#c49a48)!important;color:#17140c!important;border:1px solid #e8cf8b!important;border-radius:10px!important;font-weight:800!important}body button.danger{background:#4a2024!important;color:#ffd9dc!important;border-color:#71343b!important}
.sidebar{background:linear-gradient(180deg,#151a21,#080b10)!important;border-left:1px solid #343023!important}.brandmark{background:linear-gradient(145deg,#f3dda0,#bd9141)!important;color:#15130d!important}.nav a{color:#c5cbd4!important}.nav a:hover,.nav a.active{background:#d8b45d16!important;color:#f5dfa0!important}.nav a.active{border-color:#d8b45d!important}.nav .ico,.eyebrow{color:#e2c477!important}
.main{color:var(--gds-text)!important}.topbar h1,.sectionhead h2,.panel h2,.panel h3,.box h1,.box h2{color:#f0dfb5!important}.subtitle,.muted,.hint,.productmeta,.footer{color:var(--gds-muted)!important}.stat,.panel,.box,.card,.paymentbox,.today,.logout,.empty,.table-wrap,.tablewrap{background:linear-gradient(145deg,#171c24,#11151c)!important;color:var(--gds-text)!important;border:1px solid var(--gds-line)!important;box-shadow:0 14px 40px #0005!important}.stat:hover,.panel:hover{border-color:#6a542c!important}.stat strong{color:#f3dda0!important}.staticon,.pill{background:#302818!important;color:#f1d58c!important}.pill.good,.pill.ok{background:#173a2b!important;color:#a6e2bd!important}.pill.bad{background:#482226!important;color:#ffb9bd!important}.pill.warn{background:#41341b!important;color:#f0d18b!important}
table{color:var(--gds-text)!important}th{background:#1c222b!important;color:#d9c58e!important;border-color:#343a43!important}td{border-color:#2b313a!important}tr:hover td{background:#ffffff08!important}.quicklinks a,.linksrow a,.action{background:#171c24!important;color:#e7d39d!important;border:1px solid #343a43!important}.quicklinks a:hover{background:#252115!important;border-color:#8b6e36!important}.formrow input,.formrow select,.editrow input,.editrow select,.orderform input,.orderform select,.paymentbox input,.paymentbox select{background:#0d1219!important;color:#f1f0eb!important;border-color:#343b46!important}.tablewrap{overflow-x:auto}.empty{color:#aab2bd!important}
@media(max-width:760px){.sidebar{position:sticky!important;top:0;z-index:30;box-shadow:0 9px 28px #0008!important}.nav{scrollbar-color:#a98742 #151a21}.main{padding-left:12px!important;padding-right:12px!important}.panel,.stat,.box{border-radius:14px!important}.tablewrap,.table-wrap{max-width:100%;overflow-x:auto}}
</style>
"""
            body = response.get_data(as_text=True)
            if "</body>" in body and "gds-premium-shell" not in body:
                body = body.replace("</body>", css + "</body>", 1)
                response.set_data(body)
    except Exception:
        app.logger.exception("Could not apply GDS premium theme")
    return response


@app.before_request
def csrf_protect():

    if request.method != "POST":
        if not session.get("_csrf_token"):
            session["_csrf_token"] = secrets.token_urlsafe(32)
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


def csrf_input():
    return (
        '<input type="hidden" name="_csrf_token" '
        'value="{{ csrf_token_value }}">'
    )


@app.context_processor
def inject_csrf():
    return {
        "csrf_token_value": session.get("_csrf_token", "")
    }


# =====================================================
# TELEGRAM FUNCTIONS
# =====================================================

def send(chat_id, message, keyboard=None):

    if not BOT_TOKEN:
        app.logger.error("BOT_TOKEN is missing")
        return False

    if not chat_id:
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

        if not result.get("ok"):
            app.logger.error("Telegram API returned an unsuccessful result")
            return False

        return True

    except (requests.RequestException, ValueError):
        app.logger.exception("Telegram send failed")
        return False


def send_photo(chat_id, photo_url, caption, keyboard=None):
    """Send a product image card; fall back to text when Telegram rejects it."""
    if not BOT_TOKEN or not chat_id or not photo_url:
        return False
    if not str(photo_url).lower().startswith("https://"):
        return False
    data = {"chat_id": str(chat_id), "photo": str(photo_url),
            "caption": str(caption)[:1024], "parse_mode": "HTML"}
    if keyboard:
        data["reply_markup"] = keyboard
    try:
        response = requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto",
            json=data, timeout=20
        )
        response.raise_for_status()
        result = response.json()
        if not result.get("ok"):
            app.logger.warning("Telegram sendPhoto was rejected; using text fallback")
            return False
        return True
    except (requests.RequestException, ValueError):
        app.logger.exception("Telegram photo send failed")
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


def main_menu():
    return {
        "keyboard": [
            [
                {"text": "🛍️ المنتجات"},
                {"text": "📦 طلباتي"}
            ],
            [
                {"text": "🛒 السلة"},
                {"text": "🔎 البحث"}
            ],
            [
                {"text": "🌐 اللغة"},
                {"text": "💳 شحن المحفظة"},
                {"text": "📞 التواصل"}
            ]
        ],
        "resize_keyboard": True
    }


# =====================================================
# PRODUCTS
# =====================================================

def show_categories(chat_id):

    keyboard = {
        "inline_keyboard": [
            [
                {
                    "text": category,
                    "callback_data": f"cat:{index}"
                }
            ]
            for index, category in enumerate(CATEGORIES)
        ]
    }

    send(chat_id, "اختر القسم:", keyboard)


def show_products(chat_id, category):
    """Show products as individual Telegram cards with image and clear actions."""
    con = db()
    try:
        with con.cursor() as cur:
            cur.execute("""
                SELECT id, name, description, price, currency, image_url
                FROM products
                WHERE category = %s AND active=TRUE
                ORDER BY id DESC
                LIMIT 30
            """, (category,))
            products = cur.fetchall()
    finally:
        con.close()

    if not products:
        send(chat_id, "لا توجد منتجات في هذا القسم حالياً.", {
            "inline_keyboard": [[{"text": "↩️ الأقسام", "callback_data": "cats"}]]
        })
        return

    send(chat_id, f"✨ <b>{category}</b>\nاختر المنتج لعرض التفاصيل:", {
        "inline_keyboard": [[{"text": "↩️ الأقسام", "callback_data": "cats"}]]
    })
    for product in products:
        currency = product.get("currency") or "DZD"
        description = (product.get("description") or "منتج رقمي متاح للطلب من GDS.").strip()
        caption = (
            f"<b>{product['name']}</b>\n"
            f"📂 {category}\n"
            f"💰 <b>{product['price']} {currency}</b>\n\n"
            f"{description[:650]}"
        )
        keyboard = {"inline_keyboard": [
            [
                {"text": "🔎 التفاصيل", "callback_data": f"prod:{product['id']}"},
                {"text": "🛒 إضافة للسلة", "callback_data": f"cartadd:{product['id']}"}
            ],
            [{"text": "✅ اطلب الآن", "callback_data": f"order:{product['id']}"}]
        ]}
        if not send_photo(chat_id, product.get("image_url"), caption, keyboard):
            # HTML is deliberately avoided in fallback text so product content
            # containing symbols cannot break Telegram entity parsing.
            plain = (f"🛍️ {product['name']}\n📂 {category}\n"
                     f"💰 {product['price']} {currency}\n\n{description[:700]}")
            send(chat_id, plain, keyboard)


def show_product(chat_id, product_id):
    con = db()
    try:
        with con.cursor() as cur:
            cur.execute("""
                SELECT * FROM products
                WHERE id = %s AND active=TRUE
            """, (product_id,))
            product = cur.fetchone()
    finally:
        con.close()

    if not product:
        send(chat_id, "المنتج غير موجود أو لم يعد متاحاً.", {
            "inline_keyboard": [[{"text": "↩️ الأقسام", "callback_data": "cats"}]]
        })
        return

    currency = product.get("currency") or "DZD"
    description = (product.get("description") or "منتج رقمي متاح للطلب من متجر GDS.").strip()
    message = (
        f"🛍️ <b>{product['name']}</b>\n"
        f"📂 القسم: {product['category']}\n"
        f"💰 السعر: <b>{product['price']} {currency}</b>\n\n"
        f"{description[:2500]}\n\n"
        "ℹ️ إنشاء الطلب لا يعني أن الدفع تم؛ تعتمد الإدارة الدفع بعد التحقق من وصول المبلغ."
    )
    keyboard = {"inline_keyboard": [
        [{"text": "✅ اطلب الآن", "callback_data": f"order:{product_id}"}],
        [{"text": "↩️ العودة للقسم", "callback_data": "cats"}]
    ]}
    if not send_photo(chat_id, product.get("image_url"), message, keyboard):
        send(chat_id, message.replace("<b>", "").replace("</b>", ""), keyboard)


def telegram_cart_add(chat_id, product_id):
    """Persist a Telegram customer's cart item in PostgreSQL."""
    con = db()
    try:
        with con.cursor() as cur:
            cur.execute("SELECT id FROM products WHERE id=%s AND active=TRUE", (product_id,))
            if not cur.fetchone():
                send(chat_id, "هذا المنتج غير متاح حالياً.")
                return
            cur.execute("""
                INSERT INTO telegram_cart_items(chat_id, product_id, quantity)
                VALUES(%s,%s,1)
                ON CONFLICT(chat_id, product_id) DO UPDATE
                SET quantity=LEAST(telegram_cart_items.quantity+1,20), updated_at=CURRENT_TIMESTAMP
            """, (str(chat_id), product_id))
        con.commit()
        send(chat_id, "✅ تمت إضافة المنتج إلى سلتك.", {
            "inline_keyboard": [[{"text":"🛒 عرض السلة", "callback_data":"cart"},
                                 {"text":"🛍️ متابعة التسوق", "callback_data":"cats"}]]
        })
    except Exception:
        con.rollback()
        app.logger.exception("Telegram cart add failed")
        send(chat_id, "تعذرت إضافة المنتج للسلة. حاول مجدداً.")
    finally:
        con.close()


def telegram_cart_show(chat_id):
    con = db()
    try:
        with con.cursor() as cur:
            cur.execute("""
                SELECT p.id, p.name, p.price, p.currency, c.quantity
                FROM telegram_cart_items c JOIN products p ON p.id=c.product_id
                WHERE c.chat_id=%s AND p.active=TRUE ORDER BY c.updated_at DESC
            """, (str(chat_id),))
            rows = cur.fetchall()
    finally:
        con.close()
    if not rows:
        send(chat_id, "🛒 سلتك فارغة حالياً.", {"inline_keyboard":[[{"text":"🛍️ تصفح المنتجات","callback_data":"cats"}]]})
        return
    lines = ["🛒 <b>سلة مشترياتك</b>", ""]
    buttons = []
    for item in rows:
        lines.append(f"• {item['name']} × {item['quantity']} — {item['price']} {item.get('currency') or 'DZD'}")
        buttons.append([{"text":f"❌ إزالة {item['name'][:22]}", "callback_data":f"cartremove:{item['id']}"}])
    buttons.extend([[{"text":"✅ إنشاء الطلبات", "callback_data":"cartcheckout"}],
                    [{"text":"🛍️ متابعة التسوق", "callback_data":"cats"}]])
    send(chat_id, "\n".join(lines), {"inline_keyboard":buttons})


def telegram_cart_remove(chat_id, product_id):
    con = db()
    try:
        with con.cursor() as cur:
            cur.execute("DELETE FROM telegram_cart_items WHERE chat_id=%s AND product_id=%s", (str(chat_id), product_id))
        con.commit()
    except Exception:
        con.rollback()
        app.logger.exception("Telegram cart remove failed")
    finally:
        con.close()
    telegram_cart_show(chat_id)


def telegram_cart_checkout(chat_id, username):
    con = db()
    try:
        with con.cursor() as cur:
            cur.execute("""
                SELECT p.id, p.name, c.quantity FROM telegram_cart_items c
                JOIN products p ON p.id=c.product_id
                WHERE c.chat_id=%s AND p.active=TRUE ORDER BY p.id
            """, (str(chat_id),))
            items = cur.fetchall()
    finally:
        con.close()
    if not items:
        send(chat_id, "سلتك فارغة أو لم تعد المنتجات متاحة.")
        return
    completed=[]
    failed=[]
    for item in items:
        # One order per cart line; quantity and total are recorded together.
        if create_order(chat_id, username, item['id'], item['quantity']):
            completed.append(item['id'])
        else:
            failed.append(item['name'])
    if completed:
        con=db()
        try:
            with con.cursor() as cur:
                cur.execute("DELETE FROM telegram_cart_items WHERE chat_id=%s AND product_id = ANY(%s)",
                            (str(chat_id), completed))
            con.commit()
        finally:
            con.close()
    lines=["تمت معالجة سلتك."]
    if completed:
        lines.append(f"✅ تم إنشاء {len(completed)} طلب/طلبات.")
    if failed:
        lines.append("⚠️ بقيت العناصر التالية في السلة لعدم إتمام إنشاء طلبها:")
        lines.extend("• "+name for name in failed)
    lines.append("لم يتم اعتبار أي دفعة مستلمة تلقائياً.")
    send(chat_id, "\n".join(lines), main_menu())


def telegram_search_products(chat_id, query):
    query=(query or "").strip()[:100]
    if len(query)<2:
        send(chat_id, "استخدم: /search اسم المنتج أو كلمة من وصفه")
        return
    con=db()
    try:
        with con.cursor() as cur:
            cur.execute("""
                SELECT id,name,category,description,price,currency,image_url
                FROM products WHERE active=TRUE AND
                (name ILIKE %s OR category ILIKE %s OR description ILIKE %s)
                ORDER BY id DESC LIMIT 15
            """, (f"%{query}%",f"%{query}%",f"%{query}%"))
            rows=cur.fetchall()
    finally:
        con.close()
    if not rows:
        send(chat_id, "لم نعثر على منتجات تطابق بحثك.", {"inline_keyboard":[[{"text":"عرض الأقسام","callback_data":"cats"}]]})
        return
    send(chat_id, f"نتائج البحث عن: {query} ({len(rows)})")
    for product in rows:
        caption=(f"<b>{product['name']}</b>\n📂 {product['category']}\n💰 {product['price']} {product.get('currency') or 'DZD'}\n\n{(product.get('description') or '')[:500]}")
        kb={"inline_keyboard":[[{"text":"التفاصيل","callback_data":f"prod:{product['id']}"},
                              {"text":"إضافة للسلة","callback_data":f"cartadd:{product['id']}"}]]}
        if not send_photo(chat_id, product.get('image_url'), caption, kb):
            send(chat_id, caption.replace("<b>","").replace("</b>",""), kb)


# =====================================================
# ORDER CREATION
# =====================================================

def create_order(chat_id, username, product_id, quantity=1):

    con = db()

    try:
        with con.cursor() as cur:

            cur.execute("""
                SELECT name, price, currency, active
                FROM products
                WHERE id = %s
            """, (product_id,))

            product = cur.fetchone()

            if not product or not product.get("active", True):
                send(chat_id, "المنتج غير متاح حالياً.")
                return False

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
                return False

            quantity = max(1, min(int(quantity or 1), 20))
            unit_price = money(product["price"])
            total = unit_price * quantity
            order_product_name = (product["name"] if quantity == 1
                                  else f"{product['name']} × {quantity}")

            cur.execute("""
                INSERT INTO orders (
                    user_id,
                    username,
                    product,
                    total_amount,
                    amount_paid,
                    payment_status,
                    currency
                )
                VALUES (%s, %s, %s, %s, 0, 'غير مدفوع', %s)
                RETURNING id
            """, (
                str(chat_id),
                username or None,
                order_product_name,
                total,
                product.get("currency") or "DZD"
            ))

            order_id = cur.fetchone()["id"]

        con.commit()

    except Exception:
        con.rollback()
        app.logger.exception("Order creation failed")
        send(chat_id, "تعذر تسجيل الطلب حالياً.")
        return False

    finally:
        con.close()

    send(
        chat_id,
        f"✅ تم تسجيل طلبك رقم {order_id}.\n"
        f"المنتج: {order_product_name}\n"
        f"المبلغ: {total} {product.get('currency') or 'DZD'}\n"
        f"حالة الدفع: غير مدفوع."
    )

    if ADMIN_CHAT_ID:
        send(
            ADMIN_CHAT_ID,
            f"📦 طلب جديد رقم {order_id}\n"
            f"الزبون: @{username or 'بدون اسم'}\n"
            f"المنتج: {order_product_name}\n"
            f"المبلغ: {total} {product.get('currency') or 'DZD'}\n"
            f"Telegram ID: {chat_id}"
        )
    return True


# =====================================================
# TELEGRAM ADMIN COMMANDS
# =====================================================

def admin_menu():
    return {
        "keyboard": [
            [
                {"text": "📦 الطلبات"},
                {"text": "🛍️ المنتجات"}
            ],
            [
                {"text": "💰 المحفظة"},
                {"text": "ℹ️ تعليمات الإدارة"}
            ],
            [
                {"text": "➕ إضافة منتج"}
            ]
        ],
        "resize_keyboard": True,
        "is_persistent": True
    }


def admin_help(chat_id):
    send(
        chat_id,
        "👨‍💼 لوحة إدارة Global Digital Shop\n\n"
        "اختر قسماً من الأزرار أسفل الشاشة، أو استخدم الأوامر:\n\n"
        "/admin — فتح لوحة الإدارة\n"
        "/add الاسم | القسم | السعر\n"
        "/price رقم_المنتج السعر\n"
        "/delete رقم_المنتج\n"
        "/products — عرض المنتجات\n"
        "/orders — عرض الطلبات\n"
        "/wallet — عرض محفظة المتجر\n"
        "/accept رقم_الطلب — قبول الطلب\n"
        "/done رقم_الطلب — إكمال الطلب\n"
        "/reject رقم_الطلب",
        admin_menu()
    )


def handle_admin(chat_id, message):

    con = db()

    try:
        with con.cursor() as cur:

            if message in ("/admin", "/start"):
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

            elif message in ("/wallet", "💰 المحفظة"):

                cur.execute("""
                    SELECT a.provider, a.currency, a.account_label,
                        COALESCE(SUM(CASE
                            WHEN t.transaction_type IN ('قبض','تسوية') THEN t.amount
                            ELSE -t.amount END), 0) AS balance,
                        COUNT(t.id) AS transaction_count
                    FROM merchant_wallet_accounts a
                    LEFT JOIN merchant_wallet_transactions t ON t.account_id = a.id
                    GROUP BY a.id, a.provider, a.currency, a.account_label
                    ORDER BY CASE WHEN a.provider='PayPal' THEN 1 ELSE 2 END
                """)
                accounts = cur.fetchall()

                cur.execute("""
                    SELECT a.provider, a.currency, t.transaction_type,
                           t.amount, t.provider_reference, t.created_at, t.order_id
                    FROM merchant_wallet_transactions t
                    JOIN merchant_wallet_accounts a ON a.id=t.account_id
                    ORDER BY t.created_at DESC, t.id DESC
                    LIMIT 5
                """)
                recent = cur.fetchall()

                lines = ["💰 محفظة متجر Global Digital Shop", ""]
                for account in accounts:
                    balance = Decimal(str(account["balance"] or 0))
                    lines.append(
                        f"{'🅿️' if account['provider']=='PayPal' else '📱'} "
                        f"{account['provider']}: {balance:,.2f} {account['currency']}"
                    )
                    lines.append(f"   الحركات المسجلة: {account['transaction_count']}")

                if recent:
                    lines.extend(["", "🧾 آخر الحركات:"])
                    for tx in recent:
                        date_text = tx["created_at"].strftime("%Y-%m-%d %H:%M") if tx["created_at"] else ""
                        ref_text = f" | مرجع: {tx['provider_reference']}" if tx["provider_reference"] else ""
                        order_text = f" | طلب #{tx['order_id']}" if tx["order_id"] else ""
                        lines.append(
                            f"• {tx['transaction_type']} {Decimal(str(tx['amount'])):,.2f} "
                            f"{tx['currency']} — {tx['provider']} ({date_text}){ref_text}{order_text}"
                        )
                else:
                    lines.extend(["", "لا توجد حركات مالية مسجلة بعد."])

                lines.extend([
                    "", "ℹ️ الأرصدة محاسبية حسب الحركات المسجلة في قاعدة البيانات.",
                    "التحقق من PayPal الشخصي وBaridiMob يدوي، ولا تعرض هذه اللوحة بيانات الدخول."
                ])
                send(chat_id, "\n".join(lines), admin_menu())

            elif message == "/products":

                cur.execute("""
                    SELECT *
                    FROM products
                    ORDER BY id
                """)

                rows = cur.fetchall()

                result = "\n".join(
                    f"#{p['id']} - {p['name']} - {p['price']} {p.get('currency') or 'DZD'}"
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

                send(chat_id, result or "لا توجد طلبات.", admin_menu())
                for order in rows[:15]:
                    kb={"inline_keyboard":[[
                        {"text":"قبول","callback_data":f"adm:accept:{order['id']}"},
                        {"text":"إكمال","callback_data":f"adm:done:{order['id']}"},
                        {"text":"رفض","callback_data":f"adm:reject:{order['id']}"}
                    ]]}
                    send(chat_id, f"📦 الطلب #{order['id']}\n{order['product']}\nالحالة: {order['status']}\nالدفع: {order['payment_status']}", kb)

            elif message.startswith("/accept ") or message.startswith("/done ") or message.startswith("/reject "):

                try:
                    command, raw_id = message.split(maxsplit=1)
                    order_id = valid_id(raw_id)

                    status = ("قيد المعالجة" if command == "/accept" else ("مكتمل" if command == "/done" else "مرفوض"))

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


# =====================================================
# PUBLIC STOREFRONT AND CUSTOMER ORDERS
# =====================================================

STOREFRONT_HTML = """<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#101b31"><title>Global Digital Shop | GDS</title>
<style>
:root{--ink:#17243a;--navy:#101b31;--navy2:#1b3152;--gold:#e0b75f;--gold2:#f5d995;--muted:#718096;--line:#e8edf4;--paper:#fff;--bg:#f5f7fb;--green:#16845b;--shadow:0 16px 45px rgba(16,27,49,.08)}
*{box-sizing:border-box}html{scroll-behavior:smooth}body{margin:0;background:var(--bg);color:var(--ink);font-family:Arial,"Segoe UI",sans-serif}a{text-decoration:none;color:inherit}
.top{position:relative;overflow:hidden;background:radial-gradient(circle at 12% 5%,#2c4569 0,transparent 33%),linear-gradient(125deg,#0b1425,#1b3152 70%,#243d60);color:#fff;padding:20px max(5%,calc((100% - 1180px)/2)) 68px}
.top:after{content:"";position:absolute;width:360px;height:360px;border:1px solid #ffffff12;border-radius:50%;left:-120px;bottom:-230px;box-shadow:0 0 0 35px #ffffff08,0 0 0 75px #ffffff05;pointer-events:none}
.nav{position:relative;z-index:1;display:flex;justify-content:space-between;align-items:center;gap:16px;flex-wrap:wrap;max-width:1180px;margin:auto}.brand{display:flex;align-items:center;gap:11px;font-weight:900;letter-spacing:.8px;font-size:16px}.brandmark{width:42px;height:42px;border-radius:13px;background:linear-gradient(145deg,var(--gold2),var(--gold));color:#14233b;display:grid;place-items:center;font-size:21px;box-shadow:0 7px 18px #0003}.brand span{color:var(--gold)}
.navlinks{display:flex;align-items:center;gap:10px;flex-wrap:wrap}.navlinks a{color:#e5ebf4;text-decoration:none;font-size:13px;padding:10px 13px;border-radius:10px}.navlinks a:hover{background:#ffffff12}.navlinks .wallet-link{background:linear-gradient(135deg,var(--gold2),var(--gold));color:#17243a;font-weight:800;padding:11px 16px;box-shadow:0 8px 18px #0002}
.hero{position:relative;z-index:1;max-width:1180px;margin:64px auto 0}.hero small{display:inline-flex;align-items:center;gap:9px;color:var(--gold2);letter-spacing:2px;font-size:10px;font-weight:bold}.hero small:before{content:"";width:24px;height:1px;background:var(--gold)}.hero h1{font-size:clamp(30px,5vw,54px);max-width:720px;line-height:1.25;margin:17px 0 13px}.hero p{color:#c6d2e2;line-height:2;max-width:650px;font-size:14px;margin:0}.hero-note{display:flex;gap:10px;flex-wrap:wrap;margin-top:25px}.hero-note span{border:1px solid #ffffff20;background:#ffffff0b;color:#e2e9f2;border-radius:30px;padding:8px 12px;font-size:11px}
.wrap{max-width:1180px;margin:-28px auto 0;padding:0 18px;position:relative;z-index:2}.catalog-head{display:flex;align-items:end;justify-content:space-between;gap:12px;margin:0 0 17px}.catalog-head h2{font-size:20px;margin:0}.catalog-head p{font-size:12px;color:var(--muted);margin:6px 0 0}.count{font-size:11px;color:var(--muted);background:#fff;border:1px solid var(--line);padding:9px 12px;border-radius:30px}
.filters{display:flex;gap:8px;overflow-x:auto;padding:4px 1px 15px;margin-bottom:8px;scrollbar-width:thin}.filters a{white-space:nowrap;padding:10px 15px;background:#fff;border:1px solid var(--line);border-radius:30px;color:#526176;text-decoration:none;font-size:12px;transition:.2s}.filters a:hover{border-color:#d7bd83;color:#7e5d20}.filters a.on{background:var(--navy);border-color:var(--navy);color:#fff;box-shadow:0 6px 14px #101b3120}
.grid{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:17px}.card{position:relative;overflow:hidden;background:var(--paper);border:1px solid var(--line);border-radius:18px;padding:21px;box-shadow:0 8px 25px #14243b07;display:flex;flex-direction:column;min-height:225px;transition:transform .2s,box-shadow .2s,border-color .2s}.card:hover{transform:translateY(-4px);box-shadow:var(--shadow);border-color:#e1d2ad}.card:before{content:"";position:absolute;inset:0 0 auto;height:3px;background:linear-gradient(90deg,var(--gold),#f5e2b3);opacity:0;transition:.2s}.card:hover:before{opacity:1}.tag{font-size:10px;color:#8a6725;background:#fbf5e8;padding:7px 10px;border-radius:30px;align-self:flex-start;font-weight:bold}.card h3{font-size:17px;margin:16px 0 7px;line-height:1.5}.desc{font-size:12px;color:var(--muted);line-height:1.9;flex:1}.price{font-size:21px;font-weight:900;margin:17px 0;color:var(--navy)}.price small{font-size:11px;color:var(--muted);font-weight:600}.btn{display:inline-flex;align-items:center;justify-content:center;gap:8px;text-align:center;background:linear-gradient(135deg,var(--gold2),var(--gold));color:#17243a;text-decoration:none;border:0;border-radius:10px;padding:13px 15px;font-weight:800;font-size:12px;transition:.2s}.btn:hover{filter:brightness(1.03);transform:translateY(-1px);box-shadow:0 7px 16px #b78a3330}.empty{grid-column:1/-1;background:#fff;border:1px dashed #ccd5e1;border-radius:16px;padding:45px 20px;text-align:center;color:var(--muted);line-height:1.9}.trust{display:grid;grid-template-columns:repeat(3,1fr);gap:13px;margin:28px 0 0}.trust div{background:#fff;border:1px solid var(--line);border-radius:14px;padding:15px;display:flex;align-items:center;gap:12px}.trust b{display:block;font-size:12px}.trust small{display:block;color:var(--muted);font-size:10px;margin-top:4px}.trust i{font-style:normal;width:35px;height:35px;display:grid;place-items:center;background:#f8f2e5;border-radius:11px;color:#96702c;font-size:17px}footer{text-align:center;padding:38px 15px 25px;color:#8993a2;font-size:11px;line-height:1.9}
@media(max-width:850px){.grid{grid-template-columns:repeat(2,minmax(0,1fr))}.hero{margin-top:48px}}
@media(max-width:560px){.top{padding:15px 16px 55px}.brand{font-size:14px}.brandmark{width:38px;height:38px}.nav{align-items:flex-start}.navlinks{width:100%;gap:5px}.navlinks a{padding:9px 10px;font-size:11px}.navlinks .wallet-link{margin-right:auto}.hero{margin-top:38px}.hero h1{font-size:31px}.hero p{font-size:12px}.hero-note span{font-size:10px}.wrap{padding:0 13px}.catalog-head{align-items:flex-start;flex-direction:column}.grid{grid-template-columns:1fr;gap:12px}.card{min-height:195px;padding:18px}.trust{grid-template-columns:1fr;gap:8px}.count{display:none}}

/* GDS PREMIUM UI LAYER */
:root{--gds-ink:#17243a;--gds-navy:#101b31;--gds-gold:#d9b35f;--gds-muted:#718096;--gds-line:#e7edf4;--gds-bg:#f5f7fb;--gds-shadow:0 12px 34px rgba(16,27,49,.07)}
html{scroll-behavior:smooth}body{font-family:Arial,"Segoe UI",sans-serif!important}a{transition:color .18s,border-color .18s,background .18s}input,select,textarea{font:inherit;max-width:100%;outline:none;transition:border-color .18s,box-shadow .18s}input:focus,select:focus,textarea:focus{border-color:#c8a65b!important;box-shadow:0 0 0 3px #d9b35f22}button{cursor:pointer;transition:transform .18s,filter .18s,box-shadow .18s}button:hover{filter:brightness(1.04);transform:translateY(-1px)}table tr:hover td{background:#fbfcfe}th{font-weight:700!important}/* GDS PREMIUM BLACK & GOLD STOREFRONT — responsive visual system */
:root{color-scheme:dark;--ink:#f5f2e9;--navy:#080a0e;--navy2:#11151c;--gold:#d8b45d;--gold2:#f4dda0;--muted:#a7adba;--line:#292d35;--paper:#141820;--bg:#090b10;--shadow:0 22px 60px rgba(0,0,0,.42)}
*{box-sizing:border-box}body{background:radial-gradient(ellipse at 50% -18%,#252016 0,transparent 42%),var(--bg);color:var(--ink);letter-spacing:.05px}
.top{padding-top:22px;background:radial-gradient(ellipse at 82% 0%,#3b301b 0,transparent 34%),linear-gradient(135deg,#07090d 0%,#11151c 58%,#171811 100%);border-bottom:1px solid #3a3020}
.top:after{border-color:#d8b45d18;box-shadow:0 0 0 35px #d8b45d08,0 0 0 75px #d8b45d05}
.nav{min-height:54px}.brand{font-size:15px;letter-spacing:1.15px}.brandmark{border:1px solid #f5dda0;background:linear-gradient(145deg,#f7e2a5,#b88b37);color:#11130f;box-shadow:0 8px 26px #d8b45d30}.brand span{color:var(--gold2)}
.navlinks{gap:7px}.navlinks a{border:1px solid transparent;color:#d6d8dc}.navlinks a:hover{border-color:#51432a;background:#d8b45d12;color:var(--gold2)}.navlinks .wallet-link{background:linear-gradient(135deg,#f4dda0,#c49a48);border-color:#f6dfa3;color:#17140c;box-shadow:0 9px 25px #d8b45d24}
.hero{margin-top:70px;padding-bottom:5px}.hero small{color:#e7c979;letter-spacing:2.3px}.hero h1{font-weight:900;letter-spacing:-.8px;text-shadow:0 5px 28px #0008}.hero p{color:#b8bec8}.hero-note span{border-color:#4a402b;background:#171914;color:#e6dfcf}
.wrap{max-width:1200px;margin:-25px auto 0;padding:0 22px}.catalog-head{align-items:center;margin-bottom:18px}.catalog-head h2{font-size:23px;font-weight:850;letter-spacing:-.3px}.catalog-head p{color:#9ea5b1}.count{background:#171a20;border:1px solid #3b3325;color:#e5cb88}
.wrap form[method="get"] input{background:#11151c!important;color:#f5f2e9;border:1px solid #343943!important;border-radius:13px!important;min-height:46px}.wrap form[method="get"] input::placeholder{color:#858d99}.wrap form[method="get"] .btn{min-width:88px}
.filters{padding:5px 1px 18px;scrollbar-color:#66532c #11151c}.filters a{background:#13171e;border:1px solid #303640;color:#c3c8d0;padding:11px 17px;font-weight:700}.filters a:hover{border-color:#a98948;color:#f0d58f}.filters a.on{background:linear-gradient(135deg,#f1d994,#c49a48);border-color:#e6ca82;color:#17140c;box-shadow:0 7px 20px #c49a4825}
.grid{grid-template-columns:repeat(3,minmax(0,1fr));gap:19px}.card{background:linear-gradient(155deg,#181d26,#11151c 75%);border:1px solid #303641;border-radius:19px;padding:15px;min-height:360px;box-shadow:0 12px 32px #0003}.card:hover{transform:translateY(-5px);border-color:#a88743;box-shadow:0 22px 48px #0007,0 0 0 1px #d8b45d22}.card:before{height:2px;opacity:1;background:linear-gradient(90deg,transparent,#d8b45d,transparent)}.card img{height:174px!important;object-fit:cover;border-radius:13px!important;border:1px solid #30343b;margin-bottom:15px!important;background:#0c1016!important}.card>div[style*="height:95px"]{height:174px!important;border:1px solid #4b3c20;background:radial-gradient(circle at 50% 30%,#49391c,#171b20 70%)!important}.tag{background:#302818;color:#f1d58c;border:1px solid #544326;padding:7px 11px}.card h3{font-size:17px;line-height:1.55;color:#f3e4bd;margin:14px 2px 7px}.desc{color:#aab1bc;font-size:12px;line-height:1.9}.price{color:#f0d58f;font-size:23px;margin:16px 2px}.price small{color:#9ea5b0}.btn{background:linear-gradient(135deg,#f5dfa0 0%,#d7b45e 52%,#b78b3d 100%);color:#17140c;border:1px solid #f4dda0;border-radius:11px;padding:13px 16px;font-weight:900;box-shadow:0 8px 22px #d8b45d18}.btn:hover{box-shadow:0 10px 27px #d8b45d35;filter:brightness(1.06)}
.empty{background:#141820;border:1px dashed #5a4a2b;color:#b9bfc8}.trust{gap:14px;margin-top:32px}.trust div{background:linear-gradient(145deg,#171c24,#11151b);border:1px solid #303640;border-radius:15px;padding:17px}.trust i{background:#302818;color:#f1d58c;border:1px solid #594728}.trust b{color:#eee4ce}.trust small{color:#9da5b0}footer{color:#7f8793;border-top:1px solid #20252d;margin-top:38px}
@media(max-width:900px){.grid{grid-template-columns:repeat(2,minmax(0,1fr))}.hero{margin-top:48px}}
@media(max-width:600px){.top{padding:14px 15px 55px}.nav{align-items:center}.brand{font-size:12px}.brandmark{width:37px;height:37px}.navlinks{width:100%;display:flex;overflow-x:auto;flex-wrap:nowrap;padding:5px 0 8px;scrollbar-width:none}.navlinks::-webkit-scrollbar{display:none}.navlinks a{white-space:nowrap;font-size:11px;padding:9px 11px}.navlinks form{flex:0 0 auto}.hero{margin-top:38px}.hero h1{font-size:30px;line-height:1.35}.hero p{font-size:12px}.wrap{padding:0 13px}.catalog-head{align-items:flex-start;flex-direction:column}.catalog-head h2{font-size:20px}.grid{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.card{padding:10px;min-height:315px;border-radius:15px}.card img,.card>div[style*="height:95px"]{height:112px!important}.card h3{font-size:13px;margin:10px 1px 5px}.desc{font-size:10px;line-height:1.7}.price{font-size:18px;margin:11px 1px}.btn{font-size:10px;padding:11px 8px}.tag{font-size:9px;padding:6px 8px}.trust{grid-template-columns:1fr;gap:9px}.count{display:inline-flex}.wrap form[method="get"]{width:100%;max-width:none}.wrap form[method="get"] input{min-width:0!important}.wrap form[method="get"] .btn{min-width:66px}}
@media(max-width:360px){.grid{grid-template-columns:1fr}.card{min-height:0}.card img,.card>div[style*="height:95px"]{height:160px!important}}
/* End GDS premium storefront */
</style></head>
<body>
<header class="top"><div class="nav"><div class="brand"><div class="brandmark">G</div><div>GLOBAL DIGITAL <span>SHOP</span></div></div><nav class="navlinks"><a href="#products">تصفح المنتجات</a><a href="#why-gds">لماذا GDS؟</a><a href="/cart">🛒 السلة ({{cart_count}})</a>{% if customer_name %}<a href="/account">حسابي · {{customer_name}}</a><form method="post" action="/logout" style="display:inline"><input type="hidden" name="_csrf_token" value="{{csrf_token_value}}"><button type="submit" style="border:0;background:transparent;color:#e5ebf4;padding:10px 13px;border-radius:10px">خروج</button></form>{% else %}<a href="/login">دخول</a><a href="/register">إنشاء حساب</a>{% endif %}<a class="wallet-link" href="/wallet/deposit">💳 شحن المحفظة</a></nav></div>
<div class="hero"><small>YOUR DIGITAL WORLD · GDS</small><h1>حلولك الرقمية، أصبحت أقرب.</h1><p>اكتشف اشتراكات وخدمات ومنتجات رقمية مختارة بعناية. تصفّح بسهولة، أنشئ طلبك، وتابع حالة الشراء من مكان واحد.</p><div class="hero-note"><span>✦ منتجات وخدمات رقمية</span><span>⌁ متابعة الطلبات</span><span>✓ مراجعة آمنة للمدفوعات</span></div></div></header>
<main class="wrap"><div class="catalog-head" id="products"><div><h2>اكتشف المنتجات</h2><p>اختر القسم المناسب وتعرّف على المنتجات المتاحة.</p></div><span class="count">{{products|length}} منتج متاح</span></div>
<form method="get" action="/" style="display:flex;gap:9px;margin:0 0 13px;max-width:620px;flex-wrap:wrap"><input name="q" value="{{search_query}}" placeholder="ابحث عن منتج أو خدمة..." aria-label="البحث عن المنتجات" style="flex:1;min-width:190px;padding:12px 14px;border:1px solid var(--line);border-radius:11px;background:#fff"><input type="hidden" name="category" value="{{selected}}"><button class="btn" type="submit">بحث</button>{% if search_query %}<a class="btn" href="{% if selected %}/category/{{selected|urlencode}}{% else %}/{% endif %}">مسح البحث</a>{% endif %}</form>
<div class="filters"><a class="{% if not selected %}on{% endif %}" href="/">الكل</a>{% for c in categories %}<a class="{% if selected==c %}on{% endif %}" href="/category/{{ c|urlencode }}">{{c}}</a>{% endfor %}</div>
<section class="grid">{% for p in products %}<article class="card">{% if p.image_url and p.image_url.startswith('https://') %}<img src="{{p.image_url}}" alt="{{p.name}}" loading="lazy" style="width:100%;height:155px;object-fit:cover;border-radius:12px;margin-bottom:13px;background:#eef1f5">{% else %}<div style="height:95px;border-radius:12px;background:linear-gradient(135deg,#14243d,#345276);display:grid;place-items:center;color:#e6c77f;font-size:34px;margin-bottom:13px">✦</div>{% endif %}<span class="tag">{{p.category}}</span><h3>{{p.name}}</h3><div class="desc">{{p.description or 'منتج رقمي متاح للطلب من متجر GDS.'}}</div><div class="price">{{p.price}} <small>{{p.currency or 'DZD'}}</small></div><a class="btn" href="/product/{{p.id}}">عرض التفاصيل والطلب <span>←</span></a></article>{% else %}<div class="empty">لا توجد منتجات منشورة حالياً.<br>نعمل على إضافة المنتجات قريباً.</div>{% endfor %}</section>
<section class="trust" id="why-gds"><div><i>⌕</i><span><b>تجربة بسيطة</b><small>تصفح واضح وخطوات طلب سهلة.</small></span></div><div><i>✓</i><span><b>مراجعة آمنة للدفع</b><small>لا يتم اعتماد الدفع قبل التحقق الفعلي.</small></span></div><div><i>↗</i><span><b>متابعة الطلب</b><small>تابع حالة طلبك وتسليمك بسهولة.</small></span></div></section>
</main><footer>© {{year}} Global Digital Shop · GDS<br>متجرك للخدمات والمنتجات الرقمية</footer></body></html>"""

PRODUCT_HTML = """<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{{p.name}} | GDS</title><style>body{margin:0;background:#f4f6fa;font-family:Arial;color:#202c40}.box{max-width:650px;margin:7vh auto;background:#fff;padding:28px;border-radius:17px;box-shadow:0 10px 35px #14243b10}.back{color:#94702e;text-decoration:none}.muted{color:#718096;line-height:1.9;font-size:14px}.price{font-size:26px;font-weight:bold;margin:20px 0}.field{display:block;width:100%;padding:13px;margin:9px 0;border:1px solid #dce3ec;border-radius:9px;box-sizing:border-box}button{width:100%;padding:14px;background:#d5a94f;border:0;border-radius:9px;font-weight:bold;font-size:14px}.note{font-size:12px;color:#718096;line-height:1.8}
/* GDS PREMIUM UI LAYER */
:root{--gds-ink:#17243a;--gds-navy:#101b31;--gds-gold:#d9b35f;--gds-muted:#718096;--gds-line:#e7edf4;--gds-bg:#f5f7fb;--gds-shadow:0 12px 34px rgba(16,27,49,.07)}
html{scroll-behavior:smooth}body{font-family:Arial,"Segoe UI",sans-serif!important}a{transition:color .18s,border-color .18s,background .18s}input,select,textarea{font:inherit;max-width:100%;outline:none;transition:border-color .18s,box-shadow .18s}input:focus,select:focus,textarea:focus{border-color:#c8a65b!important;box-shadow:0 0 0 3px #d9b35f22}button{cursor:pointer;transition:transform .18s,filter .18s,box-shadow .18s}button:hover{filter:brightness(1.04);transform:translateY(-1px)}table tr:hover td{background:#fbfcfe}th{font-weight:700!important}
:root{color-scheme:dark}body{margin:0!important;min-height:100vh;background:radial-gradient(ellipse at 50% -10%,#302719 0,transparent 42%),#090b10!important;color:#f3f0e8!important;padding:24px 14px}.box{max-width:760px!important;margin:4vh auto!important;background:linear-gradient(145deg,#191e27,#10141b)!important;color:#f3f0e8!important;padding:clamp(20px,4vw,38px)!important;border:1px solid #343941;border-radius:22px!important;box-shadow:0 24px 70px #0008!important}.back{color:#e3c477!important;font-weight:700}.muted,.note{color:#aab1bc!important;line-height:1.9}.box h1{color:#f3dfaa;font-size:clamp(25px,5vw,36px)}.box h3{color:#e8d6aa;margin-top:27px}.price{color:#f1d58c!important;font-size:30px!important}.field{background:#0e1218!important;color:#f5f2e9!important;border:1px solid #343a44!important;border-radius:11px!important;padding:14px!important;margin:9px 0!important}.field::placeholder{color:#89919d}.box button{background:linear-gradient(135deg,#f5dfa0,#c49a48)!important;color:#17140c!important;border:1px solid #f4dda0!important;border-radius:11px!important;font-weight:900!important;padding:15px!important}.box a:not(.back){color:#e7c979}.box form{margin-top:10px}@media(max-width:560px){.box{margin:12px auto!important;border-radius:17px!important}}
</style></head><body><main class="box"><a class="back" href="/">← العودة للمتجر</a><h1>{{p.name}}</h1><p class="muted">{{p.description or 'منتج رقمي من Global Digital Shop.'}}</p><div class="price">{{p.price}} {{p.currency or 'DZD'}}</div><h3>أضف إلى سلة المشتريات</h3><form method="post" action="/cart/add/{{p.id}}"><input type="hidden" name="_csrf_token" value="{{csrf_token_value}}"><input class="field" type="number" name="quantity" value="1" min="1" max="20" required><button type="submit">🛒 إضافة إلى السلة</button></form><p class="note"><a href="/cart">الانتقال إلى السلة وإتمام الشراء ←</a></p><h3>أو إنشاء طلب مباشر</h3><form method="post"><input type="hidden" name="_csrf_token" value="{{csrf_token_value}}"><input class="field" name="customer_name" placeholder="الاسم الكامل" maxlength="120" value="{{customer_name or ''}}" required><input class="field" name="customer_contact" placeholder="رقم الهاتف أو البريد الإلكتروني" maxlength="180" value="{{customer_email or ''}}" required><select class="field" name="payment_method" required><option value="">اختر وسيلة الدفع</option>{% if (p.currency or 'DZD')=='USD' %}<option value="PayPal">PayPal — USD</option>{% else %}<option value="BaridiMob">BaridiMob — DZD</option>{% endif %}{% if session.get('customer_account_id') %}<option value="GDS Wallet">محفظتي — استخدام الرصيد</option>{% endif %}</select><button type="submit">تأكيد إنشاء الطلب</button></form><p class="note">إنشاء الطلب لا يعني أن الدفع تم. لن يتم اعتماد الدفع أو تسليم المنتج إلا بعد التحقق الفعلي من وصول المبلغ إلى حساب المتجر.</p></main></body></html>"""

ORDER_HTML = """<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>طلبك | GDS</title><style>body{margin:0;background:#f4f6fa;font-family:Arial;color:#202c40}.box{max-width:620px;margin:7vh auto;background:#fff;padding:28px;border-radius:16px}.pill{display:inline-block;background:#fff4dc;color:#8a651e;padding:8px 12px;border-radius:20px;font-size:12px}.muted{color:#718096;line-height:1.9}.btn{display:inline-block;margin-top:18px;color:#98732e}
/* GDS PREMIUM UI LAYER */
:root{--gds-ink:#17243a;--gds-navy:#101b31;--gds-gold:#d9b35f;--gds-muted:#718096;--gds-line:#e7edf4;--gds-bg:#f5f7fb;--gds-shadow:0 12px 34px rgba(16,27,49,.07)}
html{scroll-behavior:smooth}body{font-family:Arial,"Segoe UI",sans-serif!important}a{transition:color .18s,border-color .18s,background .18s}input,select,textarea{font:inherit;max-width:100%;outline:none;transition:border-color .18s,box-shadow .18s}input:focus,select:focus,textarea:focus{border-color:#c8a65b!important;box-shadow:0 0 0 3px #d9b35f22}button{cursor:pointer;transition:transform .18s,filter .18s,box-shadow .18s}button:hover{filter:brightness(1.04);transform:translateY(-1px)}table tr:hover td{background:#fbfcfe}th{font-weight:700!important}</style></head><body><main class="box"><h1>تم تسجيل طلبك بنجاح</h1><div class="pill">رقم الطلب #{{o.id}}</div><h2>{{o.product}}</h2><p>المبلغ المطلوب: <b>{{o.total_amount}} {{o.currency}}</b></p><p>حالة الطلب: <b>{{o.status}}</b></p><p>حالة الدفع: <b>{{o.payment_status}}</b></p><p class="muted">وسيلة الدفع المختارة: {{o.customer_payment_method or 'غير محددة'}}.<br>سيتم التواصل معك عبر بيانات الاتصال التي أدخلتها لتزويدك بتعليمات الدفع. لا ترسل أي كلمة مرور أو رمز تحقق. لا تعتبر صورة الإيصال دليلاً على استلام المتجر للأموال؛ يتم اعتماد الدفع بعد التحقق من الحساب المستلم.</p>{% if o.delivery_content %}<section style="background:#eef8f1;border:1px solid #cfe8d6;padding:16px;border-radius:12px;margin-top:18px"><h3>🎉 بيانات التسليم</h3><p style="white-space:pre-wrap;line-height:1.9">{{o.delivery_content}}</p></section>{% endif %}<p class="muted">احتفظ بهذا الرابط لمتابعة طلبك لاحقاً.</p><a class="btn" href="/">العودة إلى المتجر</a></main></body></html>"""

def _render_storefront(category=""):
    category = (category or "").strip()
    search_query = request.args.get("q", "").strip()[:100]
    con = db()
    try:
        with con.cursor() as cur:
            categories = CATEGORIES[:]
            if category and category not in categories:
                abort(404)
            sql = "SELECT id,name,category,price,currency,description,image_url FROM products WHERE active=TRUE"
            params = []
            if category:
                sql += " AND category=%s"
                params.append(category)
            if search_query:
                sql += " AND (name ILIKE %s OR COALESCE(description,'') ILIKE %s)"
                pattern = "%" + search_query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
                params.extend([pattern, pattern])
            sql += " ORDER BY id DESC LIMIT 120"
            cur.execute(sql, tuple(params))
            products = cur.fetchall()
        return render_template_string(
            STOREFRONT_HTML, products=products, categories=categories,
            selected=category, search_query=search_query,
            year=datetime.now().year,
            cart_count=sum(int(v) for v in session.get("gds_cart", {}).values()),
            customer_name=session.get("customer_name")
        )
    finally:
        con.close()


@app.route("/")
def storefront():
    return _render_storefront(request.args.get("category", ""))


@app.route("/category/<path:category>")
def storefront_category(category):
    return _render_storefront(category)

@app.route("/product/<int:product_id>", methods=["GET", "POST"])
def public_product(product_id):
    con = db()
    try:
        with con.cursor() as cur:
            cur.execute("SELECT * FROM products WHERE id=%s AND active=TRUE", (product_id,))
            product = cur.fetchone()
            if not product:
                abort(404)
            if not session.get("_csrf_token"):
                session["_csrf_token"] = secrets.token_urlsafe(32)
            if request.method == "POST":
                name = request.form.get("customer_name", "").strip()[:120]
                contact = request.form.get("customer_contact", "").strip()[:180]
                method = request.form.get("payment_method", "").strip()
                currency = product.get("currency") or "DZD"
                expected_method = "PayPal" if currency == "USD" else "BaridiMob"
                use_wallet = method == "GDS Wallet"
                account_id = session.get("customer_account_id")
                if not name or not contact or (method != expected_method and not use_wallet):
                    return "تحقق من بيانات الطلب وطريقة الدفع.", 400
                if use_wallet and not account_id:
                    return redirect("/login?next=" + request.path)
                total = money(product["price"])
                if total <= 0:
                    return "هذا المنتج غير متاح للطلب حالياً.", 400
                wallet = None
                if use_wallet:
                    cur.execute("""INSERT INTO customer_wallet_accounts(customer_account_id,currency,balance)
                        VALUES(%s,%s,0) ON CONFLICT(customer_account_id,currency) DO NOTHING""", (account_id,currency))
                    cur.execute("""SELECT id,balance FROM customer_wallet_accounts
                        WHERE customer_account_id=%s AND currency=%s FOR UPDATE""", (account_id,currency))
                    wallet = cur.fetchone()
                    if not wallet or wallet["balance"] < total:
                        return "رصيد محفظتك غير كافٍ. اشحن محفظتك أو اختر طريقة دفع أخرى.", 400
                    cur.execute("UPDATE customer_wallet_accounts SET balance=balance-%s,updated_at=CURRENT_TIMESTAMP WHERE id=%s", (total,wallet["id"]))
                # Avoid duplicate orders caused by a double tap or browser resubmission.
                cur.execute("""SELECT id,customer_token FROM orders
                    WHERE user_id LIKE 'web:%' AND product=%s AND customer_contact=%s
                    AND payment_status='غير مدفوع'
                    AND created_at > CURRENT_TIMESTAMP - INTERVAL '2 minutes'
                    ORDER BY id DESC LIMIT 1""", (product["name"], contact))
                duplicate = cur.fetchone()
                if duplicate:
                    return redirect(f"/order/{duplicate['id']}?token={duplicate['customer_token']}")
                token = secrets.token_urlsafe(32)
                cur.execute("""INSERT INTO orders(user_id,username,product,total_amount,amount_paid,payment_status,currency,customer_name,customer_contact,customer_token,customer_payment_method,customer_account_id) VALUES(%s,%s,%s,%s,0,'غير مدفوع',%s,%s,%s,%s,%s,%s) RETURNING id""", ("web:" + secrets.token_hex(12), None, product["name"], total, currency, name, contact, token, method, session.get("customer_account_id")))
                order_id = cur.fetchone()["id"]
                if use_wallet:
                    wallet_ref = f"wallet-order:{order_id}"
                    cur.execute("""INSERT INTO customer_wallet_transactions(wallet_account_id,transaction_type,amount,reference,description)
                        VALUES(%s,'شراء',%s,%s,%s)""", (wallet["id"],total,wallet_ref,f"شراء المنتج {product['name']} — الطلب #{order_id}"))
                    cur.execute("""UPDATE orders SET amount_paid=%s,verified_amount_paid=%s,payment_status='مدفوع بالكامل',payment_method='GDS Wallet',payment_reference=%s,payment_updated_at=CURRENT_TIMESTAMP WHERE id=%s""", (total,total,wallet_ref,order_id))
                    cur.execute("""INSERT INTO payment_transactions(order_id,amount,payment_method,payment_reference,currency,verified,verified_at,verified_by)
                        VALUES(%s,%s,'GDS Wallet',%s,%s,TRUE,CURRENT_TIMESTAMP,'wallet-system')""", (order_id,total,wallet_ref,currency))
                con.commit()
                if ADMIN_CHAT_ID:
                    send(ADMIN_CHAT_ID, f"🛒 طلب موقع جديد #{order_id}\nالمنتج: {product['name']}\nالزبون: {name}\nالتواصل: {contact}\nالمبلغ: {total} {currency}\nالدفع: {method}")
                return redirect(f"/order/{order_id}?token={token}")
        return render_template_string(PRODUCT_HTML, p=product, csrf_token_value=session.get("_csrf_token", ""), customer_name=session.get("customer_name"), customer_email=session.get("customer_email"))
    except Exception:
        con.rollback()
        app.logger.exception("Public product/order error")
        raise
    finally:
        con.close()

@app.route("/order/<int:order_id>")
def public_order(order_id):
    token = request.args.get("token", "")
    if len(token) < 30:
        abort(404)
    con = db()
    try:
        with con.cursor() as cur:
            cur.execute("""SELECT o.id,o.product,o.total_amount,o.currency,o.status,o.payment_status,
                o.customer_payment_method,
                CASE WHEN o.verified_amount_paid >= COALESCE(o.total_amount,0)
                          AND d.status='تم الإرسال' THEN d.delivery_content ELSE NULL END AS delivery_content
                FROM orders o LEFT JOIN deliveries d ON d.order_id=o.id
                WHERE o.id=%s AND o.customer_token=%s""", (order_id, token))
            order = cur.fetchone()
        if not order:
            abort(404)
        return render_template_string(ORDER_HTML, o=order)
    finally:
        con.close()

# =====================================================
# CUSTOMER ACCOUNTS, CART AND CHECKOUT
# =====================================================

AUTH_HTML = r"""<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{{title}} | GDS</title><style>
*{box-sizing:border-box}body{margin:0;background:linear-gradient(135deg,#0e1a30,#203b5e);font-family:Arial,"Segoe UI",sans-serif;color:#17243a;min-height:100vh;display:grid;place-items:center;padding:20px}.panel{width:min(100%,470px);background:#fff;border-radius:22px;padding:30px;box-shadow:0 24px 70px #0003}.logo{font-weight:900;color:#15233b;letter-spacing:1px}.logo span{color:#c69b43}h1{font-size:25px;margin:25px 0 8px}.muted{color:#748196;font-size:13px;line-height:1.8}.field{width:100%;padding:14px;margin:8px 0;border:1px solid #dce3ec;border-radius:11px;font:inherit}.btn{width:100%;border:0;border-radius:11px;padding:14px;background:linear-gradient(135deg,#f4d991,#d6aa4e);font-weight:800;margin-top:10px;cursor:pointer}.link{color:#96702c;text-decoration:none;font-weight:bold}.err{background:#fff0ef;color:#a33;padding:10px;border-radius:9px;font-size:13px}.back{display:block;margin-top:20px;color:#65748a;text-decoration:none;font-size:13px}.social{display:flex;flex-direction:column;gap:10px;margin:18px 0}.social a{display:block;text-align:center;text-decoration:none;border:1px solid #dce3ec;border-radius:11px;padding:13px;color:#17243a;font-weight:700;background:#fff}.social a.apple{background:#111;color:#fff;border-color:#111}.or{display:flex;align-items:center;gap:10px;color:#98a2b3;font-size:12px;margin:15px 0}.or:before,.or:after{content:"";height:1px;background:#e6ebf1;flex:1}
</style></head><body><main class="panel"><div class="logo">GLOBAL DIGITAL <span>SHOP</span></div><h1>{{title}}</h1><p class="muted">{{subtitle}}</p>{% if error %}<div class="err">{{error}}</div>{% endif %}<form method="post"><input type="hidden" name="_csrf_token" value="{{csrf_token_value}}">{% if mode=='register' %}<input class="field" name="full_name" placeholder="الاسم الكامل" maxlength="120" required>{% endif %}<input class="field" type="email" name="email" placeholder="البريد الإلكتروني" maxlength="180" autocomplete="email" required>{% if mode=='register' %}<input class="field" name="phone" placeholder="رقم الهاتف (اختياري)" maxlength="40">{% endif %}<input class="field" type="password" name="password" placeholder="كلمة المرور" minlength="10" autocomplete="{{'new-password' if mode=='register' else 'current-password'}}" required>{% if mode=='register' %}<input class="field" type="password" name="confirm_password" placeholder="تأكيد كلمة المرور" minlength="10" required>{% endif %}<button class="btn" type="submit">{{'إنشاء الحساب' if mode=='register' else 'تسجيل الدخول'}}</button></form>{% if google_enabled or apple_enabled %}<div class="or">أو تابع باستخدام</div><div class="social">{% if google_enabled %}<a href="/auth/google">🌐 المتابعة باستخدام Google</a>{% endif %}{% if apple_enabled %}<a class="apple" href="/auth/apple"> المتابعة باستخدام Apple</a>{% endif %}</div>{% endif %}<p class="muted">{% if mode=='register' %}لديك حساب؟ <a class="link" href="/login">سجّل الدخول</a>{% else %}ليس لديك حساب؟ <a class="link" href="/register">أنشئ حساباً جديداً</a>{% endif %}</p><a class="back" href="/">← العودة إلى المتجر</a></main></body></html>"""

CART_HTML = r"""<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>سلة المشتريات | GDS</title><style>
*{box-sizing:border-box}body{margin:0;background:#f4f6fa;color:#17243a;font-family:Arial,"Segoe UI",sans-serif}.wrap{max-width:900px;margin:35px auto;padding:0 16px}.panel{background:#fff;border:1px solid #e5eaf1;border-radius:18px;padding:22px;margin:14px 0;box-shadow:0 10px 30px #13233b08}.row{display:flex;justify-content:space-between;align-items:center;gap:12px;border-bottom:1px solid #edf0f4;padding:15px 0}.field{width:100%;padding:13px;border:1px solid #dce3ec;border-radius:10px;margin:7px 0;font:inherit}.btn{border:0;border-radius:10px;padding:13px 18px;background:#d9b35f;color:#17243a;font-weight:bold;cursor:pointer}.danger{background:#fff0ef;color:#a33}.muted{color:#718096;font-size:13px;line-height:1.8}.total{font-size:23px;font-weight:900}.grid{display:grid;grid-template-columns:1fr 1fr;gap:12px}@media(max-width:600px){.grid{grid-template-columns:1fr}.row{align-items:flex-start}}
</style></head><body><main class="wrap"><a href="/">← متابعة التسوق</a><h1>سلة المشتريات 🛒</h1>{% if items %}<section class="panel">{% for item in items %}<div class="row"><div><b>{{item.name}}</b><div class="muted">{{item.category}} · {{item.price}} {{item.currency}}</div><div class="muted">الكمية: {{item.quantity}}</div></div><form method="post" action="/cart/remove/{{item.id}}"><input type="hidden" name="_csrf_token" value="{{csrf_token_value}}"><button class="btn danger">إزالة</button></form></div>{% endfor %}<p class="muted">يتم إتمام الطلبات حسب العملة. لا يمكن جمع عملات مختلفة في عملية دفع واحدة.</p><div class="total">الإجمالي: {{total}} {{currency}}</div></section><section class="panel"><h2>بيانات إتمام الطلب</h2><form method="post" action="/checkout"><input type="hidden" name="_csrf_token" value="{{csrf_token_value}}"><div class="grid"><input class="field" name="customer_name" placeholder="الاسم الكامل" maxlength="120" value="{{customer_name or ''}}" required><input class="field" name="customer_contact" placeholder="البريد الإلكتروني أو الهاتف" maxlength="180" value="{{customer_email or ''}}" required></div><select class="field" name="payment_method" required><option value="">اختر وسيلة الدفع</option>{% if currency=='USD' %}<option value="PayPal">PayPal — USD</option>{% else %}<option value="BaridiMob">BaridiMob — DZD</option>{% endif %}{% if session.get('customer_account_id') %}<option value="GDS Wallet">محفظتي — استخدام الرصيد المتاح</option>{% endif %}</select><button class="btn" type="submit">تأكيد الطلب</button></form><p class="muted">لن يتم اعتماد الدفع أو تسليم المنتجات إلا بعد التحقق الفعلي من وصول الأموال.</p></section>{% else %}<section class="panel"><h2>سلتك فارغة حالياً</h2><p class="muted">تصفح المنتجات وأضف ما تحتاجه إلى السلة.</p><a href="/">اكتشف المنتجات</a></section>{% endif %}</main></body></html>"""

ACCOUNT_HTML = r"""<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>حسابي | GDS</title><style>
*{box-sizing:border-box}body{margin:0;background:#f4f6fa;color:#17243a;font-family:Arial,"Segoe UI",sans-serif}.wrap{max-width:1120px;margin:28px auto;padding:0 15px}.top{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}.brand{font-weight:900;letter-spacing:.4px}.brand span{color:#c69b43}.muted{color:#718096;font-size:13px;line-height:1.8}.panel{background:#fff;border:1px solid #e5eaf1;border-radius:17px;padding:20px;margin:14px 0;box-shadow:0 9px 28px #13233b08;overflow:hidden}.stats{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin:18px 0}.stat{background:linear-gradient(145deg,#fff,#f8fafc);border:1px solid #e5eaf1;border-radius:15px;padding:17px}.stat small{display:block;color:#718096;margin-bottom:9px}.stat strong{font-size:23px}.actions{display:flex;gap:10px;flex-wrap:wrap}.btn,.action{display:inline-block;border:0;border-radius:10px;padding:11px 16px;background:#d9b35f;color:#17243a;font-weight:bold;text-decoration:none;cursor:pointer}.action.dark{background:#142743;color:#fff}.table-wrap{overflow-x:auto}.table{width:100%;border-collapse:collapse;min-width:650px}.table td,.table th{text-align:right;padding:13px 11px;border-bottom:1px solid #edf0f4;font-size:13px;white-space:nowrap}.table th{color:#718096;background:#fafbfd}.pill{display:inline-block;background:#fff3d9;color:#86631f;border-radius:20px;padding:6px 10px}.pill.ok{background:#e8f7ee;color:#237447}.pill.bad{background:#fff0ef;color:#a33}.empty{padding:18px;background:#fafbfd;border-radius:11px;color:#718096}.section-head{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}.logout{display:inline}.logout button{font:inherit}@media(max-width:800px){.stats{grid-template-columns:repeat(2,minmax(0,1fr))}}@media(max-width:440px){.stats{grid-template-columns:1fr 1fr}.stat{padding:13px}.stat strong{font-size:18px}.panel{padding:15px}}
</style></head><body><main class="wrap"><div class="top"><div class="brand">GLOBAL DIGITAL <span>SHOP</span></div><div class="actions"><a class="action dark" href="/">المتجر</a><a class="action" href="/cart">السلة</a><form class="logout" method="post" action="/logout"><input type="hidden" name="_csrf_token" value="{{csrf_token_value}}"><button class="action" type="submit">تسجيل الخروج</button></form></div></div>
<section class="panel"><h1>مرحباً، {{customer.full_name}}</h1><p class="muted">{{customer.email}} · عضو منذ {{customer.created_at}}</p><p class="muted">تابع طلباتك ومدفوعاتك ورصيد محفظتك الخاصة داخل متجر GDS. الرصيد مخصص للشراء داخل المتجر فقط ولا يمكن تحويله إلى زبون آخر أو سحبه نقداً.</p></section>
<section class="panel"><div class="section-head"><h2>محفظتي</h2><a class="action" href="/wallet/deposit">＋ شحن الرصيد</a></div><div class="stats"><div class="stat"><small>الرصيد بالدينار الجزائري</small><strong>{{wallet_balances.DZD}} DZD</strong></div><div class="stat"><small>الرصيد بالدولار</small><strong>{{wallet_balances.USD}} USD</strong></div></div><p class="muted">يمكن استخدام الرصيد المتاح لإتمام مشترياتك بالعملة نفسها. تتم إضافة الإيداعات بعد تحقق الإدارة من وصول الأموال.</p>{% if wallet_transactions %}<div class="table-wrap"><table class="table"><tr><th>العملية</th><th>المبلغ</th><th>التفاصيل</th><th>التاريخ</th></tr>{% for wt in wallet_transactions %}<tr><td>{{wt.transaction_type}}</td><td>{{wt.amount}} {{wt.currency}}</td><td>{{wt.description or wt.reference}}</td><td>{{wt.created_at}}</td></tr>{% endfor %}</table></div>{% else %}<div class="empty">لا توجد حركات في المحفظة بعد.</div>{% endif %}</section>
<section class="stats"><div class="stat"><small>إجمالي الطلبات</small><strong>{{stats.order_count}}</strong></div><div class="stat"><small>طلبات قيد المعالجة</small><strong>{{stats.pending_count}}</strong></div><div class="stat"><small>مدفوعات مؤكدة — DZD</small><strong>{{stats.paid_dzd}}</strong></div><div class="stat"><small>مدفوعات مؤكدة — USD</small><strong>{{stats.paid_usd}}</strong></div></section>
<section class="panel"><div class="section-head"><h2>طلباتي</h2><a href="/" class="action">تصفح المنتجات</a></div>{% if orders %}<div class="table-wrap"><table class="table"><tr><th>رقم الطلب</th><th>المنتج</th><th>المبلغ</th><th>حالة الطلب</th><th>حالة الدفع</th><th>التاريخ</th></tr>{% for o in orders %}<tr><td>#{{o.id}}</td><td>{{o.product}}</td><td>{{o.total_amount or '—'}} {{o.currency}}</td><td><span class="pill">{{o.status}}</span></td><td>{{o.payment_status}}</td><td>{{o.created_at}}</td></tr>{% endfor %}</table></div>{% else %}<div class="empty">لا توجد طلبات مرتبطة بهذا الحساب بعد. ابدأ التسوق الآن.</div>{% endif %}</section>
<section class="panel"><div class="section-head"><h2>سجل المدفوعات المؤكدة</h2><span class="muted">تظهر هنا العمليات التي تحققت منها الإدارة فقط.</span></div>{% if payments %}<div class="table-wrap"><table class="table"><tr><th>رقم العملية</th><th>رقم الطلب</th><th>المبلغ</th><th>الوسيلة</th><th>مرجع الدفع</th><th>تاريخ التأكيد</th></tr>{% for p in payments %}<tr><td>#{{p.id}}</td><td>#{{p.order_id}}</td><td>{{p.amount}} {{p.currency}}</td><td>{{p.payment_method or '—'}}</td><td>{{p.payment_reference or '—'}}</td><td>{{p.verified_at or p.created_at}}</td></tr>{% endfor %}</table></div>{% else %}<div class="empty">لا توجد مدفوعات مؤكدة مرتبطة بطلبات هذا الحساب حتى الآن.</div>{% endif %}</section>
<section class="panel"><div class="section-head"><h2>طلبات شحن المحفظة</h2><a href="/wallet/deposit" class="action">طلب شحن جديد</a></div>{% if deposits %}<div class="table-wrap"><table class="table"><tr><th>رقم الطلب</th><th>الوسيلة</th><th>المبلغ</th><th>الحالة</th><th>مرجع العميل</th><th>ملاحظات الإدارة</th><th>التاريخ</th></tr>{% for d in deposits %}<tr><td>#{{d.id}}</td><td>{{d.provider}}</td><td>{{d.amount}} {{d.currency}}</td><td>{% if d.status=='approved' %}<span class="pill ok">معتمد</span>{% elif d.status=='rejected' %}<span class="pill bad">مرفوض</span>{% else %}<span class="pill">قيد المراجعة</span>{% endif %}</td><td>{{d.customer_reference or '—'}}</td><td>{{d.admin_note or '—'}}</td><td>{{d.created_at}}</td></tr>{% endfor %}</table></div>{% else %}<div class="empty">لا توجد طلبات شحن مرتبطة بحسابك. يمكنك إرسال طلب شحن عند الحاجة.</div>{% endif %}<p class="muted">لا تتم إضافة أي مبلغ بمجرد إرسال الطلب. تعتمد الإدارة الطلب بعد التحقق من وصول الأموال فعلياً إلى حساب المتجر.</p></section>
<section class="panel"><div class="actions"><a class="action dark" href="/wallet/deposit">شحن المحفظة</a><a class="action" href="/cart">سلة المشتريات</a></div></section></main></body></html>"""


def _ensure_csrf():
    if not session.get("_csrf_token"):
        session["_csrf_token"] = secrets.token_urlsafe(32)


def _auth_page(mode, error=None):
    _ensure_csrf()
    register = mode == "register"
    return render_template_string(AUTH_HTML, mode=mode, title="إنشاء حساب جديد" if register else "تسجيل الدخول", subtitle="أنشئ حسابك لمتابعة مشترياتك وطلباتك من مكان واحد." if register else "سجّل الدخول للوصول إلى حسابك وطلباتك.", error=error, csrf_token_value=session.get("_csrf_token", ""), google_enabled=bool(GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET), apple_enabled=bool(APPLE_CLIENT_ID and APPLE_TEAM_ID and APPLE_KEY_ID and APPLE_PRIVATE_KEY))


@app.route("/register", methods=["GET", "POST"])
def customer_register():
    if session.get("customer_account_id"):
        return redirect("/account")
    if request.method == "GET":
        return _auth_page("register")
    full_name = request.form.get("full_name", "").strip()[:120]
    email = request.form.get("email", "").strip().lower()[:180]
    phone = request.form.get("phone", "").strip()[:40]
    password = request.form.get("password", "")
    confirm = request.form.get("confirm_password", "")
    if not full_name or "@" not in email or len(password) < 10 or password != confirm:
        return _auth_page("register", "تحقق من البيانات. كلمة المرور يجب ألا تقل عن 10 أحرف ويجب أن يتطابق التأكيد."), 400
    con = db()
    try:
        with con.cursor() as cur:
            cur.execute("SELECT id FROM customer_accounts WHERE LOWER(email)=LOWER(%s)", (email,))
            if cur.fetchone():
                return _auth_page("register", "هذا البريد مسجل مسبقاً. سجّل الدخول بدلاً من إنشاء حساب جديد."), 409
            cur.execute("INSERT INTO customer_accounts(full_name,email,password_hash,phone) VALUES(%s,%s,%s,%s) RETURNING id", (full_name,email,generate_password_hash(password),phone or None))
            account_id = cur.fetchone()["id"]
        con.commit()
        saved_cart = session.get("gds_cart", {})
        session.clear()
        if saved_cart:
            session["gds_cart"] = saved_cart
        session.permanent = True
        session["customer_account_id"] = account_id
        session["customer_name"] = full_name
        session["customer_email"] = email
        session["_csrf_token"] = secrets.token_urlsafe(32)
        return redirect("/account")
    except Exception:
        con.rollback()
        app.logger.exception("Customer registration failed")
        return "تعذر إنشاء الحساب حالياً. حاول مرة أخرى.", 500
    finally:
        con.close()


# =====================================================
# GOOGLE / APPLE CUSTOMER SIGN-IN
# =====================================================

def _finish_oauth_customer(provider, claims):
    email = str(claims.get("email") or "").strip().lower()[:180]
    subject = str(claims.get("sub") or "").strip()
    verified = claims.get("email_verified", False)
    if isinstance(verified, str):
        verified = verified.lower() == "true"
    if not subject or not email or not verified or "@" not in email:
        raise ValueError("تعذر التحقق من البريد الإلكتروني لدى مزود تسجيل الدخول.")

    display_name = str(claims.get("name") or "").strip()[:120]
    if not display_name:
        display_name = email.split("@", 1)[0][:120] or "GDS Customer"

    con = db()
    try:
        with con.cursor() as cur:
            cur.execute("""
                SELECT a.* FROM customer_oauth_identities i
                JOIN customer_accounts a ON a.id=i.customer_account_id
                WHERE i.provider=%s AND i.provider_subject=%s AND a.is_active=TRUE
            """, (provider, subject))
            account = cur.fetchone()

            if not account:
                # Link to an existing account only when the provider has verified this exact email.
                cur.execute("SELECT * FROM customer_accounts WHERE LOWER(email)=LOWER(%s) AND is_active=TRUE", (email,))
                account = cur.fetchone()
                if not account:
                    random_password = generate_password_hash(secrets.token_urlsafe(48))
                    cur.execute("""
                        INSERT INTO customer_accounts(full_name,email,password_hash)
                        VALUES(%s,%s,%s) RETURNING *
                    """, (display_name, email, random_password))
                    account = cur.fetchone()
                cur.execute("""
                    INSERT INTO customer_oauth_identities(customer_account_id,provider,provider_subject,provider_email)
                    VALUES(%s,%s,%s,%s)
                    ON CONFLICT(provider,provider_subject) DO NOTHING
                """, (account["id"], provider, subject, email))

            cur.execute("UPDATE customer_accounts SET last_login_at=CURRENT_TIMESTAMP WHERE id=%s", (account["id"],))
        con.commit()
        saved_cart = session.get("gds_cart", {})
        next_url = session.pop("oauth_next", "/account")
        if not isinstance(next_url, str) or not next_url.startswith("/") or next_url.startswith("//"):
            next_url = "/account"
        session.clear()
        if saved_cart:
            session["gds_cart"] = saved_cart
        session.permanent = True
        session["customer_account_id"] = account["id"]
        session["customer_name"] = account["full_name"]
        session["customer_email"] = account["email"]
        session["_csrf_token"] = secrets.token_urlsafe(32)
        return redirect(next_url)
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


@app.route("/auth/<provider>")
def customer_oauth_start(provider):
    if provider not in ("google", "apple"):
        abort(404)
    if provider == "google" and not (GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET):
        return "تسجيل Google غير مفعّل بعد. أكمل إعداد مفاتيح Google في Render.", 503
    if provider == "apple" and not (APPLE_CLIENT_ID and APPLE_TEAM_ID and APPLE_KEY_ID and APPLE_PRIVATE_KEY):
        return "تسجيل Apple غير مفعّل بعد. أكمل إعداد مفاتيح Apple في Render.", 503
    next_url = request.args.get("next", "/account")
    if not next_url.startswith("/") or next_url.startswith("//"):
        next_url = "/account"
    session["oauth_next"] = next_url
    nonce = secrets.token_urlsafe(24)
    session[f"oauth_nonce_{provider}"] = nonce
    redirect_uri = f"{OAUTH_BASE_URL}/auth/{provider}/callback"
    return oauth.create_client(provider).authorize_redirect(redirect_uri, nonce=nonce)


@app.route("/auth/<provider>/callback", methods=["GET"])
def customer_oauth_callback(provider):
    if provider not in ("google", "apple"):
        abort(404)
    nonce = session.pop(f"oauth_nonce_{provider}", None)
    if not nonce:
        return redirect("/login?oauth_error=state")
    try:
        client = oauth.create_client(provider)
        token = client.authorize_access_token()
        claims = client.parse_id_token(token, nonce=nonce)
        return _finish_oauth_customer(provider, claims)
    except ValueError as exc:
        app.logger.warning("OAuth verification rejected (%s): %s", provider, exc)
        return _auth_page("login", str(exc)), 400
    except Exception:
        app.logger.exception("Customer OAuth callback failed (%s)", provider)
        return _auth_page("login", "تعذر إكمال تسجيل الدخول. تحقق من إعدادات المزود ثم حاول مجدداً."), 400


CUSTOMER_LOGIN_FAILURES = {}


@app.route("/login", methods=["GET", "POST"])
def customer_login():
    if session.get("customer_account_id"):
        return redirect("/account")
    if request.method == "GET":
        return _auth_page("login")
    ip = client_ip()
    now = time.time()
    failures = [stamp for stamp in CUSTOMER_LOGIN_FAILURES.get(ip, []) if now - stamp < LOGIN_WINDOW_SECONDS]
    CUSTOMER_LOGIN_FAILURES[ip] = failures
    if len(failures) >= MAX_LOGIN_ATTEMPTS:
        return _auth_page("login", "محاولات كثيرة. انتظر 15 دقيقة ثم حاول مجدداً."), 429
    email = request.form.get("email", "").strip().lower()[:180]
    password = request.form.get("password", "")
    con = db()
    try:
        with con.cursor() as cur:
            cur.execute("SELECT * FROM customer_accounts WHERE LOWER(email)=LOWER(%s) AND is_active=TRUE", (email,))
            account = cur.fetchone()
            if not account or not check_password_hash(account["password_hash"], password):
                failures.append(now)
                CUSTOMER_LOGIN_FAILURES[ip] = failures
                return _auth_page("login", "البريد الإلكتروني أو كلمة المرور غير صحيحة."), 401
            CUSTOMER_LOGIN_FAILURES.pop(ip, None)
            cur.execute("UPDATE customer_accounts SET last_login_at=CURRENT_TIMESTAMP WHERE id=%s", (account["id"],))
        con.commit()
        saved_cart = session.get("gds_cart", {})
        session.clear()
        if saved_cart:
            session["gds_cart"] = saved_cart
        session.permanent = True
        session["customer_account_id"] = account["id"]
        session["customer_name"] = account["full_name"]
        session["customer_email"] = account["email"]
        session["_csrf_token"] = secrets.token_urlsafe(32)
        return redirect("/account")
    except Exception:
        con.rollback()
        app.logger.exception("Customer login failed")
        return "تعذر تسجيل الدخول حالياً.", 500
    finally:
        con.close()


@app.route("/logout", methods=["POST"])
def customer_logout():
    session.clear()
    return redirect("/")


@app.route("/account")
def customer_account():
    account_id = session.get("customer_account_id")
    if not account_id:
        return redirect("/login?next=/account")
    con = db()
    try:
        with con.cursor() as cur:
            cur.execute("SELECT id,full_name,email,created_at FROM customer_accounts WHERE id=%s AND is_active=TRUE", (account_id,))
            customer = cur.fetchone()
            if not customer:
                session.clear()
                return redirect("/login")

            cur.execute("""
                SELECT id,product,total_amount,currency,status,payment_status,created_at
                FROM orders WHERE customer_account_id=%s
                ORDER BY created_at DESC LIMIT 100
            """, (account_id,))
            orders = cur.fetchall()

            cur.execute("""
                SELECT COUNT(*) AS order_count,
                       COUNT(*) FILTER (WHERE LOWER(COALESCE(status,'')) IN
                           ('جديد','قيد المعالجة','قيد التنفيذ','processing','pending')) AS pending_count
                FROM orders WHERE customer_account_id=%s
            """, (account_id,))
            stats = cur.fetchone() or {"order_count": 0, "pending_count": 0}

            cur.execute("""
                SELECT COALESCE(SUM(pt.amount) FILTER (WHERE pt.currency='DZD'),0) AS paid_dzd,
                       COALESCE(SUM(pt.amount) FILTER (WHERE pt.currency='USD'),0) AS paid_usd
                FROM payment_transactions pt
                JOIN orders o ON o.id=pt.order_id
                WHERE o.customer_account_id=%s AND pt.verified=TRUE
            """, (account_id,))
            totals = cur.fetchone() or {}
            stats["paid_dzd"] = totals.get("paid_dzd") or 0
            stats["paid_usd"] = totals.get("paid_usd") or 0

            cur.execute("""
                SELECT pt.id,pt.order_id,pt.amount,pt.currency,pt.payment_method,
                       pt.payment_reference,pt.created_at,pt.verified_at
                FROM payment_transactions pt
                JOIN orders o ON o.id=pt.order_id
                WHERE o.customer_account_id=%s AND pt.verified=TRUE
                ORDER BY COALESCE(pt.verified_at,pt.created_at) DESC LIMIT 100
            """, (account_id,))
            payments = cur.fetchall()

            cur.execute("""
                SELECT id,provider,currency,amount,customer_reference,status,admin_note,created_at
                FROM wallet_deposit_requests
                WHERE customer_account_id=%s
                ORDER BY created_at DESC LIMIT 100
            """, (account_id,))
            deposits = cur.fetchall()

            cur.execute("""
                SELECT currency,balance FROM customer_wallet_accounts
                WHERE customer_account_id=%s
            """, (account_id,))
            wallet_balances = {"DZD": Decimal("0.00"), "USD": Decimal("0.00")}
            for wallet_row in cur.fetchall():
                wallet_balances[wallet_row["currency"]] = wallet_row["balance"]

            cur.execute("""
                SELECT t.transaction_type,t.amount,t.reference,t.description,t.created_at,a.currency
                FROM customer_wallet_transactions t
                JOIN customer_wallet_accounts a ON a.id=t.wallet_account_id
                WHERE a.customer_account_id=%s
                ORDER BY t.created_at DESC LIMIT 100
            """, (account_id,))
            wallet_transactions = cur.fetchall()

        return render_template_string(
            ACCOUNT_HTML, customer=customer, orders=orders, stats=stats,
            payments=payments, deposits=deposits, wallet_balances=wallet_balances,
            wallet_transactions=wallet_transactions,
            csrf_token_value=session.get("_csrf_token", "")
        )
    finally:
        con.close()


@app.route("/cart")
def customer_cart():
    _ensure_csrf()
    cart = session.get("gds_cart", {})
    ids = [int(k) for k,v in cart.items() if str(v).isdigit() and int(v)>0][:30]
    items=[]
    con=db()
    try:
        if ids:
            with con.cursor() as cur:
                cur.execute("SELECT id,name,category,price,currency FROM products WHERE active=TRUE AND id=ANY(%s) ORDER BY id", (ids,))
                rows=cur.fetchall()
            for row in rows:
                qty=min(20,max(1,int(cart.get(str(row["id"]),1))))
                row["quantity"]=qty
                row["line_total"]=money(row["price"])*qty
                items.append(row)
        currencies={x["currency"] or "DZD" for x in items}
        if len(currencies)>1:
            # Defensive: cart mutations enforce one currency; clear stale mixed carts.
            session["gds_cart"]={}
            items=[]
            currencies=set()
        currency=next(iter(currencies),"DZD")
        total=sum((x["line_total"] for x in items),Decimal("0.00"))
        return render_template_string(CART_HTML,items=items,total=total,currency=currency,customer_name=session.get("customer_name"),customer_email=session.get("customer_email"),csrf_token_value=session.get("_csrf_token", ""))
    finally:
        con.close()


@app.route("/cart/add/<int:product_id>", methods=["POST"])
def cart_add(product_id):
    try:
        qty=int(request.form.get("quantity", "1"))
    except ValueError:
        return "الكمية غير صحيحة.",400
    if qty<1 or qty>20:
        return "الكمية يجب أن تكون بين 1 و20.",400
    con=db()
    try:
        with con.cursor() as cur:
            cur.execute("SELECT id,currency FROM products WHERE id=%s AND active=TRUE",(product_id,))
            product=cur.fetchone()
            if not product: abort(404)
        cart=session.get("gds_cart",{})
        existing_currency=None
        if cart:
            with con.cursor() as cur:
                cur.execute("SELECT DISTINCT currency FROM products WHERE active=TRUE AND id=ANY(%s)",[int(k) for k in cart.keys() if str(k).isdigit()])
                currencies={r["currency"] or "DZD" for r in cur.fetchall()}
                existing_currency=next(iter(currencies),None) if len(currencies)<=1 else "MIXED"
        new_currency=product["currency"] or "DZD"
        if existing_currency and existing_currency not in (new_currency,):
            return "السلة تحتوي منتجات بعملة مختلفة. أتمم الطلب الحالي أولاً ثم أنشئ سلة جديدة.",400
        cart[str(product_id)]=min(20,int(cart.get(str(product_id),0))+qty)
        session["gds_cart"]=cart
        return redirect("/cart")
    finally:
        con.close()


@app.route("/cart/remove/<int:product_id>", methods=["POST"])
def cart_remove(product_id):
    cart=session.get("gds_cart",{})
    cart.pop(str(product_id),None)
    session["gds_cart"]=cart
    return redirect("/cart")


@app.route("/checkout", methods=["POST"])
def customer_checkout():
    cart=session.get("gds_cart",{})
    if not cart:
        return redirect("/cart")
    name=request.form.get("customer_name","").strip()[:120]
    contact=request.form.get("customer_contact","").strip()[:180]
    method=request.form.get("payment_method","").strip()
    if not name or not contact:
        return "أدخل الاسم ووسيلة التواصل.",400
    account_id=session.get("customer_account_id")
    con=db()
    try:
        created=[]
        with con.cursor() as cur:
            ids=[int(k) for k,v in cart.items() if str(k).isdigit() and str(v).isdigit() and 1<=int(v)<=20]
            if not ids: return redirect("/cart")
            cur.execute("SELECT id,name,price,currency,active FROM products WHERE id=ANY(%s) AND active=TRUE",(ids,))
            products=cur.fetchall()
            if len(products)!=len(ids): return "تغيرت المنتجات في السلة. أعد المحاولة.",409
            currencies={p["currency"] or "DZD" for p in products}
            if len(currencies)!=1: return "يجب فصل المنتجات حسب العملة.",400
            currency=next(iter(currencies))
            expected="PayPal" if currency=="USD" else "BaridiMob"
            use_wallet = method == "GDS Wallet"
            if method != expected and not use_wallet:
                return "طريقة الدفع لا تتوافق مع عملة السلة.",400
            if use_wallet:
                if not account_id:
                    return "سجّل الدخول لاستخدام محفظتك الخاصة.",401
                wallet_total = sum((money(p["price"])*int(cart[str(p["id"])]) for p in products), Decimal("0.00"))
                cur.execute("""INSERT INTO customer_wallet_accounts(customer_account_id,currency,balance)
                    VALUES(%s,%s,0) ON CONFLICT(customer_account_id,currency) DO NOTHING""", (account_id,currency))
                cur.execute("""SELECT id,balance FROM customer_wallet_accounts
                    WHERE customer_account_id=%s AND currency=%s FOR UPDATE""", (account_id,currency))
                wallet = cur.fetchone()
                if not wallet or wallet["balance"] < wallet_total:
                    available = wallet["balance"] if wallet else Decimal("0.00")
                    return f"رصيد محفظتك غير كافٍ. المتاح {available} {currency} والمطلوب {wallet_total} {currency}.",400
                cur.execute("""UPDATE customer_wallet_accounts SET balance=balance-%s,updated_at=CURRENT_TIMESTAMP WHERE id=%s""", (wallet_total,wallet["id"]))
            for product in products:
                qty=int(cart[str(product["id"])])
                total=money(product["price"])*qty
                label=product["name"] if qty==1 else f"{product['name']} × {qty}"
                token=secrets.token_urlsafe(32)
                cur.execute("""INSERT INTO orders(user_id,product,status,total_amount,amount_paid,payment_status,currency,customer_name,customer_contact,customer_token,customer_payment_method,customer_account_id) VALUES(%s,%s,'جديد',%s,0,'غير مدفوع',%s,%s,%s,%s,%s,%s) RETURNING id""",("webaccount:"+str(account_id) if account_id else "web:"+secrets.token_hex(12),label,total,currency,name,contact,token,method,account_id))
                new_order_id = cur.fetchone()["id"]
                created.append((new_order_id,token,label,total))
                if use_wallet:
                    wallet_ref = f"wallet-order:{new_order_id}"
                    cur.execute("""INSERT INTO customer_wallet_transactions(wallet_account_id,transaction_type,amount,reference,description)
                        VALUES(%s,'شراء',%s,%s,%s)""", (wallet["id"],total,wallet_ref,f"دفع الطلب #{new_order_id}"))
                    cur.execute("""UPDATE orders SET amount_paid=%s,verified_amount_paid=%s,payment_status='مدفوع بالكامل',payment_method='GDS Wallet',payment_reference=%s,payment_updated_at=CURRENT_TIMESTAMP WHERE id=%s""", (total,total,wallet_ref,new_order_id))
                    cur.execute("""INSERT INTO payment_transactions(order_id,amount,payment_method,payment_reference,currency,verified,verified_at,verified_by)
                        VALUES(%s,%s,'GDS Wallet',%s,%s,TRUE,CURRENT_TIMESTAMP,'wallet-system')""", (new_order_id,total,wallet_ref,currency))
        con.commit()
        session["gds_cart"]={}
        session["gds_recent_orders"]=[{"id":x[0],"token":x[1]} for x in created]
        if ADMIN_CHAT_ID:
            summary="\n".join(f"#{x[0]} {x[2]} — {x[3]} {currency}" for x in created)
            send(ADMIN_CHAT_ID,f"🛒 طلب موقع جديد\nالزبون: {name}\nالتواصل: {contact}\nطريقة الدفع: {method}\n{summary}")
        return redirect("/checkout/success")
    except Exception:
        con.rollback()
        app.logger.exception("Customer checkout failed")
        return "تعذر إنشاء الطلب. لم يتم خصم أي مبلغ؛ حاول مجدداً.",500
    finally:
        con.close()


@app.route("/checkout/success")
def checkout_success():
    recent=session.get("gds_recent_orders",[])
    if not recent: return redirect("/account" if session.get("customer_account_id") else "/")
    con=db()
    try:
        orders=[]
        with con.cursor() as cur:
            for item in recent:
                cur.execute("SELECT id,product,total_amount,currency,status,payment_status,customer_payment_method FROM orders WHERE id=%s AND customer_token=%s",(item["id"],item["token"]))
                row=cur.fetchone()
                if row: orders.append(row)
        return render_template_string("""<!doctype html><html lang='ar' dir='rtl'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>تم إنشاء الطلب | GDS</title><body style='font-family:Arial;background:#f4f6fa;color:#17243a;padding:25px'><main style='max-width:700px;margin:5vh auto;background:white;padding:25px;border-radius:18px'><h1>تم إنشاء طلبك بنجاح ✓</h1><p>لم يتم تأكيد الدفع بعد. سيعتمد المتجر الدفع فقط بعد التحقق من وصول المبلغ فعلياً.</p>{% for o in orders %}<p>الطلب #{{o.id}} — {{o.product}} — {{o.total_amount}} {{o.currency}} — {{o.payment_status}}</p>{% endfor %}<a href='/account'>حسابي وطلباتي</a> · <a href='/'>العودة للمتجر</a></main></body></html>""",orders=orders)
    finally:
        con.close()


# =====================================================
# ADMIN: REGISTERED CUSTOMER ACCOUNTS
# =====================================================

@app.route("/admin/customer-accounts")
@admin_page
def admin_customer_accounts():
    con=db()
    try:
        with con.cursor() as cur:
            cur.execute("""SELECT a.id,a.full_name,a.email,a.phone,a.is_active,a.created_at,a.last_login_at,
                COUNT(o.id) AS total_orders,
                COALESCE(SUM(CASE WHEN o.verified_amount_paid>0 THEN o.verified_amount_paid ELSE 0 END),0) AS verified_spend
                FROM customer_accounts a LEFT JOIN orders o ON o.customer_account_id=a.id
                GROUP BY a.id ORDER BY a.created_at DESC LIMIT 300""")
            rows=cur.fetchall()
        return render_template_string(r"""<!doctype html><html lang='ar' dir='rtl'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'><title>حسابات الزبائن | GDS</title><style>body{font-family:Arial;background:#f4f6fa;color:#17243a;margin:0;padding:20px}.wrap{max-width:1100px;margin:auto}.panel{background:#fff;padding:20px;border-radius:16px;overflow:auto}table{width:100%;border-collapse:collapse;min-width:750px}td,th{text-align:right;padding:12px;border-bottom:1px solid #edf0f4;font-size:13px}.muted{color:#718096;font-size:12px}</style><main class='wrap'><a href='/admin'>← لوحة الإدارة</a><h1>حسابات الزبائن المسجلة</h1><p class='muted'>عرض الحسابات المنشأة من المتجر والطلبات المرتبطة بها.</p><section class='panel'><table><tr><th>الاسم</th><th>البريد</th><th>الهاتف</th><th>الطلبات</th><th>المدفوع المؤكد</th><th>تاريخ التسجيل</th><th>آخر دخول</th></tr>{% for a in rows %}<tr><td>{{a.full_name}}</td><td>{{a.email}}</td><td>{{a.phone or '—'}}</td><td>{{a.total_orders}}</td><td>{{a.verified_spend}}</td><td>{{a.created_at}}</td><td>{{a.last_login_at or '—'}}</td></tr>{% else %}<tr><td colspan='7'>لا توجد حسابات حتى الآن.</td></tr>{% endfor %}</table></section></main></html>""",rows=rows)
    finally:
        con.close()


# =====================================================
# HEALTH CHECK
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


# =====================================================
# TELEGRAM WEBHOOK
# =====================================================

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

            if data.startswith("adm:"):
                if not is_admin(chat_id):
                    return jsonify(ok=True)
                try:
                    _, action, raw_order_id = data.split(":", 2)
                    order_id=valid_id(raw_order_id)
                    if action not in ("accept", "done", "reject"):
                        raise ValueError
                    status={"accept":"قيد المعالجة", "done":"مكتمل", "reject":"مرفوض"}[action]
                    con=db()
                    try:
                        with con.cursor() as cur:
                            cur.execute("UPDATE orders SET status=%s WHERE id=%s RETURNING user_id", (status, order_id))
                            row=cur.fetchone()
                        con.commit()
                    finally:
                        con.close()
                    if row:
                        send(row["user_id"], f"تحديث طلبك رقم {order_id}: {status}")
                        send(chat_id, f"✅ تم تحديث الطلب #{order_id}: {status}")
                    else:
                        send(chat_id, "الطلب غير موجود.")
                except (ValueError, TypeError):
                    send(chat_id, "تعذر تنفيذ الإجراء.")

            elif data == "cart":
                telegram_cart_show(chat_id)

            elif data.startswith("cartadd:"):
                telegram_cart_add(chat_id, valid_id(data.split(":",1)[1]))

            elif data.startswith("cartremove:"):
                telegram_cart_remove(chat_id, valid_id(data.split(":",1)[1]))

            elif data == "cartcheckout":
                telegram_cart_checkout(chat_id, username)

            elif data == "cats":
                show_categories(chat_id)

            elif data.startswith("cat:"):
                index = int(data.split(":", 1)[1])

                if 0 <= index < len(CATEGORIES):
                    show_products(chat_id, CATEGORIES[index])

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

        if is_admin(chat_id) and text in (
            "📦 الطلبات", "🛍️ المنتجات", "➕ إضافة منتج", "💰 المحفظة", "ℹ️ تعليمات الإدارة"
        ):
            if text == "📦 الطلبات":
                handle_admin(chat_id, "/orders")
            elif text == "🛍️ المنتجات":
                handle_admin(chat_id, "/products")
            elif text == "💰 المحفظة":
                handle_admin(chat_id, "/wallet")
            elif text == "➕ إضافة منتج":
                send(
                    chat_id,
                    "لإضافة منتج أرسل الأمر بهذه الصيغة:\n"
                    "/add الاسم | القسم | السعر\n\n"
                    "مثال:\n/add Canva Pro | اشتراكات | 1500"
                )
            else:
                admin_help(chat_id)

        elif is_admin(chat_id) and text.startswith("/"):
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

        elif text == "🛒 السلة":
            telegram_cart_show(chat_id)

        elif text == "🔎 البحث":
            send(chat_id, "أرسل الأمر بهذا الشكل:\n/search اسم المنتج\nمثال: /search Canva")

        elif text.startswith("/search "):
            telegram_search_products(chat_id, text[8:])

        elif text == "📦 طلباتي":

            con = db()

            try:
                with con.cursor() as cur:
                    cur.execute("""
                        SELECT *
                        FROM orders
                        WHERE user_id = %s
                        ORDER BY id DESC
                    """, (str(chat_id),))

                    rows = cur.fetchall()

            finally:
                con.close()

            result = "\n".join(
                f"طلب #{o['id']} - {o['product']} - {o['status']}\n"
                f"الإجمالي: {o['total_amount'] if o['total_amount'] is not None else 'غير محدد'} {o.get('currency') or 'DZD'}\n"
                f"المدفوع المؤكد: {o['verified_amount_paid'] or 0} {o.get('currency') or 'DZD'}\n"
                f"الدفع: {o['payment_status']}"
                for o in rows
            )

            send(chat_id, result or "ليس لديك طلبات حالياً.")

        elif text == "💳 شحن المحفظة":
            send(
                chat_id,
                "💳 لطلب شحن محفظة المتجر، افتح الرابط التالي وأدخل رقم Telegram ID الخاص بك والمبلغ وطريقة الدفع:\n"
                "https://global-digital-shop.onrender.com/wallet/deposit\n\n"
                "تنبيه: الطلب يبقى قيد المراجعة. لا يُضاف أي رصيد حتى تتحقق الإدارة من وصول المال فعلياً."
            )

        elif text == "🌐 اللغة":
            send(chat_id, "اللغة العربية متاحة حالياً.")

        elif text == "📞 التواصل":
            send(chat_id, "للتواصل مع الإدارة، أرسل رسالتك هنا.")

        else:
            send(
                chat_id,
                "استخدم أزرار القائمة للمتابعة.",
                main_menu()
            )

    except Exception:
        app.logger.exception("Webhook processing failed")

        if "message" in update:
            send(
                update["message"].get("chat", {}).get("id", ""),
                "حدث خطأ مؤقت. حاول مرة أخرى."
            )

    return jsonify(ok=True)


# =====================================================
# ADMIN LOGIN
# =====================================================

LOGIN_HTML = """<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>GDS Login</title>
<style>
body{margin:0;background:#101e36;font-family:Arial;display:grid;place-items:center;min-height:100vh}
.box{background:white;padding:30px;border-radius:15px;width:min(85%,360px);text-align:center}
input,button{width:100%;padding:13px;margin-top:12px;box-sizing:border-box;border-radius:8px}
input{border:1px solid #ddd}
button{border:0;background:#bd9140;color:white;font-weight:bold}

/* GDS PREMIUM UI LAYER */
:root{--gds-ink:#17243a;--gds-navy:#101b31;--gds-gold:#d9b35f;--gds-muted:#718096;--gds-line:#e7edf4;--gds-bg:#f5f7fb;--gds-shadow:0 12px 34px rgba(16,27,49,.07)}
html{scroll-behavior:smooth}body{font-family:Arial,"Segoe UI",sans-serif!important}a{transition:color .18s,border-color .18s,background .18s}input,select,textarea{font:inherit;max-width:100%;outline:none;transition:border-color .18s,box-shadow .18s}input:focus,select:focus,textarea:focus{border-color:#c8a65b!important;box-shadow:0 0 0 3px #d9b35f22}button{cursor:pointer;transition:transform .18s,filter .18s,box-shadow .18s}button:hover{filter:brightness(1.04);transform:translateY(-1px)}table tr:hover td{background:#fbfcfe}th{font-weight:700!important}</style>
</head>
<body>
<div class="box">
<h2>GLOBAL DIGITAL SHOP</h2>
<h3>تسجيل دخول الإدارة</h3>
<form method="post">
""" + csrf_input() + """
<input type="password" name="password" placeholder="كلمة المرور" required>
<button type="submit">دخول</button>
</form>
</div>
</body>
</html>
"""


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

    return render_template_string(LOGIN_HTML)


@app.route("/admin/logout", methods=["POST"])
@admin_page
def web_admin_logout():
    session.clear()
    return redirect("/admin/login")


# =====================================================
# ADMIN DASHBOARD
# =====================================================

DASHBOARD_HTML = """<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#101b31">
<title>GDS | لوحة التحكم</title>
<style>
:root{--navy:#101b31;--navy2:#172844;--gold:#d5a94f;--bg:#f4f6fa;--ink:#202c40;--muted:#7c8798;--line:#e8edf4;--white:#fff;--green:#16845b;--red:#c14c55;--blue:#4778c7;--shadow:0 8px 28px rgba(18,35,60,.06)}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font-family:Arial,"Segoe UI",sans-serif}a{text-decoration:none;color:inherit}.shell{min-height:100vh;display:flex}.sidebar{width:250px;background:linear-gradient(180deg,var(--navy),#0b1425);color:#fff;padding:25px 17px;flex-shrink:0}.brand{display:flex;align-items:center;gap:12px;padding:5px 8px 27px;border-bottom:1px solid #ffffff18}.brandmark{width:43px;height:43px;border-radius:13px;background:var(--gold);color:var(--navy);display:grid;place-items:center;font-weight:900;font-size:19px}.brand strong{display:block;letter-spacing:1px;font-size:17px}.brand small{display:block;color:#aeb9c9;font-size:9px;letter-spacing:1.4px;margin-top:4px}.navtitle{font-size:10px;color:#77859a;margin:25px 12px 9px;letter-spacing:1px}.nav a{display:flex;align-items:center;gap:11px;color:#c4ccda;padding:12px 13px;margin:4px 0;border-radius:10px;font-size:13px;transition:.2s}.nav a:hover,.nav a.active{background:#ffffff12;color:#fff}.nav a.active{border-right:3px solid var(--gold)}.nav .ico{width:20px;text-align:center;color:var(--gold);font-size:16px}.sidefoot{margin-top:35px;padding:14px;border:1px solid #ffffff18;border-radius:12px;color:#aeb9c9;font-size:11px;line-height:1.8}.main{flex:1;min-width:0;padding:27px 30px 50px}.topbar{display:flex;align-items:center;justify-content:space-between;gap:15px;margin-bottom:25px}.eyebrow{color:var(--gold);font-weight:bold;font-size:10px;letter-spacing:1.5px}.topbar h1{margin:5px 0;font-size:25px}.subtitle{color:var(--muted);font-size:12px}.top-actions{display:flex;align-items:center;gap:10px}.today{background:#fff;border:1px solid var(--line);border-radius:10px;padding:10px 13px;color:var(--muted);font-size:11px}.logout{background:#fff;border:1px solid var(--line);padding:10px 14px;border-radius:9px;font-size:12px;color:var(--red)}.sectionhead{display:flex;align-items:end;justify-content:space-between;margin:23px 0 13px}.sectionhead h2{font-size:16px;margin:0}.sectionhead p{font-size:11px;color:var(--muted);margin:5px 0 0}.stats{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:14px}.stat{background:#fff;border:1px solid var(--line);border-radius:15px;padding:18px;box-shadow:var(--shadow);min-width:0}.stathead{display:flex;align-items:center;justify-content:space-between;color:var(--muted);font-size:11px}.staticon{width:35px;height:35px;border-radius:11px;display:grid;place-items:center;background:#f5f0e5;color:#9c762c;font-size:17px}.stat strong{display:block;font-size:25px;margin:13px 0 5px;overflow-wrap:anywhere}.stat small{color:var(--muted);font-size:10px}.stat small b{color:var(--green)}.grid2{display:grid;grid-template-columns:minmax(0,1.5fr) minmax(270px,1fr);gap:15px}.panel{background:#fff;border:1px solid var(--line);border-radius:15px;padding:19px;box-shadow:var(--shadow);min-width:0}.panel h3{font-size:14px;margin:0 0 4px}.panel .hint{font-size:10px;color:var(--muted);margin-bottom:18px}.chart{height:190px;display:flex;align-items:end;gap:12px;padding:10px 4px 0;border-bottom:1px solid var(--line)}.barcol{flex:1;height:100%;display:flex;flex-direction:column;justify-content:end;align-items:center;gap:8px;min-width:0}.barvalue{font-size:9px;color:var(--muted);white-space:nowrap}.bar{width:min(34px,75%);min-height:3px;border-radius:7px 7px 2px 2px;background:linear-gradient(180deg,#e5c578,var(--gold))}.barlabel{font-size:10px;color:var(--muted)}.quicklinks{display:grid;grid-template-columns:1fr 1fr;gap:9px}.quicklinks a{border:1px solid var(--line);border-radius:10px;padding:13px 11px;font-size:11px;display:flex;align-items:center;gap:9px}.quicklinks a:hover{border-color:var(--gold);background:#fffcf5}.quicklinks span{font-size:17px;color:#b38a39}.tablewrap{overflow-x:auto}table{width:100%;border-collapse:collapse;min-width:520px}th,td{text-align:right;padding:12px 9px;border-bottom:1px solid var(--line);font-size:11px;white-space:nowrap}th{color:var(--muted);font-weight:normal;background:#fafbfd}td strong{font-size:11px}.pill{display:inline-block;padding:5px 8px;border-radius:20px;background:#f2f4f8;color:#5f6d80;font-size:10px}.pill.good{background:#e8f6ef;color:var(--green)}.pill.warn{background:#fff5df;color:#a47620}.pill.bad{background:#fff0f0;color:var(--red)}.formpanel{margin-top:15px}.formrow{display:flex;gap:8px;flex-wrap:wrap}.formrow input,.formrow select,.editrow input,.editrow select,.orderform input,.orderform select{border:1px solid #dfe5ed;background:#fff;border-radius:8px;padding:10px;font-size:11px;min-width:120px;flex:1;max-width:100%}button{border:0;border-radius:8px;padding:10px 14px;background:var(--navy2);color:white;font-weight:bold;font-size:11px;cursor:pointer}button.gold{background:var(--gold);color:#17243a}button.danger{background:#fff0f0;color:var(--red)}.productrow{padding:13px 0;border-bottom:1px solid var(--line)}.productrow:last-child{border:0}.productmeta{font-size:10px;color:var(--muted);margin-bottom:7px}.editrow{display:flex;gap:7px;flex-wrap:wrap}.deleteform{margin-top:7px}.ordercard{padding:13px 0;border-bottom:1px solid var(--line)}.ordercard:last-child{border:0}.orderhead{display:flex;justify-content:space-between;gap:10px}.orderhead strong{font-size:12px}.muted{font-size:10px;color:var(--muted);line-height:1.8}.orderform{display:flex;gap:7px;flex-wrap:wrap;margin-top:9px}.paymentbox{background:#f8f9fc;border-radius:10px;padding:11px;margin-top:10px}.paymentbox p{font-size:10px;color:var(--muted);margin:0 0 8px}.paymentbox form{display:flex;gap:7px;flex-wrap:wrap}.paymentbox input,.paymentbox select{border:1px solid #dfe5ed;background:#fff;border-radius:8px;padding:9px;font-size:10px;min-width:100px;flex:1}.linksrow{display:flex;gap:8px;margin-top:9px}.linksrow a{font-size:10px;color:#9a742b}.empty{padding:18px;color:var(--muted);font-size:11px;text-align:center}.footer{text-align:center;color:#a2aab7;font-size:10px;padding:28px 0 0}
@media(max-width:1050px){.stats{grid-template-columns:repeat(2,minmax(0,1fr))}.main{padding:22px}.sidebar{width:220px}}
@media(max-width:760px){.shell{display:block}.sidebar{width:100%;padding:13px 14px}.brand{padding:0 5px 12px;border:0}.brandmark{width:37px;height:37px}.navtitle,.sidefoot{display:none}.nav{display:flex;overflow-x:auto;gap:5px;padding-top:9px}.nav a{white-space:nowrap;margin:0;padding:9px 11px;font-size:11px}.nav a.active{border-right:0;border-bottom:2px solid var(--gold)}.main{padding:18px 13px 35px}.topbar{align-items:flex-start}.topbar h1{font-size:20px}.today{display:none}.grid2{grid-template-columns:1fr}.stats{gap:9px}.stat{padding:13px}.stat strong{font-size:21px}.stathead{font-size:10px}.staticon{width:30px;height:30px}.panel{padding:14px}.sectionhead{margin-top:20px}}
@media(max-width:390px){.stats{grid-template-columns:1fr 1fr}.stat strong{font-size:18px}.top-actions{gap:5px}.logout{padding:9px;font-size:10px}}

/* GDS PREMIUM UI LAYER */
:root{--gds-ink:#17243a;--gds-navy:#101b31;--gds-gold:#d9b35f;--gds-muted:#718096;--gds-line:#e7edf4;--gds-bg:#f5f7fb;--gds-shadow:0 12px 34px rgba(16,27,49,.07)}
html{scroll-behavior:smooth}body{font-family:Arial,"Segoe UI",sans-serif!important}a{transition:color .18s,border-color .18s,background .18s}input,select,textarea{font:inherit;max-width:100%;outline:none;transition:border-color .18s,box-shadow .18s}input:focus,select:focus,textarea:focus{border-color:#c8a65b!important;box-shadow:0 0 0 3px #d9b35f22}button{cursor:pointer;transition:transform .18s,filter .18s,box-shadow .18s}button:hover{filter:brightness(1.04);transform:translateY(-1px)}table tr:hover td{background:#fbfcfe}th{font-weight:700!important}
/* DASHBOARD REFINEMENT */
.sidebar{box-shadow:8px 0 30px rgba(7,18,36,.08)}.brandmark{box-shadow:0 8px 20px #0003}.nav a{font-weight:600}.nav a:hover{transform:translateX(-2px)}.main{max-width:1700px}.stat,.panel{transition:box-shadow .2s,border-color .2s}.stat:hover,.panel:hover{border-color:#e3d5b4;box-shadow:0 14px 35px rgba(18,35,60,.08)}.sectionhead{gap:12px}.sectionhead h2{letter-spacing:-.2px}.quicklinks a{min-height:48px;font-weight:600}.quicklinks a:hover{transform:translateY(-2px);box-shadow:0 7px 18px #14243b0b}.formrow input,.formrow select,.editrow input,.editrow select,.orderform input,.orderform select{min-height:40px}.tablewrap{border:1px solid var(--line);border-radius:11px}table{border-collapse:separate;border-spacing:0}th:first-child{border-top-right-radius:10px}th:last-child{border-top-left-radius:10px}
@media(max-width:760px){.sidebar{position:sticky;top:0;z-index:20;box-shadow:0 8px 24px #0b14251c}.nav{scroll-snap-type:x proximity;padding-bottom:3px}.nav a{scroll-snap-align:start;flex:0 0 auto}.nav::-webkit-scrollbar{height:4px}.nav::-webkit-scrollbar-thumb{background:#d5a94f;border-radius:10px}.main{padding-top:16px}.topbar{gap:8px}.top-actions form{margin:0}.logout{white-space:nowrap}.stats{grid-template-columns:repeat(2,minmax(0,1fr))}.chart{gap:6px}.barvalue{font-size:8px}.sectionhead a{font-size:10px}}
</style>
</head>
<body>
<div class="shell">
<aside class="sidebar">
 <div class="brand"><div class="brandmark">G</div><div><strong>GLOBAL DIGITAL</strong><small>SHOP · MANAGEMENT</small></div></div>
 <div class="navtitle">القائمة الرئيسية</div>
 <nav class="nav">
  <a class="active" href="/admin"><span class="ico">⌂</span>لوحة التحكم</a>
  <a href="/admin/customers"><span class="ico">♙</span>الزبائن والطلبات</a>
  <a href="/admin/customer-accounts"><span class="ico">◎</span>حسابات المتجر</a>
  <a href="/admin/finance"><span class="ico">◈</span>المالية</a>
  <a href="/admin/wallet"><span class="ico">▣</span>محفظة المتجر</a>
  <a href="/admin/wallet/deposits"><span class="ico">＋</span>طلبات شحن المحفظة</a>
  <a href="/admin/expenses"><span class="ico">↗</span>المصاريف</a>
  <a href="/admin/deliveries"><span class="ico">⇢</span>التسليم</a>
  <a href="/admin/subscriptions"><span class="ico">◷</span>الاشتراكات</a>
 </nav>
 <div class="sidefoot">GDS ADMIN CENTER<br>إدارة المتجر والعمليات المالية والطلبات من مكان واحد.</div>
</aside>
<main class="main">
 <header class="topbar"><div><div class="eyebrow">GLOBAL DIGITAL SHOP / OVERVIEW</div><h1>لوحة التحكم</h1><div class="subtitle">مرحباً بك في مركز إدارة المتجر</div></div><div class="top-actions"><div class="today">نظرة عامة على أداء المتجر</div><form method="post" action="/admin/logout">""" + csrf_input() + """<button class="logout" type="submit">تسجيل الخروج ↗</button></form></div></header>
 <div class="stats">
  <div class="stat"><div class="stathead">إجمالي المنتجات <span class="staticon">▣</span></div><strong>{{pc}}</strong><small>المنتجات المسجلة في المتجر</small></div>
  <div class="stat"><div class="stathead">إجمالي الطلبات <span class="staticon">▤</span></div><strong>{{oc}}</strong><small>كل الطلبات المسجلة</small></div>
  <div class="stat"><div class="stathead">الطلبات المدفوعة <span class="staticon">✓</span></div><strong>{{paid_count}}</strong><small>مدفوعة بالكامل</small></div>
  <div class="stat"><div class="stathead">إجمالي المبالغ المستلمة <span class="staticon">دج</span></div><strong>{{collected}} <small>DZD</small></strong><small>حسب سجلات مدفوعات الطلبات</small></div>
 </div>
 <div class="sectionhead"><div><h2>ملخص النشاط</h2><p>متابعة الإيرادات الشهرية وحالة الطلبات</p></div></div>
 <div class="grid2">
  <section class="panel"><h3>الإيرادات خلال آخر 6 أشهر</h3><div class="hint">المبالغ المسجلة في سجل معاملات الدفع · DZD</div>
   <div class="chart">{% for m in monthly_chart %}<div class="barcol"><div class="barvalue">{{m.amount}}</div><div class="bar" style="height:{{m.height}}%"></div><div class="barlabel">{{m.label}}</div></div>{% else %}<div class="empty">لا توجد بيانات شهرية بعد.</div>{% endfor %}</div>
  </section>
  <section class="panel"><h3>الوصول السريع</h3><div class="hint">انتقل مباشرة إلى أقسام الإدارة</div><div class="quicklinks">
   <a href="/admin/customers"><span>♙</span>إدارة الزبائن</a><a href="/admin/customer-accounts"><span>◎</span>حسابات المتجر</a><a href="/admin/finance"><span>◈</span>التقارير المالية</a><a href="/admin/wallet"><span>▣</span>محفظة المتجر</a><a href="/admin/wallet/deposits"><span>＋</span>طلبات شحن المحفظة</a><a href="/admin/expenses"><span>↗</span>إدارة المصاريف</a><a href="/admin/deliveries"><span>⇢</span>عمليات التسليم</a><a href="/admin/subscriptions"><span>◷</span>الاشتراكات</a><a href="#products"><span>▤</span>إدارة المنتجات</a>
  </div></section>
 </div>
 <div class="sectionhead"><div><h2>أحدث الطلبات</h2><p>آخر الطلبات المسجلة في المتجر</p></div><a href="/admin/finance" class="subtitle">عرض التقارير المالية ←</a></div>
 <section class="panel"><div class="tablewrap"><table><thead><tr><th>رقم الطلب</th><th>المنتج</th><th>الزبون</th><th>الإجمالي</th><th>حالة الطلب</th><th>حالة الدفع</th><th>التاريخ</th></tr></thead><tbody>
 {% for o in orders[:8] %}<tr><td><strong>#{{o.id}}</strong></td><td>{{o.product}}</td><td>{{o.username or 'بدون اسم'}}</td><td>{{o.total_amount if o.total_amount is not none else '—'}} {{o.currency or 'DZD'}}</td><td><span class="pill {% if o.status=='مكتمل' %}good{% elif o.status=='مرفوض' %}bad{% else %}warn{% endif %}">{{o.status}}</span></td><td><span class="pill {% if o.payment_status=='مدفوع بالكامل' %}good{% elif o.payment_status=='غير مدفوع' %}bad{% else %}warn{% endif %}">{{o.payment_status}}</span></td><td>{{o.created_at}}</td></tr>{% else %}<tr><td colspan="7" class="empty">لا توجد طلبات حتى الآن.</td></tr>{% endfor %}
 </tbody></table></div></section>
 <div class="sectionhead" id="store-categories"><div><h2>أقسام المتجر</h2><p>الأقسام التجارية المعتمدة في واجهة المتجر ونموذج إضافة المنتجات</p></div></div>
 <section class="panel" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:10px">
 <a href="/admin#store-categories" style="display:flex;justify-content:space-between;align-items:center;padding:13px 15px;border:1px solid #e7edf4;border-radius:12px;background:{% if not selected_category %}#fff8e8{% else %}#fbfcfe{% endif %}"><strong>كل الأقسام</strong><span style="color:#9a7738">عرض الكل ←</span></a>{% for c in categories %}<a href="/admin?category={{c|urlencode}}#products" style="display:flex;justify-content:space-between;align-items:center;padding:13px 15px;border:1px solid {% if selected_category==c %}#d9b35f{% else %}#e7edf4{% endif %};border-radius:12px;background:{% if selected_category==c %}#fff8e8{% else %}#fbfcfe{% endif %}"><strong>{{c}}</strong><span style="color:#9a7738">إدارة القسم ←</span></a>{% endfor %}
 </section>
 <div class="sectionhead" id="add-product"><div><h2>إضافة منتج جديد</h2><p>أضف منتجاً إلى كتالوج المتجر</p></div></div>
 <section class="panel formpanel"><form method="post" class="formrow">""" + csrf_input() + """<input type="hidden" name="action" value="add"><input name="name" placeholder="اسم المنتج" required><select name="category">{% for c in categories %}<option value="{{c}}">{{c}}</option>{% endfor %}</select><input name="price" type="number" min="0" step=".01" placeholder="السعر" required><select name="currency"><option value="DZD">DZD</option><option value="USD">USD</option></select><input name="description" placeholder="وصف مختصر للمنتج"><input name="image_url" type="url" placeholder="رابط صورة HTTPS (اختياري)"><input name="sku" placeholder="SKU (اختياري)"><input name="purchase_cost_dzd" type="number" min="0" step=".01" placeholder="تكلفة الشراء DZD"><input name="purchase_cost_usd" type="number" min="0" step=".01" placeholder="تكلفة الشراء USD"><input name="supplier_url" type="url" placeholder="رابط المورد HTTPS (مطلوب للنشر)"><select name="active"><option value="0" selected>مسودة غير منشورة</option><option value="1">نشر بعد التحقق</option></select><button class="gold" type="submit">+ إضافة المنتج</button></form></section>
 <div class="sectionhead" id="products"><div><h2>إدارة المنتجات{% if selected_category %} — {{selected_category}}{% endif %}</h2><p>{% if selected_category %}تعرض هذه القائمة منتجات القسم المحدد فقط. {% else %}جميع منتجات الكتالوج. {% endif %}تعديل بيانات المنتجات أو حذفها</p></div>{% if selected_category %}<a class="subtitle" href="/admin#store-categories">إلغاء التصفية ×</a>{% endif %}</div>
 <section class="panel">{% for p in products %}<div class="productrow"><div class="productmeta">المنتج رقم #{{p.id}} · {{p.currency or 'DZD'}} · {{p.sku or 'بدون SKU'}} · {{p.listing_status or ('منشور' if p.active else 'مسودة')}}</div><form method="post" class="editrow">""" + csrf_input() + """<input type="hidden" name="action" value="edit"><input type="hidden" name="id" value="{{p.id}}"><input name="name" value="{{p.name}}" required><select name="category">{% for c in categories %}<option value="{{c}}" {% if c==p.category %}selected{% endif %}>{{c}}</option>{% endfor %}</select><input name="price" type="number" min="0" step=".01" value="{{p.price}}" required><select name="currency"><option value="DZD" {% if p.currency=='DZD' %}selected{% endif %}>DZD</option><option value="USD" {% if p.currency=='USD' %}selected{% endif %}>USD</option></select><input name="description" value="{{p.description or ''}}" placeholder="وصف مختصر"><input name="image_url" type="url" value="{{p.image_url or ''}}" placeholder="رابط صورة HTTPS"><input name="sku" value="{{p.sku or ''}}" placeholder="SKU"><input name="purchase_cost_dzd" type="number" min="0" step=".01" value="{{p.purchase_cost_dzd or ''}}" placeholder="تكلفة الشراء DZD"><input name="purchase_cost_usd" type="number" min="0" step=".01" value="{{p.purchase_cost_usd or ''}}" placeholder="تكلفة الشراء USD"><input name="supplier_url" type="url" value="{{p.supplier_url or ''}}" placeholder="رابط المورد HTTPS"><select name="active"><option value="0" {% if not p.active %}selected{% endif %}>مسودة غير منشورة</option><option value="1" {% if p.active %}selected{% endif %}>منشور</option></select><button type="submit">حفظ التعديل</button></form><form method="post" class="deleteform" onsubmit="return confirm('هل تريد حذف هذا المنتج؟')">""" + csrf_input() + """<input type="hidden" name="action" value="delete"><input type="hidden" name="id" value="{{p.id}}"><button class="danger" type="submit">حذف المنتج</button></form></div>{% else %}<div class="empty">لا توجد منتجات مسجلة حالياً.</div>{% endfor %}</section>
 <div class="sectionhead" id="orders"><div><h2>إدارة الطلبات والمدفوعات</h2><p>تحديث حالة الطلب وتسجيل المدفوعات وإصدار الفواتير</p></div></div>
 <section class="panel">{% for o in orders %}<div class="ordercard"><div class="orderhead"><strong>طلب #{{o.id}} — {{o.product}}</strong><span class="pill">{{o.created_at}}</span></div><div class="muted">الزبون: {{o.username or 'بدون اسم'}} · Telegram ID: {{o.user_id}}<br>حالة الطلب: {{o.status}} · حالة الدفع: {{o.payment_status}}</div>
 <form method="post" class="orderform">""" + csrf_input() + """<input type="hidden" name="action" value="status"><input type="hidden" name="id" value="{{o.id}}"><select name="status">{% for st in ['جديد','قيد المعالجة','مكتمل','مرفوض'] %}<option value="{{st}}" {% if st==o.status %}selected{% endif %}>{{st}}</option>{% endfor %}</select><button type="submit">تحديث حالة الطلب</button></form>{% if o.status not in ['قيد المعالجة','مكتمل','مرفوض'] %}<form method="post" style="margin-top:7px">""" + csrf_input() + r"""<input type="hidden" name="action" value="accept_order"><input type="hidden" name="id" value="{{o.id}}"><button class="gold" type="submit">✓ قبول طلب الشراء</button></form>{% endif %}
 <div class="paymentbox"><p>الإجمالي: {{o.total_amount if o.total_amount is not none else 'غير محدد'}} {{o.currency or 'DZD'}} · المستلم المؤكد: {{o.verified_amount_paid or 0}} {{o.currency or 'DZD'}}</p><form method="post">""" + csrf_input() + """<input type="hidden" name="action" value="set_order_total"><input type="hidden" name="id" value="{{o.id}}"><input name="total_amount" type="number" min="0.01" step=".01" placeholder="إجمالي الطلب" value="{{o.total_amount if o.total_amount is not none else ''}}" required><select name="currency" required><option value="DZD" {% if (o.currency or 'DZD')=='DZD' %}selected{% endif %}>DZD — دينار جزائري</option><option value="USD" {% if o.currency=='USD' %}selected{% endif %}>USD — دولار أمريكي</option></select><button type="submit">حفظ إجمالي الطلب</button></form><form method="post" style="margin-top:8px">""" + csrf_input() + """<input type="hidden" name="action" value="confirm_payment"><input type="hidden" name="id" value="{{o.id}}"><input name="amount" type="number" min="0.01" step=".01" placeholder="المبلغ الذي وصل فعلياً" required><select name="payment_method" required><option value="">طريقة الدفع</option>{% for m in methods %}<option value="{{m}}">{{m}}</option>{% endfor %}</select><input name="payment_reference" placeholder="مرجع العملية لدى المزود (إجباري)" maxlength="180" required><input name="note" placeholder="ملاحظة التحقق (اختياري)" maxlength="500"><button class="gold" type="submit">تأكيد استلام المبلغ فعلياً</button></form><div class="linksrow"><a href="/admin/invoices/{{o.id}}" target="_blank">فتح الفاتورة ↗</a><a href="/admin/deliveries">إدارة التسليم ↗</a></div></div></div>{% else %}<div class="empty">لا توجد طلبات حالياً.</div>{% endfor %}</section>
 <div class="footer">GLOBAL DIGITAL SHOP · ADMIN CENTER</div>
</main></div>
</body></html>
"""


@app.route("/admin", methods=["GET", "POST"])
@admin_page
def web_admin():

    con = db()

    try:
        with con.cursor() as cur:

            if request.method == "POST":

                action = request.form.get("action")

                if action in ("add", "edit"):

                    name = request.form.get("name", "").strip()
                    category = request.form.get("category", "")
                    price = money(request.form.get("price", ""))
                    currency = request.form.get("currency", "DZD").strip().upper()
                    description = request.form.get("description", "").strip()[:1500]
                    image_url = request.form.get("image_url", "").strip()[:1000]
                    active = request.form.get("active", "0") == "1"
                    sku = request.form.get("sku", "").strip()[:80] or None
                    supplier_url = request.form.get("supplier_url", "").strip()[:1000]
                    cost_dzd = request.form.get("purchase_cost_dzd", "").strip()[:40] or None
                    cost_usd = request.form.get("purchase_cost_usd", "").strip()[:40] or None

                    if not name or category not in CATEGORIES or currency not in ("DZD", "USD"):
                        return "تحقق من بيانات المنتج.", 400
                    if image_url and not image_url.startswith("https://"):
                        return "رابط الصورة يجب أن يبدأ بـ https://", 400
                    if supplier_url and not supplier_url.startswith("https://"):
                        return "رابط المورد يجب أن يبدأ بـ https://", 400
                    if active and (price <= 0 or not supplier_url):
                        return "لا يمكن نشر المنتج قبل تحديد سعر بيع موجب ورابط مورد موثوق.", 400

                    if action == "add":
                        cur.execute("""
                            INSERT INTO products(name,category,price,currency,description,image_url,active,sku,
                                                 supplier_url,purchase_cost_dzd,purchase_cost_usd,
                                                 listing_status,availability_status)
                            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                        """, (name, category, str(price), currency, description, image_url or None,
                              active, sku, supplier_url or None, cost_dzd, cost_usd,
                              'منشور' if active else 'مسودة - غير منشور',
                              'متاح' if active else 'قيد التحقق'))

                    else:
                        cur.execute("""
                            UPDATE products
                            SET name=%s,category=%s,price=%s,currency=%s,description=%s,image_url=%s,
                                active=%s,sku=COALESCE(%s,sku),supplier_url=%s,
                                purchase_cost_dzd=%s,purchase_cost_usd=%s,
                                listing_status=%s,availability_status=%s
                            WHERE id=%s
                        """, (
                            name, category, str(price), currency, description, image_url or None,
                            active, sku, supplier_url or None, cost_dzd, cost_usd,
                            'منشور' if active else 'مسودة - غير منشور',
                            'متاح' if active else 'قيد التحقق',
                            valid_id(request.form.get("id"))
                        ))

                elif action == "delete":

                    cur.execute("""
                        DELETE FROM products WHERE id=%s
                    """, (valid_id(request.form.get("id")),))

                elif action == "accept_order":
                    order_id = valid_id(request.form.get("id"))
                    cur.execute("""UPDATE orders SET status='قيد المعالجة' WHERE id=%s AND status NOT IN ('قيد المعالجة','مكتمل','مرفوض') RETURNING id""", (order_id,))
                    if not cur.fetchone():
                        return "الطلب غير موجود أو تمت معالجته/رفضه مسبقاً.", 409

                elif action == "status":

                    status = request.form.get("status")

                    if status not in [
                        "جديد", "قيد المعالجة", "مكتمل", "مرفوض"
                    ]:
                        return "حالة الطلب غير صحيحة.", 400

                    cur.execute("""
                        UPDATE orders SET status=%s WHERE id=%s
                    """, (
                        status,
                        valid_id(request.form.get("id"))
                    ))

                elif action == "set_order_total":

                    total = money(request.form.get("total_amount", ""))
                    currency = request.form.get("currency", "").strip().upper()
                    order_id = valid_id(request.form.get("id"))
                    if total <= 0 or currency not in ("DZD", "USD"):
                        return "الإجمالي أو العملة غير صحيحة.", 400
                    cur.execute("""
                        SELECT verified_amount_paid FROM orders WHERE id=%s FOR UPDATE
                    """, (order_id,))
                    order = cur.fetchone()
                    if not order:
                        return "الطلب غير موجود.", 404
                    if (order["verified_amount_paid"] or Decimal("0")) > 0:
                        return "لا يمكن تغيير إجمالي أو عملة الطلب بعد تسجيل أي مبلغ مستلم. أنشئ طلباً صحيحاً بدلاً من تعديل سجل مالي.", 409
                    cur.execute("""
                        UPDATE orders SET total_amount=%s,currency=%s,
                            payment_updated_at=CURRENT_TIMESTAMP WHERE id=%s
                    """, (total, currency, order_id))

                elif action == "confirm_payment":

                    order_id = valid_id(request.form.get("id"))
                    amount = money(request.form.get("amount", ""))
                    method = request.form.get("payment_method", "").strip()
                    reference = request.form.get("payment_reference", "").strip()
                    note = request.form.get("note", "").strip() or None
                    if amount <= 0 or method not in PAYMENT_CURRENCIES or not reference:
                        return "بيانات تأكيد الدفع غير صحيحة. المرجع إلزامي.", 400
                    currency = PAYMENT_CURRENCIES[method]

                    cur.execute("""
                        SELECT id,total_amount,verified_amount_paid,currency,user_id
                        FROM orders WHERE id=%s FOR UPDATE
                    """, (order_id,))
                    order = cur.fetchone()
                    if not order:
                        return "الطلب غير موجود.", 404
                    if order["total_amount"] is None:
                        return "حدد إجمالي الطلب وعملته أولاً.", 400
                    if (order["currency"] or "DZD") != currency:
                        return f"طريقة {method} تستقبل {currency} فقط. عملة هذا الطلب {order['currency']}.", 400
                    old_paid = order["verified_amount_paid"] or Decimal("0")
                    if old_paid + amount > order["total_amount"]:
                        return "المبلغ يتجاوز الرصيد المتبقي للطلب.", 400

                    # Serialize use of a provider reference across concurrent admins.
                    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",
                                (f"gds-payment:{method}:{currency}:{reference}",))
                    cur.execute("""
                        SELECT id FROM payment_transactions
                        WHERE payment_method=%s AND currency=%s AND payment_reference=%s
                        LIMIT 1
                    """, (method, currency, reference))
                    if cur.fetchone():
                        return "مرجع الدفع مسجل سابقاً. لم يتم تسجيل أي مبلغ جديد.", 409

                    # Record only after the administrator has independently verified
                    # the funds in the merchant's provider account.
                    cur.execute("""
                        INSERT INTO payment_transactions(
                            order_id,amount,payment_method,payment_reference,currency,
                            verified,verified_at,verified_by
                        ) VALUES(%s,%s,%s,%s,%s,TRUE,CURRENT_TIMESTAMP,'admin')
                        RETURNING id
                    """, (order_id, amount, method, reference, currency))

                    new_paid = old_paid + amount
                    cur.execute("""
                        UPDATE orders SET amount_paid=%s,verified_amount_paid=%s,payment_method=%s,
                            payment_reference=%s,payment_status=%s,
                            payment_updated_at=CURRENT_TIMESTAMP
                        WHERE id=%s
                    """, (new_paid, new_paid, method, reference,
                          payment_state(order["total_amount"], new_paid), order_id))

                    cur.execute("""
                        INSERT INTO merchant_wallet_accounts(provider,currency,account_label)
                        VALUES(%s,%s,%s)
                        ON CONFLICT(provider,currency) DO NOTHING
                    """, (method, currency, "حساب المتجر"))
                    cur.execute("""
                        SELECT id FROM merchant_wallet_accounts
                        WHERE provider=%s AND currency=%s FOR UPDATE
                    """, (method, currency))
                    account_id = cur.fetchone()["id"]
                    cur.execute("""
                        INSERT INTO merchant_wallet_transactions(
                            account_id,transaction_type,amount,provider_reference,
                            order_id,note,verified_by
                        ) VALUES(%s,'قبض',%s,%s,%s,%s,'admin')
                    """, (account_id, amount, reference, order_id,
                          note or "تأكيد استلام دفعة طلب"))

                else:
                    return "الإجراء غير معروف.", 400

                con.commit()
                return redirect("/admin")

            selected_category = (request.args.get("category", "") or "").strip()
            if selected_category not in CATEGORIES:
                selected_category = ""
            if selected_category:
                cur.execute("SELECT * FROM products WHERE category=%s ORDER BY id DESC", (selected_category,))
            else:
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
                SELECT COALESCE(SUM(amount),0) AS n
                FROM payment_transactions WHERE currency='DZD' AND amount > 0 AND verified=TRUE
            """)
            collected = cur.fetchone()["n"]

            # Dashboard chart: payment transactions grouped by month.
            # Uses the existing transaction table; no schema changes.
            cur.execute("""
                SELECT
                    to_char(gs.month_start, 'MM/YYYY') AS label,
                    COALESCE(SUM(pt.amount), 0) AS amount,
                    date_trunc('month', gs.month_start) AS month_start
                FROM generate_series(
                    date_trunc('month', CURRENT_DATE) - INTERVAL '5 months',
                    date_trunc('month', CURRENT_DATE),
                    INTERVAL '1 month'
                ) AS gs(month_start)
                LEFT JOIN payment_transactions pt
                    ON date_trunc('month', pt.created_at) = gs.month_start AND pt.currency='DZD' AND pt.amount > 0 AND pt.verified=TRUE
                GROUP BY gs.month_start
                ORDER BY gs.month_start
            """)
            monthly_chart = cur.fetchall()
            max_monthly = max(
                [float(row["amount"] or 0) for row in monthly_chart] or [0]
            )
            for row in monthly_chart:
                amount_value = float(row["amount"] or 0)
                row["height"] = max(
                    4, int((amount_value / max_monthly) * 100)
                ) if max_monthly > 0 else 4

        return render_template_string(
            DASHBOARD_HTML,
            products=products,
            orders=orders,
            categories=CATEGORIES,
            selected_category=selected_category,
            methods=PAYMENT_METHODS,
            pc=pc,
            oc=oc,
            paid_count=paid_count,
            collected=collected,
            monthly_chart=monthly_chart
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


# =====================================================
# INVOICES
# =====================================================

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
        paid = order["verified_amount_paid"] or Decimal("0")

        remaining = total - paid if total is not None else None

        return render_template_string("""
<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>فاتورة GDS</title>
<style>
body{font-family:Arial;background:#f2f4f7;padding:20px;color:#24334b}
.invoice{max-width:700px;margin:auto;background:white;padding:28px;border-radius:12px}
h1,.gold{color:#bd9140}
button{padding:12px;background:#142743;color:white;border:0;border-radius:7px}
@media print{.no-print{display:none}body{background:white}}

/* GDS PREMIUM UI LAYER */
:root{--gds-ink:#17243a;--gds-navy:#101b31;--gds-gold:#d9b35f;--gds-muted:#718096;--gds-line:#e7edf4;--gds-bg:#f5f7fb;--gds-shadow:0 12px 34px rgba(16,27,49,.07)}
html{scroll-behavior:smooth}body{font-family:Arial,"Segoe UI",sans-serif!important}a{transition:color .18s,border-color .18s,background .18s}input,select,textarea{font:inherit;max-width:100%;outline:none;transition:border-color .18s,box-shadow .18s}input:focus,select:focus,textarea:focus{border-color:#c8a65b!important;box-shadow:0 0 0 3px #d9b35f22}button{cursor:pointer;transition:transform .18s,filter .18s,box-shadow .18s}button:hover{filter:brightness(1.04);transform:translateY(-1px)}table tr:hover td{background:#fbfcfe}th{font-weight:700!important}</style>
</head>
<body>
<div class="invoice">
<h1>GLOBAL DIGITAL SHOP</h1>
<h2>فاتورة / INVOICE</h2>
<p>رقم الفاتورة: GDS-{{order.id}}</p>
<p>تاريخ الطلب: {{order.created_at}}</p>
<p>اسم المستخدم: {{order.username or 'بدون اسم'}}</p>
<p>Telegram ID: {{order.user_id}}</p>
<hr>
<p>المنتج: {{order.product}}</p>
<p>الإجمالي: {{total if total is not none else 'غير محدد'}} {{order.currency or 'DZD'}}</p>
<p>المدفوع: {{paid}} {{order.currency or 'DZD'}}</p>
<p>المتبقي: {{remaining if remaining is not none else 'غير محدد'}} {{order.currency or 'DZD'}}</p>
<p>طريقة الدفع: {{order.payment_method or 'غير محددة'}}</p>
<p>مرجع الدفع: {{order.payment_reference or 'غير متوفر'}}</p>
<p>حالة الدفع: {{order.payment_status}}</p>
<p>حالة الطلب: {{order.status}}</p>
<hr>
<p>شكراً لثقتكم بنا.</p>
<div class="no-print">
<button onclick="window.print()">طباعة / حفظ PDF</button>
</div>
</div>
</body>
</html>
        """, order=order, total=total, paid=paid, remaining=remaining)

    finally:
        con.close()


# =====================================================
# CUSTOMERS
# =====================================================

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

        return render_template_string("""
<!doctype html>
<html lang="ar" dir="rtl">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>الزبائن</title>
<style>
body{font-family:Arial;background:#101827;color:white;padding:18px}
.wrap{max-width:900px;margin:auto}
.card{background:#1d293b;padding:16px;margin:12px 0;border-radius:10px;overflow-wrap:anywhere}
a{color:#f5c451}
input,button{padding:11px;border-radius:7px;border:0}

/* GDS PREMIUM UI LAYER */
:root{--gds-ink:#17243a;--gds-navy:#101b31;--gds-gold:#d9b35f;--gds-muted:#718096;--gds-line:#e7edf4;--gds-bg:#f5f7fb;--gds-shadow:0 12px 34px rgba(16,27,49,.07)}
html{scroll-behavior:smooth}body{font-family:Arial,"Segoe UI",sans-serif!important}a{transition:color .18s,border-color .18s,background .18s}input,select,textarea{font:inherit;max-width:100%;outline:none;transition:border-color .18s,box-shadow .18s}input:focus,select:focus,textarea:focus{border-color:#c8a65b!important;box-shadow:0 0 0 3px #d9b35f22}button{cursor:pointer;transition:transform .18s,filter .18s,box-shadow .18s}button:hover{filter:brightness(1.04);transform:translateY(-1px)}table tr:hover td{background:#fbfcfe}th{font-weight:700!important}</style>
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
</html>
        """, rows=rows, search=search)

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

        return render_template_string("""
<!doctype html>
<html lang="ar" dir="rtl">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
body{font-family:Arial;background:#101827;color:white;padding:18px}
.card{background:#1d293b;padding:16px;margin:12px 0;border-radius:10px}
a{color:#f5c451}

/* GDS PREMIUM UI LAYER */
:root{--gds-ink:#17243a;--gds-navy:#101b31;--gds-gold:#d9b35f;--gds-muted:#718096;--gds-line:#e7edf4;--gds-bg:#f5f7fb;--gds-shadow:0 12px 34px rgba(16,27,49,.07)}
html{scroll-behavior:smooth}body{font-family:Arial,"Segoe UI",sans-serif!important}a{transition:color .18s,border-color .18s,background .18s}input,select,textarea{font:inherit;max-width:100%;outline:none;transition:border-color .18s,box-shadow .18s}input:focus,select:focus,textarea:focus{border-color:#c8a65b!important;box-shadow:0 0 0 3px #d9b35f22}button{cursor:pointer;transition:transform .18s,filter .18s,box-shadow .18s}button:hover{filter:brightness(1.04);transform:translateY(-1px)}table tr:hover td{background:#fbfcfe}th{font-weight:700!important}</style>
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
<p>الإجمالي: {{o.total_amount if o.total_amount is not none else 'غير محدد'}} {{o.currency or 'DZD'}}</p>
<p>المدفوع: {{o.verified_amount_paid or 0}} {{o.currency or 'DZD'}}</p>
<p>{{o.payment_status}}</p>
<a href="/admin/invoices/{{o.id}}">الفاتورة</a>
</div>
{% endfor %}
<a href="/admin/customers">العودة للزبائن</a>
</html>
        """, customer=customer, uid=user_id, orders=orders)

    finally:
        con.close()


# =====================================================
# DIGITAL DELIVERIES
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
                        SELECT id,user_id,total_amount,verified_amount_paid
                        FROM orders
                        WHERE id=%s
                        FOR UPDATE
                    """, (order_id,))

                    order = cur.fetchone()

                    if not order:
                        return "الطلب غير موجود.", 404

                    if (
                        order["total_amount"] is None
                        or (order["verified_amount_paid"] or 0) < order["total_amount"]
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
                            o.verified_amount_paid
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
                        or (delivery["verified_amount_paid"] or 0)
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

                # Website customers have no Telegram chat_id. Their digital
                # delivery is published securely on their token-protected order page.
                if str(delivery["user_id"]).startswith("web:"):
                    success = True
                else:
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
                    o.verified_amount_paid
                FROM deliveries d
                JOIN orders o ON o.id=d.order_id
                ORDER BY d.id DESC
            """)

            deliveries = cur.fetchall()

            cur.execute("""
                SELECT id,user_id,product,total_amount,verified_amount_paid
                FROM orders
                WHERE total_amount IS NOT NULL
                AND verified_amount_paid >= total_amount
                ORDER BY id DESC
            """)

            paid_orders = cur.fetchall()

        return render_template_string("""
<!doctype html>
<html lang="ar" dir="rtl">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
body{font-family:Arial;background:#f3f5f9;color:#26334a;padding:15px}
.wrap{max-width:950px;margin:auto}
.card{background:white;padding:17px;margin:12px 0;border-radius:11px}
input,select,textarea,button{width:100%;padding:11px;margin:6px 0;box-sizing:border-box;border:1px solid #ddd;border-radius:7px}
button{background:#142743;color:white}
.gold{background:#bd9140}
a{color:#bd9140}

/* GDS PREMIUM UI LAYER */
:root{--gds-ink:#17243a;--gds-navy:#101b31;--gds-gold:#d9b35f;--gds-muted:#718096;--gds-line:#e7edf4;--gds-bg:#f5f7fb;--gds-shadow:0 12px 34px rgba(16,27,49,.07)}
html{scroll-behavior:smooth}body{font-family:Arial,"Segoe UI",sans-serif!important}a{transition:color .18s,border-color .18s,background .18s}input,select,textarea{font:inherit;max-width:100%;outline:none;transition:border-color .18s,box-shadow .18s}input:focus,select:focus,textarea:focus{border-color:#c8a65b!important;box-shadow:0 0 0 3px #d9b35f22}button{cursor:pointer;transition:transform .18s,filter .18s,box-shadow .18s}button:hover{filter:brightness(1.04);transform:translateY(-1px)}table tr:hover td{background:#fbfcfe}th{font-weight:700!important}</style>
<div class="wrap">
<h1>إدارة التسليم الرقمي</h1>
<a href="/admin">لوحة الإدارة</a>
<div class="card">
<h2>تجهيز تسليم</h2>
<form method="post">
""" + csrf_input() + """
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
""" + csrf_input() + """
<input type="hidden" name="action" value="send">
<input type="hidden" name="order_id" value="{{d.order_id}}">
<button class="gold">إرسال إلى Telegram / إعادة المحاولة</button>
</form>
{% endif %}
</div>
{% else %}<p>لا توجد عمليات تسليم.</p>{% endfor %}
</div>
</html>
        """, deliveries=deliveries, paid_orders=paid_orders)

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
# SUBSCRIPTIONS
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
                        or (order["verified_amount_paid"] or 0) < order["total_amount"]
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
                SELECT id,user_id,product,total_amount,verified_amount_paid
                FROM orders
                WHERE total_amount IS NOT NULL
                AND verified_amount_paid >= total_amount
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

        return render_template_string("""
<!doctype html>
<html lang="ar" dir="rtl">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
body{font-family:Arial;background:#f3f5f9;padding:15px;color:#26334a}
.wrap{max-width:950px;margin:auto}
.card{background:white;padding:17px;margin:12px 0;border-radius:11px}
input,select,button{width:100%;padding:11px;margin:6px 0;box-sizing:border-box;border:1px solid #ddd;border-radius:7px}
button{background:#bd9140;color:white;border:0}
a{color:#bd9140}

/* GDS PREMIUM UI LAYER */
:root{--gds-ink:#17243a;--gds-navy:#101b31;--gds-gold:#d9b35f;--gds-muted:#718096;--gds-line:#e7edf4;--gds-bg:#f5f7fb;--gds-shadow:0 12px 34px rgba(16,27,49,.07)}
html{scroll-behavior:smooth}body{font-family:Arial,"Segoe UI",sans-serif!important}a{transition:color .18s,border-color .18s,background .18s}input,select,textarea{font:inherit;max-width:100%;outline:none;transition:border-color .18s,box-shadow .18s}input:focus,select:focus,textarea:focus{border-color:#c8a65b!important;box-shadow:0 0 0 3px #d9b35f22}button{cursor:pointer;transition:transform .18s,filter .18s,box-shadow .18s}button:hover{filter:brightness(1.04);transform:translateY(-1px)}table tr:hover td{background:#fbfcfe}th{font-weight:700!important}</style>
<div class="wrap">
<h1>إدارة الاشتراكات</h1>
<a href="/admin">لوحة الإدارة</a>
<div class="card">
<h2>إنشاء اشتراك</h2>
<form method="post">
""" + csrf_input() + """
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
""" + csrf_input() + """
<input type="hidden" name="action" value="extend">
<input type="hidden" name="subscription_id" value="{{s.id}}">
<input type="number" name="duration_days" min="1" max="3650" value="30" required>
<button>تجديد الاشتراك</button>
</form>
</div>
{% else %}<p>لا توجد اشتراكات.</p>{% endfor %}
</div>
</html>
        """, paid_orders=paid_orders, subscriptions=subscriptions, today=today.isoformat())

    except (ValueError, TypeError) as e:
        con.rollback()
        return str(e) or "بيانات غير صحيحة.", 400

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
# FINANCE
# =====================================================

FINANCE_HTML = """
<!doctype html>
<html lang="ar" dir="rtl">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
body{font-family:Arial;background:#f3f5f9;color:#26334a;padding:16px}
.wrap{max-width:1050px;margin:auto}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:10px}
.card{background:white;padding:16px;border-radius:11px;margin:10px 0}
.num{font-size:22px;color:#bd9140}
table{width:100%;border-collapse:collapse}
td,th{padding:10px;border-bottom:1px solid #ddd;text-align:right}
.scroll{overflow:auto}
a{color:#bd9140}

/* GDS PREMIUM UI LAYER */
:root{--gds-ink:#17243a;--gds-navy:#101b31;--gds-gold:#d9b35f;--gds-muted:#718096;--gds-line:#e7edf4;--gds-bg:#f5f7fb;--gds-shadow:0 12px 34px rgba(16,27,49,.07)}
html{scroll-behavior:smooth}body{font-family:Arial,"Segoe UI",sans-serif!important}a{transition:color .18s,border-color .18s,background .18s}input,select,textarea{font:inherit;max-width:100%;outline:none;transition:border-color .18s,box-shadow .18s}input:focus,select:focus,textarea:focus{border-color:#c8a65b!important;box-shadow:0 0 0 3px #d9b35f22}button{cursor:pointer;transition:transform .18s,filter .18s,box-shadow .18s}button:hover{filter:brightness(1.04);transform:translateY(-1px)}table tr:hover td{background:#fbfcfe}th{font-weight:700!important}</style>
<div class="wrap">
<h1>الإدارة المالية</h1>
<p><a href="/admin">لوحة الإدارة</a> | <a href="/admin/expenses">المصاريف</a></p>
<div class="grid">
{% for label,val in [
('إيرادات DZD المؤكدة',total_revenue_dzd),
('إيرادات USD المؤكدة',total_revenue_usd),
('إجمالي المصاريف DZD',total_expenses),
('صافي DZD التقديري',net_profit_dzd),
('إيرادات الشهر DZD',monthly_revenue_dzd),
('إيرادات الشهر USD',monthly_revenue_usd),
('مصاريف الشهر DZD',monthly_expenses),
('صافي الشهر DZD',monthly_profit_dzd),
('إيرادات اليوم DZD',daily_revenue_dzd),
('إيرادات اليوم USD',daily_revenue_usd),
('مصاريف اليوم DZD',daily_expenses),
('صافي اليوم DZD',daily_profit_dzd)
] %}}
<div class="card">{{label}}
<div class="num">{{"%.2f"|format(val|float)}}</div>
</div>
{% endfor %}
</div>
<p>
تعرض إيرادات DZD وUSD كلٌّ على حدة ولا يتم جمع العملتين.
تعتمد التقارير اليومية والشهرية على حركات الدفع المؤكدة فقط.
تبدأ الحركات التاريخية من تاريخ تفعيل التسجيل، ولا يمكن استنتاج
تواريخ التحصيل القديمة غير المسجلة.
</p>
<div class="card">
<h2>التقرير الشهري</h2>
<div class="scroll">
<table>
<tr><th>الشهر</th><th>الإيرادات حسب العملة</th><th>المصاريف</th><th>صافي DZD</th></tr>
{% for r in monthly_rows %}
<tr><td>{{r.month_label}}</td><td>{{r.revenue_dzd}} DZD / {{r.revenue_usd}} USD</td><td>{{r.expenses}} DZD</td><td>{{r.profit_dzd}} DZD</td></tr>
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
</html>
"""


@app.route("/admin/finance")
@admin_page
def admin_finance():
    con = db()
    try:
        with con.cursor() as cur:
            cur.execute("SELECT COALESCE(SUM(amount),0) total FROM payment_transactions WHERE currency='DZD' AND amount > 0 AND verified=TRUE")
            total_revenue_dzd = cur.fetchone()["total"]
            cur.execute("SELECT COALESCE(SUM(amount),0) total FROM payment_transactions WHERE currency='USD' AND amount > 0 AND verified=TRUE")
            total_revenue_usd = cur.fetchone()["total"]
            cur.execute("SELECT COALESCE(SUM(amount),0) total FROM expenses")
            total_expenses = cur.fetchone()["total"]
            cur.execute("SELECT COALESCE(SUM(amount),0) total FROM payment_transactions WHERE currency='DZD' AND amount > 0 AND verified=TRUE AND created_at >= date_trunc('month',CURRENT_DATE)")
            monthly_revenue_dzd = cur.fetchone()["total"]
            cur.execute("SELECT COALESCE(SUM(amount),0) total FROM payment_transactions WHERE currency='USD' AND amount > 0 AND verified=TRUE AND created_at >= date_trunc('month',CURRENT_DATE)")
            monthly_revenue_usd = cur.fetchone()["total"]
            cur.execute("SELECT COALESCE(SUM(amount),0) total FROM expenses WHERE expense_date >= date_trunc('month',CURRENT_DATE)::date")
            monthly_expenses = cur.fetchone()["total"]
            cur.execute("SELECT COALESCE(SUM(amount),0) total FROM payment_transactions WHERE currency='DZD' AND amount > 0 AND verified=TRUE AND created_at::date=CURRENT_DATE")
            daily_revenue_dzd = cur.fetchone()["total"]
            cur.execute("SELECT COALESCE(SUM(amount),0) total FROM payment_transactions WHERE currency='USD' AND amount > 0 AND verified=TRUE AND created_at::date=CURRENT_DATE")
            daily_revenue_usd = cur.fetchone()["total"]
            cur.execute("SELECT COALESCE(SUM(amount),0) total FROM expenses WHERE expense_date=CURRENT_DATE")
            daily_expenses = cur.fetchone()["total"]
            cur.execute("SELECT * FROM expenses ORDER BY expense_date DESC,id DESC LIMIT 10")
            recent_expenses = cur.fetchall()
            cur.execute("""
                WITH x AS (
                    SELECT date_trunc('month',created_at)::date m,
                           SUM(amount) FILTER (WHERE currency='DZD') revenue_dzd,
                           SUM(amount) FILTER (WHERE currency='USD') revenue_usd,
                           0::numeric expenses
                    FROM payment_transactions WHERE amount > 0 AND verified=TRUE GROUP BY 1
                    UNION ALL
                    SELECT date_trunc('month',expense_date)::date m,
                           0::numeric,0::numeric,SUM(amount)
                    FROM expenses GROUP BY 1
                )
                SELECT to_char(m,'YYYY-MM') AS month_label,
                       round(sum(revenue_dzd),2) revenue_dzd,
                       round(sum(revenue_usd),2) revenue_usd,
                       round(sum(expenses),2) expenses,
                       round(sum(revenue_dzd)-sum(expenses),2) profit_dzd
                FROM x GROUP BY m ORDER BY m DESC LIMIT 12
            """)
            monthly_rows = cur.fetchall()
        return render_template_string(
            FINANCE_HTML,
            total_revenue_dzd=total_revenue_dzd,
            total_revenue_usd=total_revenue_usd,
            total_expenses=total_expenses,
            net_profit_dzd=total_revenue_dzd-total_expenses,
            monthly_revenue_dzd=monthly_revenue_dzd,
            monthly_revenue_usd=monthly_revenue_usd,
            monthly_expenses=monthly_expenses,
            monthly_profit_dzd=monthly_revenue_dzd-monthly_expenses,
            daily_revenue_dzd=daily_revenue_dzd,
            daily_revenue_usd=daily_revenue_usd,
            daily_expenses=daily_expenses,
            daily_profit_dzd=daily_revenue_dzd-daily_expenses,
            recent_expenses=recent_expenses,
            monthly_rows=monthly_rows
        )
    except Exception:
        con.rollback()
        app.logger.exception("Finance page failed")
        return "حدث خطأ أثناء تحميل الإدارة المالية.", 500
    finally:
        con.close()


# =====================================================
# MERCHANT WALLET (EXTERNAL PROVIDER LEDGER)
# =====================================================

MERCHANT_WALLET_HTML = """
<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>GDS | محفظة المتجر</title>
<style>
*{box-sizing:border-box}body{margin:0;padding:16px;background:#f3f5f9;color:#26334a;font-family:Arial,"Segoe UI",sans-serif}
.wrap{max-width:1150px;margin:auto}.top{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}
a{color:#a77b2b;text-decoration:none}.card{background:#fff;border:1px solid #e5eaf1;border-radius:13px;padding:17px;margin:13px 0;box-shadow:0 5px 20px #182c4809}
.notice{background:#fff8e8;border:1px solid #f0dfb8;padding:13px;border-radius:10px;line-height:1.8;font-size:13px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px}.account{border:1px solid #e5eaf1;border-radius:11px;padding:13px}.account strong{display:block;font-size:19px;margin-top:8px;overflow-wrap:anywhere}.muted{color:#7b8798;font-size:12px}
input,select,textarea,button{width:100%;padding:11px;margin:5px 0;border:1px solid #dce2eb;border-radius:8px;font:inherit}button{background:#172844;color:white;border:0;font-weight:bold;cursor:pointer}.row{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:8px}.tablewrap{overflow:auto}table{width:100%;border-collapse:collapse;min-width:700px}th,td{text-align:right;padding:11px;border-bottom:1px solid #edf0f4;font-size:12px;white-space:nowrap}th{background:#f8f9fb;color:#6e7b8e}.positive{color:#16845b}.negative{color:#bd4650}.empty{text-align:center;color:#7b8798;padding:18px}

/* GDS PREMIUM UI LAYER */
:root{--gds-ink:#17243a;--gds-navy:#101b31;--gds-gold:#d9b35f;--gds-muted:#718096;--gds-line:#e7edf4;--gds-bg:#f5f7fb;--gds-shadow:0 12px 34px rgba(16,27,49,.07)}
html{scroll-behavior:smooth}body{font-family:Arial,"Segoe UI",sans-serif!important}a{transition:color .18s,border-color .18s,background .18s}input,select,textarea{font:inherit;max-width:100%;outline:none;transition:border-color .18s,box-shadow .18s}input:focus,select:focus,textarea:focus{border-color:#c8a65b!important;box-shadow:0 0 0 3px #d9b35f22}button{cursor:pointer;transition:transform .18s,filter .18s,box-shadow .18s}button:hover{filter:brightness(1.04);transform:translateY(-1px)}table tr:hover td{background:#fbfcfe}th{font-weight:700!important}</style></head><body><div class="wrap">
<div class="top"><div><h1>محفظة المتجر</h1><p class="muted">Merchant Wallet · سجل أرصدة ومقبوضات المتجر لدى مزودي الدفع</p></div><div><a href="/admin">لوحة التحكم</a> · <a href="/admin/finance">التقارير المالية</a></div></div>
<div class="notice"><b>تنبيه أمني:</b> هذه الصفحة دفتر محاسبي لأموال المتجر لدى مزودي الدفع وليست محفظة زبائن. الحسابان المعتمدان: PayPal شخصي بالدولار USD وBaridiMob بالدينار DZD. التحقق يدوي في كليهما: لا تسجل قبضاً ولا تؤكد طلباً إلا بعد رؤية المبلغ فعلياً في حساب المتجر. لا تعتمد على صورة الإيصال وحدها، ولا تضع كلمات المرور أو رموز OTP أو بيانات البطاقات هنا. لا يوجد ربط API تلقائي لحساب PayPal الشخصي في هذا الإصدار.</div>
<div class="card"><h2>أرصدة المتجر حسب المزود والعملة</h2><div class="grid">{% for a in accounts %}<div class="account"><span>{{a.provider}} · {{a.currency}}</span><strong>{{'%.2f'|format(a.balance or 0)}} {{a.currency}}</strong><div class="muted">{{a.account_label or 'حساب التاجر'}}</div></div>{% else %}<div class="empty">لا توجد حركات مسجلة بعد. أضف أول حركة مؤكدة أدناه.</div>{% endfor %}</div></div>
<div class="card"><h2>تسجيل حركة مالية مؤكدة</h2><p class="muted">استعمل «قبض» عند التحقق من استلام المال، و«سحب» أو «استرداد» أو «رسوم» لتسجيل خروج الأموال. «تسوية» تسجل زيادة رصيد مثبتة بكشف المزود.</p>
<form method="post"><input type="hidden" name="action" value="add_transaction">
<div class="row"><div><label>مزود الدفع</label><select name="provider" required>{% for x in providers %}<option value="{{x}}">{{x}}</option>{% endfor %}</select></div>
<div><label>العملة</label><select name="currency" required>{% for x in currencies %}<option value="{{x}}">{{x}}</option>{% endfor %}</select></div>
<div><label>نوع الحركة</label><select name="transaction_type" required><option>قبض</option><option>سحب</option><option>رسوم</option><option>استرداد</option><option>تسوية</option></select></div>
<div><label>المبلغ</label><input name="amount" type="number" min="0.01" step="0.01" required></div>
<div><label>مرجع العملية لدى المزود</label><input name="provider_reference" maxlength="180" placeholder="رقم التحويل أو العملية"></div>
<div><label>رقم الطلب (اختياري)</label><input name="order_id" type="number" min="1" placeholder="مثلاً 125"></div>
<div><label>اسم/وصف الحساب (اختياري)</label><input name="account_label" maxlength="120" placeholder="حساب التاجر الرئيسي"></div></div>
<label>ملاحظات</label><textarea name="note" rows="2" maxlength="1000"></textarea>
<button type="submit">حفظ الحركة المؤكدة</button></form></div>
<div class="card"><h2>آخر الحركات</h2><div class="tablewrap"><table><thead><tr><th>التاريخ</th><th>المزود</th><th>العملة</th><th>النوع</th><th>المبلغ</th><th>مرجع المزود</th><th>الطلب</th><th>ملاحظات</th></tr></thead><tbody>
{% for t in transactions %}<tr><td>{{t.created_at}}</td><td>{{t.provider}}</td><td>{{t.currency}}</td><td>{{t.transaction_type}}</td><td class="{% if t.transaction_type in ['قبض','تسوية'] %}positive{% else %}negative{% endif %}">{{'%.2f'|format(t.amount)}} {{t.currency}}</td><td>{{t.provider_reference or '—'}}</td><td>{{('#'+(t.order_id|string)) if t.order_id else '—'}}</td><td>{{t.note or '—'}}</td></tr>{% else %}<tr><td colspan="8" class="empty">لا توجد حركات بعد.</td></tr>{% endfor %}
</tbody></table></div></div></div></body></html>
"""


@app.route("/admin/wallet", methods=["GET", "POST"])
@admin_page
def admin_merchant_wallet():
    con = db()
    try:
        with con.cursor() as cur:
            if request.method == "POST":
                if request.form.get("action") != "add_transaction":
                    return "الإجراء غير معروف.", 400
                provider = request.form.get("provider", "").strip()
                currency = request.form.get("currency", "").strip().upper()
                tx_type = request.form.get("transaction_type", "").strip()
                amount = money(request.form.get("amount", ""))
                reference = request.form.get("provider_reference", "").strip() or None
                note = request.form.get("note", "").strip() or None
                label = request.form.get("account_label", "").strip() or None
                order_raw = request.form.get("order_id", "").strip()
                order_id = valid_id(order_raw) if order_raw else None
                allowed_types = {"قبض", "سحب", "رسوم", "استرداد", "تسوية"}
                if provider not in MERCHANT_PAYMENT_PROVIDERS:
                    return "مزود الدفع غير معتمد.", 400
                if currency not in MERCHANT_CURRENCIES:
                    return "العملة غير معتمدة.", 400
                if (provider == "PayPal" and currency != "USD") or (provider == "BaridiMob" and currency != "DZD"):
                    return "عملة الحساب لا تطابق مزود الدفع: PayPal بالدولار وBaridiMob بالدينار.", 400
                if tx_type not in allowed_types or amount <= 0:
                    return "بيانات الحركة غير صحيحة.", 400
                if order_id:
                    cur.execute("SELECT id FROM orders WHERE id=%s", (order_id,))
                    if not cur.fetchone():
                        return "رقم الطلب غير موجود.", 404
                cur.execute("""
                    INSERT INTO merchant_wallet_accounts(provider,currency,account_label)
                    VALUES(%s,%s,%s)
                    ON CONFLICT(provider,currency) DO UPDATE
                    SET account_label=COALESCE(EXCLUDED.account_label,merchant_wallet_accounts.account_label)
                    RETURNING id
                """, (provider, currency, label))
                account_id = cur.fetchone()["id"]
                cur.execute("""
                    INSERT INTO merchant_wallet_transactions(
                        account_id,transaction_type,amount,provider_reference,order_id,note,verified_by
                    ) VALUES(%s,%s,%s,%s,%s,%s,'admin')
                """, (account_id, tx_type, amount, reference, order_id, note))
                con.commit()
                return redirect("/admin/wallet")

            cur.execute("""
                SELECT a.id,a.provider,a.currency,a.account_label,
                    COALESCE(SUM(CASE
                        WHEN t.transaction_type IN ('قبض','تسوية') THEN t.amount
                        ELSE -t.amount END),0) AS balance
                FROM merchant_wallet_accounts a
                LEFT JOIN merchant_wallet_transactions t ON t.account_id=a.id
                GROUP BY a.id,a.provider,a.currency,a.account_label
                ORDER BY a.provider,a.currency
            """)
            accounts = cur.fetchall()
            cur.execute("""
                SELECT t.*,a.provider,a.currency
                FROM merchant_wallet_transactions t
                JOIN merchant_wallet_accounts a ON a.id=t.account_id
                ORDER BY t.created_at DESC,t.id DESC LIMIT 100
            """)
            transactions = cur.fetchall()
        return render_template_string(
            MERCHANT_WALLET_HTML, accounts=accounts, transactions=transactions,
            providers=MERCHANT_PAYMENT_PROVIDERS, currencies=MERCHANT_CURRENCIES
        )
    except ValueError as exc:
        con.rollback()
        return str(exc), 400
    except psycopg2.errors.UniqueViolation:
        con.rollback()
        return "هذا المرجع مسجل مسبقاً لهذا الحساب والعملة. تحقق من الحركات قبل إعادة التسجيل.", 409
    except Exception:
        con.rollback()
        app.logger.exception("Merchant wallet page failed")
        return "حدث خطأ أثناء تحميل محفظة المتجر أو حفظ الحركة.", 500
    finally:
        con.close()


# =====================================================
# CUSTOMER WALLET TOP-UP REQUESTS + ADMIN REVIEW
# =====================================================

WALLET_DEPOSIT_HTML = """<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>طلب شحن محفظة GDS</title>
<style>body{font-family:Arial;background:#f3f5f9;color:#243047;padding:18px}.box{max-width:560px;margin:25px auto;background:white;padding:22px;border-radius:14px}input,select,button{width:100%;box-sizing:border-box;padding:12px;margin:7px 0;border:1px solid #d9dfeb;border-radius:8px}button{background:#142743;color:white;border:0;font-weight:bold}.hint{line-height:1.8;color:#58677e;font-size:14px}
/* GDS PREMIUM UI LAYER */
:root{--gds-ink:#17243a;--gds-navy:#101b31;--gds-gold:#d9b35f;--gds-muted:#718096;--gds-line:#e7edf4;--gds-bg:#f5f7fb;--gds-shadow:0 12px 34px rgba(16,27,49,.07)}
html{scroll-behavior:smooth}body{font-family:Arial,"Segoe UI",sans-serif!important}a{transition:color .18s,border-color .18s,background .18s}input,select,textarea{font:inherit;max-width:100%;outline:none;transition:border-color .18s,box-shadow .18s}input:focus,select:focus,textarea:focus{border-color:#c8a65b!important;box-shadow:0 0 0 3px #d9b35f22}button{cursor:pointer;transition:transform .18s,filter .18s,box-shadow .18s}button:hover{filter:brightness(1.04);transform:translateY(-1px)}table tr:hover td{background:#fbfcfe}th{font-weight:700!important}</style>
<div class="box"><p><a href="/" style="color:#8a6a2b;text-decoration:none">← العودة إلى المتجر</a></p><h2>Global Digital Shop</h2><h3>طلب شحن المحفظة</h3>
<p class="hint">أرسل طلباً فقط بعد تنفيذ الدفع إلى حساب المتجر. لا يتم إضافة الرصيد تلقائياً؛ ستراجعه الإدارة بعد التحقق من وصول الأموال.</p>
<form method="post">""" + csrf_input() + r"""
{% if session.get('customer_account_id') %}<p class="hint">سيتم ربط الإيداع بمحفظتك الشخصية في هذا الحساب.</p><label>Telegram ID (اختياري)</label><input name="customer_id" inputmode="numeric" maxlength="40" placeholder="رقم حساب Telegram إن وجد">{% else %}<p class="hint">لإضافة الرصيد إلى محفظة شخصية، سجّل الدخول أو أنشئ حساباً أولاً.</p><label>Telegram ID (للتواصل فقط)</label><input name="customer_id" inputmode="numeric" maxlength="40" required placeholder="رقم حسابك في Telegram">{% endif %}
<label>طريقة الدفع</label><select name="provider" required><option value="PayPal">PayPal — USD</option><option value="BaridiMob">BaridiMob — DZD</option></select>
<label>المبلغ</label><input name="amount" type="number" min="0.01" max="10000000" step="0.01" required>
<label>مرجع الدفع أو ملاحظة (اختياري)</label><input name="customer_reference" maxlength="180" placeholder="لا تضع كلمة مرور أو رمز تحقق">
<button type="submit">إرسال طلب الشحن</button></form>
<p class="hint">PayPal الشخصي وBaridiMob يخضعان للتحقق اليدوي. لا ترسل بيانات الدخول أو OTP لأي شخص.</p></div></html>"""


@app.route("/wallet/deposit", methods=["GET", "POST"])
def wallet_deposit_request():
    if request.method == "GET":
        return render_template_string(WALLET_DEPOSIT_HTML)
    customer_id = request.form.get("customer_id", "").strip()
    account_id = session.get("customer_account_id")
    provider = request.form.get("provider", "").strip()
    reference = request.form.get("customer_reference", "").strip() or None
    try:
        amount = money(request.form.get("amount", ""))
        if customer_id:
            if len(customer_id) > 40 or not customer_id.isdigit():
                raise ValueError("أدخل Telegram ID صحيحاً بالأرقام فقط.")
        elif account_id:
            customer_id = f"web:{account_id}"
        else:
            raise ValueError("أدخل Telegram ID صحيحاً بالأرقام فقط.")
        if provider not in MERCHANT_PAYMENT_PROVIDERS or amount <= 0:
            raise ValueError("بيانات طلب الشحن غير صحيحة.")
        currency = "USD" if provider == "PayPal" else "DZD"
        con = db()
        try:
            with con.cursor() as cur:
                cur.execute("""
                    INSERT INTO wallet_deposit_requests
                    (customer_id,customer_account_id,provider,currency,amount,customer_reference)
                    VALUES(%s,%s,%s,%s,%s,%s) RETURNING id
                """, (customer_id, account_id, provider, currency, amount, reference))
                request_id = cur.fetchone()["id"]
            con.commit()
        finally:
            con.close()
        return (f"<html lang='ar' dir='rtl'><meta charset='utf-8'><body style='font-family:Arial;padding:25px'>"
                f"<h2>تم استلام طلب الشحن #{request_id}</h2><p>الحالة: قيد المراجعة.</p>"
                "<p>لن يضاف الرصيد حتى تتحقق الإدارة من وصول الأموال فعلياً.</p></body></html>")
    except ValueError as exc:
        return f"<p dir='rtl'>{str(exc)}</p><a href='/wallet/deposit'>العودة</a>", 400


WALLET_DEPOSITS_ADMIN_HTML = """<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<style>body{font-family:Arial;background:#f3f5f9;padding:16px;color:#26334a}.wrap{max-width:1050px;margin:auto}.card{background:white;padding:16px;border-radius:12px;margin:12px 0}input,select,button{padding:9px;margin:4px;border:1px solid #ddd;border-radius:7px}button{background:#142743;color:white;border:0}.muted{color:#64748b}
/* GDS PREMIUM UI LAYER */
:root{--gds-ink:#17243a;--gds-navy:#101b31;--gds-gold:#d9b35f;--gds-muted:#718096;--gds-line:#e7edf4;--gds-bg:#f5f7fb;--gds-shadow:0 12px 34px rgba(16,27,49,.07)}
html{scroll-behavior:smooth}body{font-family:Arial,"Segoe UI",sans-serif!important}a{transition:color .18s,border-color .18s,background .18s}input,select,textarea{font:inherit;max-width:100%;outline:none;transition:border-color .18s,box-shadow .18s}input:focus,select:focus,textarea:focus{border-color:#c8a65b!important;box-shadow:0 0 0 3px #d9b35f22}button{cursor:pointer;transition:transform .18s,filter .18s,box-shadow .18s}button:hover{filter:brightness(1.04);transform:translateY(-1px)}table tr:hover td{background:#fbfcfe}th{font-weight:700!important}</style>
<div class="wrap"><h2>طلبات شحن المحفظة</h2><p><a href="/admin/wallet">محفظة المتجر</a> | <a href="/admin/wallet/deposits">طلبات الشحن</a> | <a href="/admin">لوحة الإدارة</a></p>
{% for r in rows %}<div class="card"><h3>طلب #{{r.id}} — {{r.status_label}}</h3><p>العميل: {{r.customer_id}} | {{r.provider}} | {{r.amount}} {{r.currency}}{% if r.customer_account_id %} | مرتبط بمحفظة حساب العميل{% else %} | طلب غير مرتبط بحساب متجر{% endif %}</p><p>مرجع العميل: {{r.customer_reference or '—'}} | تاريخ الطلب: {{r.created_at}}</p>
{% if r.status == 'pending' %}<form method="post">""" + csrf_input() + r"""<input type="hidden" name="request_id" value="{{r.id}}"><input type="hidden" name="action" value="approve"><label>المرجع الذي تحققت منه فعلياً</label><input name="verified_reference" maxlength="180" required placeholder="مرجع العملية الظاهر في حسابك"><input name="admin_note" maxlength="500" placeholder="ملاحظة التحقق (اختياري)"><button type="submit">تأكيد وصول المال وإضافة الحركة</button></form>
<form method="post">""" + csrf_input() + r"""<input type="hidden" name="request_id" value="{{r.id}}"><input type="hidden" name="action" value="reject"><input name="admin_note" maxlength="500" placeholder="سبب الرفض"><button type="submit">رفض الطلب</button></form>{% else %}<p class="muted">تمت المراجعة: {{r.reviewed_at}} — {{r.admin_note or ''}} — مرجع التحقق: {{r.verified_reference or '—'}}</p>{% endif %}</div>{% else %}<div class="card">لا توجد طلبات شحن.</div>{% endfor %}</div></html>"""


@app.route("/admin/wallet/deposits", methods=["GET", "POST"])
@admin_page
def admin_wallet_deposits():
    con = db()
    try:
        with con.cursor() as cur:
            if request.method == "POST":
                request_id = valid_id(request.form.get("request_id", ""))
                action = request.form.get("action", "")
                note = request.form.get("admin_note", "").strip() or None
                cur.execute("""SELECT * FROM wallet_deposit_requests WHERE id=%s FOR UPDATE""", (request_id,))
                dep = cur.fetchone()
                if not dep:
                    return "طلب الشحن غير موجود.", 404
                if dep["status"] != "pending":
                    return "تمت مراجعة هذا الطلب مسبقاً.", 409
                if action == "reject":
                    cur.execute("""UPDATE wallet_deposit_requests SET status='rejected',admin_note=%s,reviewed_by='admin',reviewed_at=CURRENT_TIMESTAMP WHERE id=%s AND status='pending'""", (note, request_id))
                elif action == "approve":
                    verified_ref = request.form.get("verified_reference", "").strip()
                    if not verified_ref or len(verified_ref) > 180:
                        return "مرجع التحقق الفعلي مطلوب.", 400
                    cur.execute("""INSERT INTO merchant_wallet_accounts(provider,currency,account_label) VALUES(%s,%s,%s) ON CONFLICT(provider,currency) DO UPDATE SET account_label=merchant_wallet_accounts.account_label RETURNING id""", (dep["provider"], dep["currency"], "حساب المتجر"))
                    account_id = cur.fetchone()["id"]
                    ledger_ref = verified_ref
                    cur.execute("""INSERT INTO merchant_wallet_transactions(account_id,transaction_type,amount,provider_reference,note,verified_by) VALUES(%s,'قبض',%s,%s,%s,'admin') RETURNING id""", (account_id, dep["amount"], ledger_ref, f"طلب شحن #{request_id}. {note or ''}"))
                    tx_id = cur.fetchone()["id"]
                    if dep.get("customer_account_id"):
                        cur.execute("""INSERT INTO customer_wallet_accounts(customer_account_id,currency,balance)
                            VALUES(%s,%s,0) ON CONFLICT(customer_account_id,currency) DO NOTHING""", (dep["customer_account_id"],dep["currency"]))
                        cur.execute("""SELECT id FROM customer_wallet_accounts WHERE customer_account_id=%s AND currency=%s FOR UPDATE""", (dep["customer_account_id"],dep["currency"]))
                        customer_wallet = cur.fetchone()
                        cur.execute("""UPDATE customer_wallet_accounts SET balance=balance+%s,updated_at=CURRENT_TIMESTAMP WHERE id=%s""", (dep["amount"],customer_wallet["id"]))
                        cur.execute("""INSERT INTO customer_wallet_transactions(wallet_account_id,transaction_type,amount,reference,description)
                            VALUES(%s,'إيداع',%s,%s,%s)""", (customer_wallet["id"],dep["amount"],f"deposit:{request_id}",f"إيداع مؤكد عبر {dep['provider']} — طلب #{request_id}"))
                    cur.execute("""UPDATE wallet_deposit_requests SET status='approved',verified_reference=%s,admin_note=%s,reviewed_by='admin',reviewed_at=CURRENT_TIMESTAMP,wallet_transaction_id=%s WHERE id=%s AND status='pending'""", (verified_ref, note, tx_id, request_id))
                    if cur.rowcount != 1:
                        raise ValueError("تعذر اعتماد الطلب؛ أعد تحميل الصفحة.")
                else:
                    return "إجراء غير معروف.", 400
                con.commit()
                if action == "approve":
                    try:
                        send(dep["customer_id"], f"تم اعتماد طلب شحن المحفظة #{request_id} بقيمة {dep['amount']} {dep['currency']} بعد التحقق من وصول الدفع.")
                    except Exception:
                        app.logger.exception("Could not notify wallet depositor")
                return redirect("/admin/wallet/deposits")
            cur.execute("""SELECT *, CASE status WHEN 'pending' THEN 'قيد المراجعة' WHEN 'approved' THEN 'معتمد' ELSE 'مرفوض' END AS status_label FROM wallet_deposit_requests ORDER BY CASE WHEN status='pending' THEN 0 ELSE 1 END,created_at DESC LIMIT 250""")
            rows = cur.fetchall()
        return render_template_string(WALLET_DEPOSITS_ADMIN_HTML, rows=rows)
    except psycopg2.errors.UniqueViolation:
        con.rollback()
        return "مرجع الدفع مسجل مسبقاً. لم تتم إضافة أي رصيد.", 409
    except Exception:
        con.rollback()
        app.logger.exception("Wallet deposit review failed")
        return "حدث خطأ أثناء مراجعة طلب الشحن.", 500
    finally:
        con.close()


# =====================================================
# EXPENSES
# =====================================================

EXPENSES_HTML = """
<!doctype html>
<html lang="ar" dir="rtl">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
body{font-family:Arial;background:#f3f5f9;color:#26334a;padding:15px}
.wrap{max-width:950px;margin:auto}
.card{background:white;padding:16px;border-radius:11px;margin:12px 0}
input,select,textarea,button{width:100%;padding:10px;margin:5px 0;box-sizing:border-box;border:1px solid #ddd;border-radius:7px}
button{background:#142743;color:white;border:0}
.danger{background:#a83e43}
a{color:#bd9140}

/* GDS PREMIUM UI LAYER */
:root{--gds-ink:#17243a;--gds-navy:#101b31;--gds-gold:#d9b35f;--gds-muted:#718096;--gds-line:#e7edf4;--gds-bg:#f5f7fb;--gds-shadow:0 12px 34px rgba(16,27,49,.07)}
html{scroll-behavior:smooth}body{font-family:Arial,"Segoe UI",sans-serif!important}a{transition:color .18s,border-color .18s,background .18s}input,select,textarea{font:inherit;max-width:100%;outline:none;transition:border-color .18s,box-shadow .18s}input:focus,select:focus,textarea:focus{border-color:#c8a65b!important;box-shadow:0 0 0 3px #d9b35f22}button{cursor:pointer;transition:transform .18s,filter .18s,box-shadow .18s}button:hover{filter:brightness(1.04);transform:translateY(-1px)}table tr:hover td{background:#fbfcfe}th{font-weight:700!important}</style>
<div class="wrap">
<h1>إدارة المصاريف</h1>
<a href="/admin">لوحة الإدارة</a> |
<a href="/admin/finance">التقارير المالية</a> |
<a href="/admin/wallet">محفظة المتجر</a>
<div class="card"><h2>إجمالي المصاريف: {{total}} DZD</h2></div>
<div class="card">
<h2>إضافة مصروف</h2>
<form method="post">
""" + csrf_input() + """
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
""" + csrf_input() + """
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
""" + csrf_input() + """
<input type="hidden" name="action" value="delete">
<input type="hidden" name="id" value="{{e.id}}">
<button class="danger">حذف المصروف</button>
</form>
</div>
{% else %}<div class="card">لا توجد مصاريف.</div>{% endfor %}
</div>
</html>
"""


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

        return render_template_string(
            EXPENSES_HTML,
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
# APPLICATION START
# =====================================================

# Safe additive initialization.
# No DROP TABLE or TRUNCATE statements are used.

init_db()


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", "10000"))
    )
