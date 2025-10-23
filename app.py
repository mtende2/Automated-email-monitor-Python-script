import imaplib
import email
from email.header import decode_header
from bs4 import BeautifulSoup
import time
from datetime import datetime
import mysql.connector
import threading
from dotenv import load_dotenv
import os
import logging
import sys
import requests
from urllib.parse import urlencode
import re


sys.stdout.reconfigure(encoding='utf-8')



# Load environment variables from .env
load_dotenv()

# ==========================
# CONFIGURATION
# ==========================
# Access them
IMAP_SERVER = os.getenv("IMAP_SERVER")
EMAIL_ACCOUNT = os.getenv("EMAIL_ACCOUNT")
PASSWORD = os.getenv("EMAIL_PASSWORD")

DB_CONFIG = {
    "host": os.getenv("DB_HOST"),
    "user": os.getenv("DB_USER"),
    "password": os.getenv("DB_PASSWORD"),
    "database": os.getenv("DB_NAME")
}





# Create logs directory if not exists
os.makedirs("logs", exist_ok=True)

# Create logger
logger = logging.getLogger("email_logger")
logger.setLevel(logging.INFO)

# Create formatter
formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")

# Console handler (terminal)
console_handler = logging.StreamHandler()
console_handler.setLevel(logging.INFO)
console_handler.setFormatter(formatter)

# File handler
file_handler =logging.FileHandler("logs/email_reader.log", encoding="utf-8")
file_handler.setLevel(logging.INFO)
file_handler.setFormatter(formatter)

# Add handlers to logger
logger.addHandler(console_handler)
logger.addHandler(file_handler)


# ==========================
# DATABASE
# ==========================
def connect_db():
    return mysql.connector.connect(**DB_CONFIG)

def ensure_table_exists():
    conn = connect_db()
    cursor = conn.cursor()
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS emails (
        id INT AUTO_INCREMENT PRIMARY KEY,
        email_id VARCHAR(255) UNIQUE,
        subject TEXT,
        sender VARCHAR(255),
        receiver VARCHAR(255),
        raw_email LONGBLOB,
        text_email LONGTEXT,
        time DATETIME,
        status ENUM('PENDING','PROCESSED','NEEDS_RECONCILIATION') DEFAULT 'PENDING',
        failed_numbers TEXT NULL,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
    )
    """)
    conn.commit()
    conn.close()

def email_exists(email_id):
    conn = connect_db()
    cursor = conn.cursor()
    cursor.execute("SELECT id FROM emails WHERE email_id = %s", (email_id,))
    result = cursor.fetchone()
    conn.close()
    return result is not None

def save_email(email_id, subject, sender, receiver, raw_email, text_email, time_str, status="PROCESSED", failed_numbers=None):
    conn = connect_db()
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO emails (email_id, subject, sender, receiver, raw_email, text_email, time, status, failed_numbers, created_at, updated_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, NOW(), NOW())
    """, (email_id, subject, sender, receiver, raw_email, text_email, time_str, status, failed_numbers))
    conn.commit()
    conn.close()
    
    
def clean_roomalert_body(message_body: str) -> str:
    """
    Removes Room Alert email footer and trims extra whitespace.
    """
    # Common footer phrase in Room Alert emails
    footer_start = "You are receiving this email because"
    
    # If found, cut everything after it
    if footer_start in message_body:
        message_body = message_body.split(footer_start)[0]
    
    # Remove excessive blank lines
    message_body = "\n".join([line.strip() for line in message_body.splitlines() if line.strip()])
    
    return message_body.strip()



# ==========================
# SMS SENDER (placeholder)
# ==========================
def send_sms(email_id, subject, message_body,mobileno):
    logger.info(f"📱 Sending SMS for {email_id} - {subject}")
    """
    Sends an SMS using configured gateway credentials.
    Returns the API response.
    """

    # Disable SMS sending in development environment
    if os.getenv("APP_ENV") == "development":
        logger.info("📴 SMS sending disabled in development mode.")
        return True

    # Load credentials from environment
    sender = os.getenv("SENDER")
    user_id = os.getenv("USER_ID")
    sms_gateway_url = os.getenv("SMS_GATEWAY_URL")
    passkey = os.getenv("PASS_KEY")
    
    
    message_body = clean_roomalert_body(message_body)
    
    full_message = f"{subject}\n\n{message_body}".strip()

    # Encode message parameters
    params = {
        "User_ID": user_id,
        "passkey": passkey,
        "service": 1,
        "sender": sender,
        "dest": mobileno,
        "msg": full_message,
    }

    # Construct full URL
    url = f"{sms_gateway_url}{urlencode(params)}"
    
    # logger.info(f"url: {url}")

    try:
        response = requests.get(url, timeout=10)
        response.raise_for_status()
        logger.info(response)
        logger.info(f"✅ SMS sent to {mobileno}. Response: {response.text}")
        return response.text
    except requests.RequestException as e:
        logger.error(f"❌ Failed to send SMS to {mobileno}: {e}")
        return None
    


# ==========================
# CONNECT TO MAILBOX
# ==========================
def connect_mailbox():
    try:
        mail = imaplib.IMAP4_SSL(IMAP_SERVER)
        mail.login(EMAIL_ACCOUNT, PASSWORD)
        mail.select("INBOX")
        logger.info(f"✅ Connected to {IMAP_SERVER}")
        return mail
    except Exception as e:
        logger.error(f"❌ Connection failed: {e}")
        return None


# ==========================
# EXTRACT BODY AS CLEAN TEXT
# ==========================
def get_email_body(msg):
    body = ""
    if msg.is_multipart():
        for part in msg.walk():
            content_type = part.get_content_type()
            content_disposition = str(part.get("Content-Disposition", ""))

            if "attachment" in content_disposition:
                continue

            try:
                if content_type == "text/html":
                    html = part.get_payload(decode=True).decode(errors="ignore")
                    soup = BeautifulSoup(html, "html.parser")
                    body = soup.get_text(separator="\n", strip=True)
                    break
                elif content_type == "text/plain" and not body:
                    body = part.get_payload(decode=True).decode(errors="ignore")
            except Exception as e:
                logger.error(f"⚠️ Error decoding part: {e}")
    else:
        content_type = msg.get_content_type()
        try:
            if content_type == "text/html":
                html = msg.get_payload(decode=True).decode(errors="ignore")
                soup = BeautifulSoup(html, "html.parser")
                body = soup.get_text(separator="\n", strip=True)
            elif content_type == "text/plain":
                body = msg.get_payload(decode=True).decode(errors="ignore")
        except Exception as e:
            logger.error(f"⚠️ Error decoding message: {e}")
    return body.strip()


# ==========================
# PROCESS EMAIL
# ==========================
def process_email(mail, num):
    status, msg_data = mail.fetch(num, "(RFC822)")
    if status != "OK":
        return

    raw_msg = msg_data[0][1]
    msg = email.message_from_bytes(raw_msg)
    message_id = msg.get("Message-ID", num.decode())
    sender = msg.get("From", "")
    receiver = msg.get("To", "")
    date_str = msg.get("Date", "")
    subject, encoding = decode_header(msg.get("Subject", ""))[0]
    if isinstance(subject, bytes):
        subject = subject.decode(encoding or "utf-8", errors="ignore")

    body = get_email_body(msg)

    if not email_exists(message_id):
        logger.info(f"📩 New email found: {subject}")
        
        success, failed_numbers = notify_recipients(message_id, subject, body)
        status = "PROCESSED" if success else "NEEDS_RECONCILIATION"

        failed_numbers_str = ",".join(failed_numbers) if failed_numbers else None

        save_email(
            message_id,
            subject,
            sender,
            receiver,
            raw_msg,
            body,
            datetime.now(),
            status,
            failed_numbers_str
        )
    else:
        logger.warning(f"⏩ Email {message_id} already processed.")

def notify_recipients(email_id, subject, message_body):
    """
    Reads comma-separated phone numbers from .env (ALERT_NUMBERS),
    validates them, and sends an SMS to each valid number.
    Returns a tuple (success, failed_numbers_list)
    """
    alert_numbers = os.getenv("ALERT_NUMBERS", "")
    if not alert_numbers:
        logger.warning("⚠️ No phone numbers configured in ALERT_NUMBERS.")
        return False, []

    numbers = [n.strip() for n in alert_numbers.split(",") if n.strip()]
    failed_numbers = []
    all_success = True

    for mobileno in numbers:
        if not re.fullmatch(r"254\d{9}", mobileno):
            logger.error(f"❌ Invalid phone number skipped: {mobileno}")
            failed_numbers.append(mobileno)
            all_success = False
            continue

        logger.info(f"📱 Sending SMS to {mobileno} ...")
        
        response = send_sms(email_id, subject, message_body, mobileno)

        if not response:
            failed_numbers.append(mobileno)
            all_success = False

    return all_success, failed_numbers

def mark_as_read(mail, email_ids):
    r"""
    Marks the specified emails as read (\Seen).
    :param mail: Active IMAP connection
    :param email_ids: List of email IDs (as bytes or strings)
    """
    if not email_ids:
        return

    for eid in email_ids:
        try:
            # Add the \Seen flag
            mail.store(eid, '+FLAGS', '\\Seen')
            logger.info(f"✅ Marked email {eid.decode() if isinstance(eid, bytes) else eid} as read.")
        except Exception as e:
            logger.error(f"⚠️ Failed to mark {eid} as read: {e}")



# ==========================
# POLLING CHECK
# ==========================
def check_emails():
    mail = connect_mailbox()
    if not mail:
        return

    status, data = mail.search(None, '(UNSEEN FROM "Alerts@RoomAlert.com")')
    if status != "OK":
        logger.info("❌ Failed to fetch emails.")
        mail.logout()
        return

    for num in data[0].split():
        process_email(mail, num)
        mark_as_read(mail, [num])

    mail.logout()


# ==========================
# IDLE LISTENER
# ==========================
def idle_listener():
    mail = connect_mailbox()
    if not mail:
        return

    logger.info("🕒 IDLE listener started... waiting for new emails...")
    while True:
        try:
            tag = mail._new_tag()
            mail.send(f"{tag} IDLE\r\n".encode())
            response = mail.readline()
            if not response.startswith(b'+'):
                logger.info("⚠️ IDLE not acknowledged, retrying...")
                time.sleep(5)
                continue

            resp = mail.readline()
            if b"EXISTS" in resp:
                logger.info("📥 New email detected via IDLE")
                mail.send(f"DONE\r\n".encode())
                mail.readline()
                check_emails()

        except Exception as e:
            logger.error(f"⚠️ IDLE error: {e}")
            time.sleep(10)
            mail = connect_mailbox()


# ==========================
# MAIN LOOP
# ==========================
if __name__ == "__main__":
    ensure_table_exists()
    logger.info("📨 Room Alert Email Monitor Running...")

    # Run IDLE listener in a thread
    threading.Thread(target=idle_listener, daemon=True).start()

    # Poll every 1 minute
    while True:
        check_emails()
        # send_sms('test_id', 'TEST', 'THIS IS A TEST EMAIL', '254759666898')
        time.sleep(30)
        logger.info('1 minute elapsed. Polling...')
