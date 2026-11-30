"""
project/email_verification.py

E-mail verification: we e-mail a link, and opening it proves the person can read that inbox.
The link holds a signed token, so nobody can make a working link without the app's SECRET_KEY.

"""
import os
import smtplib
from email.message import EmailMessage

from flask import current_app, url_for
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

LINK_LIFETIME = 60 * 60 * 24   # how long a link works, in seconds (24 hours)



def _serializer():
    # The salt keeps these tokens from working anywhere else the app signs things with SECRET_KEY
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="email-verification")


def make_token(user):
    return _serializer().dumps({"user_id": user.user_id, "email": user.email})


def read_token(token):
    """Returns (data, None) for a good token, or (None, "expired") / (None, "invalid")."""
    try:
        return _serializer().loads(token, max_age=LINK_LIFETIME), None
    except SignatureExpired:   # this check must come first: SignatureExpired is a kind of BadSignature
        return None, "expired"
    except BadSignature:       # changed, cut short, or made up
        return None, "invalid"


def send_verification_email(user):
    """E-mails the user their link. Returns True if it went out, False if sending failed."""
    link = url_for("verify_email", token=make_token(user), _external=True)
    username = os.getenv("MAIL_USERNAME")
    password = os.getenv("MAIL_PASSWORD")
    if not username or not password:   # no mail settings in .env: print the link instead, for testing
        print(f"\n*** Verification link for {user.email}:\n{link}\n", flush=True)
        return True

    msg = EmailMessage()
    msg["Subject"] = "Confirm your CSN Exam Registration account"
    msg["From"] = username
    msg["To"] = user.email
    msg.set_content(
        f"Hi {user.first_name},\n\n"
        f"Open this link to confirm your e-mail address:\n{link}\n\n"
        "The link works for 24 hours. If you didn't create an account, you can ignore this e-mail.\n"
    )
    try:
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=20) as smtp:
            smtp.starttls()                    # encrypt the connection before logging in
            smtp.login(username, password)
            smtp.send_message(msg)
        return True
    except (smtplib.SMTPException, OSError) as error:   # wrong password, no internet, Gmail said no...
        print("Couldn't send the verification e-mail:", error, flush=True)
        return False
