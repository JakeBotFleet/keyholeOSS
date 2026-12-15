"""One-use mailbox checks for the community service, separate from agent credentials."""

import hmac
import os
import re
import secrets
from time import time

import httpx
from starlette.exceptions import HTTPException

from research_inbox import store


def address(value):
    from email_validator import EmailNotValidError, validate_email

    try:
        email = validate_email(value.strip(), check_deliverability=False, allow_smtputf8=False)
    except EmailNotValidError:
        raise HTTPException(400, "Enter a valid email address.") from None
    return email.ascii_email.lower()


def _send(email, subject, text):
    key = os.getenv("RESEND_API_KEY")
    if not key:
        raise HTTPException(503, "Email delivery isn’t configured on this preview yet.")
    sender = os.getenv("KEYHOLE_FROM_EMAIL", "accounts@mail.keyholeoss.org")
    try:
        response = httpx.post(
            "https://api.resend.com/emails",
            headers={"Authorization": f"Bearer {key}"},
            json={
                "from": f"Keyhole <{sender}>",
                "to": [email],
                "subject": subject,
                "text": text + "\n\nIf you didn’t request this email, you can ignore it.",
            },
            timeout=6,
        )
        response.raise_for_status()
        result = response.json()
        if isinstance(result, dict) and result.get("id"):
            return
    except (httpx.HTTPError, ValueError):
        # Provider errors may include the address or request. Never relay or log them.
        pass
    raise HTTPException(503, "We couldn’t send the email. Try again in a minute.")


def issue(path, email, purpose, key):
    now = int(time())
    recipient = store.digest(email)
    with store.transaction(path, write=True) as db:
        # Reserve before contacting Resend, including failed sends. Keep no pending addresses.
        db.execute("DELETE FROM community_mail WHERE sent_at<=?", (now - 86400,))
        total, recent, hourly, last = db.execute(
            """SELECT count(*), count(*) FILTER (WHERE sent_at>?),
                      count(*) FILTER (WHERE recipient=? AND sent_at>?),
                      max(sent_at) FILTER (WHERE recipient=? AND purpose=?)
               FROM community_mail""",
            (now - 60, recipient, now - 3600, recipient, purpose),
        ).fetchone()
        if total >= 90 or recent >= 10 or hourly >= 5:
            raise HTTPException(429, "Email limit reached. Please try again later.")
        if last is not None and now - last < 60:
            raise HTTPException(429, "Wait a minute between requests for a code.")
        delivery = db.execute(
            "INSERT INTO community_mail(recipient,purpose,sent_at) VALUES (?,?,?)",
            (recipient, purpose, now),
        ).lastrowid
        member = db.execute(
            "SELECT username FROM community_members WHERE email=?", (email,)
        ).fetchone()

    # The response to the browser never reveals whether an address is registered.
    if purpose == "register" and member:
        return _send(
            email,
            "Your Keyhole account",
            "You already have an account. Sign in with "
            f"{member[0]} or choose Forgot password to reset your password.",
        )
    if purpose == "reset" and not member:
        return _send(
            email,
            "Your Keyhole request",
            "No account uses this address. Check the "
            "address or choose Register to create an account.",
        )

    code = f"{secrets.randbelow(100_000_000):08d}"
    action = "Verify your email" if not member else f"Reset the password for {member[0]}"
    subject = "Verify your Keyhole email" if not member else "Reset your Keyhole password"
    _send(
        email,
        subject,
        f"{action} with this code:\n\n{code}\n\n"
        "Enter it in Keyhole within 15 minutes. Never share it with anyone, including an agent.",
    )

    # Keep the previous code usable if delivery fails. Never hold SQLite open over HTTP.
    with store.transaction(path, write=True) as db:
        db.execute(
            "UPDATE community_mail SET proof=NULL WHERE recipient=? AND purpose=? AND id<?",
            (recipient, purpose, delivery),
        )
        db.execute(
            """UPDATE community_mail SET proof=? WHERE id=? AND NOT EXISTS (
                   SELECT 1 FROM community_mail WHERE recipient=? AND purpose=? AND id>?)""",
            (hmac.digest(key, code.encode(), "sha256"), delivery, recipient, purpose, delivery),
        )


def consume(db, email, purpose, code, key):
    """Call in the account write transaction. Commit failed attempts as well as successes."""
    if not re.fullmatch(r"[0-9]{8}", code):
        return False
    row = db.execute(
        """SELECT id, proof FROM community_mail WHERE recipient=? AND purpose=?
           AND proof IS NOT NULL AND remaining>0 AND sent_at>?""",
        (store.digest(email), purpose, int(time()) - 900),
    ).fetchone()
    if not row:
        return False
    if not hmac.compare_digest(row["proof"], hmac.digest(key, code.encode(), "sha256")):
        db.execute("UPDATE community_mail SET remaining=remaining-1 WHERE id=?", (row["id"],))
        return False
    db.execute("UPDATE community_mail SET proof=NULL WHERE id=?", (row["id"],))
    return True
