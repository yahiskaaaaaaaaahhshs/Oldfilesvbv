# VBV Bot (Braintree 3DS)

## Termux
```bash
pkg update && pkg upgrade
pkg install python git
pip install -r requirements.txt
cp .env.example .env
# edit .env -> BOT_TOKEN
python bot.py
