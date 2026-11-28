"""E-Mail über SMTP (1.0.124): Einstellungen aus der Umgebung, Status ohne Passwort, Versand mit verständlichen Fehlern.

Weitere Mailtypen kommen als eigene Funktion dazu, die send() mit Betreff und Text aufruft (wie test_mail).
Das Passwort erscheint nie in Status, Protokoll oder Fehlermeldung."""
import os
import re
import smtplib
import socket
import ssl
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr

SECURITY = {"starttls": 587, "ssl": 465, "none": 25}  # SMTP_SECURITY und der passende Standard-Port
ADDR = re.compile(r"[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+")
TIMEOUT = 15


class MailError(Exception):
    """Fehler mit Text für die Oberfläche (deutsch, ohne Passwort)."""


def config(env=None):
    """Einstellungen aus der Umgebung; SMTP_SECURITY unbekannt = starttls, SMTP_PORT leer = Port zur Sicherheit."""
    e = os.environ if env is None else env
    sec = (e.get("SMTP_SECURITY") or "starttls").strip().lower()
    bad_sec = sec not in SECURITY
    if bad_sec:
        sec = "starttls"
    port_raw = (e.get("SMTP_PORT") or "").strip()
    try:
        port = int(port_raw) if port_raw else SECURITY[sec]
    except ValueError:
        port = 0
    return {"host": (e.get("SMTP_HOST") or "").strip(), "port": port, "portRaw": port_raw, "security": sec, "badSecurity": bad_sec,
            "from": (e.get("SMTP_FROM") or "").strip(), "replyTo": (e.get("MAIL_REPLY_TO") or "").strip(),
            "user": (e.get("SMTP_USER") or "").strip(), "password": e.get("SMTP_PASSWORD") or ""}


def problems(c):
    """Was an der Einrichtung fehlt oder nicht stimmt (leer = bereit)."""
    out = []
    if not c["host"]:
        out.append("SMTP_HOST fehlt")
    if not c["from"]:
        out.append("SMTP_FROM fehlt")
    elif not ADDR.fullmatch(parseaddr(c["from"])[1] or ""):
        out.append("SMTP_FROM ist keine E-Mail-Adresse")
    if c["replyTo"] and not ADDR.fullmatch(parseaddr(c["replyTo"])[1] or ""):
        out.append("MAIL_REPLY_TO ist keine E-Mail-Adresse")
    if not 0 < c["port"] < 65536:
        out.append(f"SMTP_PORT «{c['portRaw']}» ist keine Portnummer")
    if c["badSecurity"]:
        out.append("SMTP_SECURITY kennt nur starttls, ssl oder none")
    if c["password"] and not c["user"]:
        out.append("SMTP_PASSWORD ist gesetzt, SMTP_USER fehlt")
    return out


def status(env=None):
    """Für die Einstellungen: was eingerichtet ist, nie das Passwort."""
    c = config(env)
    p = problems(c)
    return {"configured": not p, "problems": p, "host": c["host"], "port": c["port"] or None, "security": c["security"],
            "from": c["from"], "replyTo": c["replyTo"], "user": c["user"], "auth": bool(c["user"]),
            "password": bool(c["password"])}


def _clean(text, c):
    """Fehlertext ohne Passwort (falls ein Server es zurückgibt)."""
    text = str(text)
    if c["password"]:
        text = text.replace(c["password"], "***")
    return text


def _why(e, c):
    """Verständliche Ursache zu einer Ausnahme beim Versand."""
    hp = f"{c['host']}:{c['port']}"
    if isinstance(e, smtplib.SMTPAuthenticationError):
        return "Anmeldung abgelehnt: Benutzer oder Passwort stimmt nicht (SMTP_USER, SMTP_PASSWORD)"
    if isinstance(e, smtplib.SMTPNotSupportedError):
        return "Der Server bietet diese Anmeldung oder STARTTLS nicht an (SMTP_SECURITY prüfen)"
    if isinstance(e, smtplib.SMTPSenderRefused):
        return f"Absender abgelehnt: {c['from']} darf über diesen Server nicht senden (SMTP_FROM)"
    if isinstance(e, smtplib.SMTPRecipientsRefused):
        return "Empfänger abgelehnt: " + ", ".join(e.recipients)
    if isinstance(e, smtplib.SMTPServerDisconnected):
        return f"Der Server {hp} hat die Verbindung getrennt (Port und SMTP_SECURITY passen zusammen?)"
    if isinstance(e, smtplib.SMTPResponseException):
        msg = e.smtp_error.decode("utf-8", "replace") if isinstance(e.smtp_error, bytes) else str(e.smtp_error)
        return f"Der Server antwortet {e.smtp_code}: {msg}"
    if isinstance(e, socket.gaierror):
        return f"Server «{c['host']}» nicht gefunden (SMTP_HOST)"
    if isinstance(e, ConnectionRefusedError):
        return f"Verbindung zu {hp} abgelehnt: Port falsch oder Server aus (SMTP_PORT)"
    if isinstance(e, (socket.timeout, TimeoutError)):
        return f"Keine Antwort von {hp} innert {TIMEOUT} s (Port, Firewall)"
    if isinstance(e, ssl.SSLCertVerificationError):
        return f"Zertifikat von {c['host']} ungültig: {e.verify_message}"
    if isinstance(e, ssl.SSLError):
        return f"Verschlüsselung mit {hp} fehlgeschlagen (passt SMTP_SECURITY «{c['security']}» zum Port?)"
    if isinstance(e, OSError):
        return f"Verbindung zu {hp} fehlgeschlagen: {e.strerror or e}"
    return f"Versand fehlgeschlagen: {type(e).__name__}"


def send(to, subject, text, html=None, env=None):
    """Schickt eine Mail an eine Adresse. MailError mit verständlichem Text, wenn etwas nicht geht."""
    c = config(env)
    p = problems(c)
    if p:
        raise MailError("E-Mail ist nicht eingerichtet: " + ", ".join(p))
    to = (to or "").strip()
    if not ADDR.fullmatch(to):
        raise MailError("Empfänger ist keine E-Mail-Adresse")
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = c["from"], to, subject
    m["Date"], m["Message-ID"] = formatdate(localtime=True), make_msgid(domain=(parseaddr(c["from"])[1].split("@") + [""])[1] or None)
    if c["replyTo"]:
        m["Reply-To"] = c["replyTo"]
    m.set_content(text)
    if html:
        m.add_alternative(html, subtype="html")
    try:
        ctx = ssl.create_default_context()
        if c["security"] == "ssl":
            s = smtplib.SMTP_SSL(c["host"], c["port"], timeout=TIMEOUT, context=ctx)
        else:
            s = smtplib.SMTP(c["host"], c["port"], timeout=TIMEOUT)
        with s:
            s.ehlo()
            if c["security"] == "starttls":
                s.starttls(context=ctx)
                s.ehlo()
            if c["user"]:
                s.login(c["user"], c["password"])
            s.send_message(m)
    except Exception as e:  # noqa: BLE001 – jede Ursache als Text für die Oberfläche
        raise MailError(_clean(_why(e, c), c)) from None


def test_mail(to, app="Smart Albums", env=None):
    """Test-Mail aus den Einstellungen."""
    c = config(env)
    send(to, f"{app}: Test-Mail",
         f"Diese Test-Mail kommt von {app}.\n\nDer Versand über {c['host']}:{c['port']} ({c['security']}) funktioniert.\n", env=env)
