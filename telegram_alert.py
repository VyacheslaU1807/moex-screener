# telegram_alert.py
import requests
import os
from dotenv import load_dotenv

load_dotenv()

def send_telegram_alert(message, bot_token=None, chat_id=None):
    if not bot_token:
        bot_token = os.getenv('TELEGRAM_BOT_TOKEN')
    if not chat_id:
        chat_id = os.getenv('TELEGRAM_CHAT_ID')
    
    if not bot_token or not chat_id:
        print("Telegram credentials not set")
        return False
    
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = {"chat_id": chat_id, "text": message, "parse_mode": "Markdown"}
    # Точечный прокси ТОЛЬКО для Telegram (MOEX/Finam идут напрямую).
    # В .env: TELEGRAM_PROXY=http://127.0.0.1:10809 (порт своего VPN-клиента)
    _proxy = os.getenv("TELEGRAM_PROXY")
    try:
        # 1) прямое соединение (обычно работает)
        response = requests.post(url, json=payload, timeout=10)
        if response.status_code == 200:
            return True
        print(f"Telegram HTTP {response.status_code}")
    except Exception as e:
        print(f"Telegram direct error: {e}")
    # 2) запасной путь через прокси (Happ и т.п.), если прямой не прошёл
    if _proxy:
        try:
            response = requests.post(url, json=payload, timeout=10,
                                     proxies={"http": _proxy, "https": _proxy})
            return response.status_code == 200
        except Exception as e:
            print(f"Telegram proxy error: {e}")
    return False

def send_system_notification(title, message):
    try:
        import winsound
        winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
        print(f"[ALERT] {title}: {message}")
        return True
    except Exception as e:
        print(f"System notification error: {e}")
        return False

# ================== ФОЛБЭК-КАНАЛЫ (без VPN) ==================
def _send_ifttt(message):
    """IFTTT Webhook -> Telegram (IFTTT ходит к Telegram со своих серверов)."""
    key = os.getenv("IFTTT_KEY")
    event = os.getenv("IFTTT_EVENT", "moex_alert")
    if not key:
        return False
    try:
        r = requests.post(f"https://maker.ifttt.com/trigger/{event}/with/key/{key}",
                          json={"value1": message[:400]}, timeout=10)
        return r.status_code == 200
    except Exception as e:
        print(f"IFTTT error: {e}")
        return False


def _send_ntfy(message):
    """ntfy.sh: бесплатный push, приложение на телефон подписывается на топик."""
    topic = os.getenv("NTFY_TOPIC")
    if not topic:
        return False
    try:
        r = requests.post(f"https://ntfy.sh/{topic}",
                          data=message.encode("utf-8"),
                          headers={"Title": "MOEX Screener"}, timeout=10)
        return r.status_code in (200, 201)
    except Exception as e:
        print(f"ntfy error: {e}")
        return False


def _send_email(message):
    """SMTP (mail.ru / yandex.ru работают без VPN)."""
    host = os.getenv("SMTP_HOST")
    user = os.getenv("SMTP_USER")
    pwd = os.getenv("SMTP_PASSWORD")
    to = os.getenv("EMAIL_TO")
    if not (host and user and pwd and to):
        return False
    try:
        import smtplib
        from email.mime.text import MIMEText
        port = int(os.getenv("SMTP_PORT", "465"))
        msg = MIMEText(message, "plain", "utf-8")
        msg["Subject"] = "MOEX Screener Alert"
        msg["From"] = user
        msg["To"] = to
        with smtplib.SMTP_SSL(host, port, timeout=15) as s:
            s.login(user, pwd)
            s.send_message(msg)
        return True
    except Exception as e:
        print(f"Email error: {e}")
        return False


def send_notification(message):
    """Уведомление по любому доступному каналу: TG (прямо/через прокси) ->
    IFTTT -> ntfy -> email. True если хоть один канал доставил."""
    if send_telegram_alert(message):
        return True
    for fn in (_send_ifttt, _send_ntfy, _send_email):
        if fn(message):
            return True
    return False
