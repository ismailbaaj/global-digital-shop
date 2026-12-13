# Global Digital Shop (GDS)

A Telegram digital products and subscriptions store.

## Features
- Telegram bot integration
- Product catalog
- Arabic, English and French support (initial setup)
- Admin access configuration
- Health check endpoint

## Deployment

Deploy this repository on Render.

### Required environment variables

- BOT_TOKEN
- ADMIN_CHAT_ID
- WEBHOOK_SECRET

### Build command

pip install -r requirements.txt

### Start command

gunicorn app:app

## Health check

/health
