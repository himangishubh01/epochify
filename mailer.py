"""Send short emails through Gmail, or any other SMTP service."""
import os
import smtplib
import time
from email.message import EmailMessage
from email.utils import formataddr
from socket import gaierror

from dotenv import load_dotenv

load_dotenv()


class MailProblem(Exception):
    pass


def send_mail(to, subject, text):
    sender = os.environ.get("MAIL_ADDRESS")
    password = os.environ.get("MAIL_PASSWORD", "").replace(" ", "")
    if not sender or not password:
        if os.environ.get("VERCEL"):
            raise MailProblem("MAIL_ADDRESS and MAIL_PASSWORD are not set")
        # On your own computer, show the email here so you can still test
        print(f"\n--- Email is not set up, so it's shown here ---\nTo: {to}\n{subject}\n\n{text}\n---\n", flush=True)
        return

    message = EmailMessage()
    message["From"] = formataddr(("Epochify", sender))
    message["To"] = to
    message["Subject"] = subject
    message.set_content(text)
    host = os.environ.get("MAIL_HOST", "smtp.gmail.com")
    for attempt in range(3):
        try:
            with smtplib.SMTP_SSL(host, 465, timeout=15) as server:
                server.login(sender, password)
                server.send_message(message)
            return
        except gaierror as problem:  # the internet dropped for a moment
            if attempt == 2:
                raise MailProblem("The mail server could not be found") from problem
            time.sleep(2)
        except (smtplib.SMTPException, OSError) as problem:
            raise MailProblem(f"{type(problem).__name__}: {problem}") from problem


if __name__ == "__main__":
    address = os.environ.get("MAIL_ADDRESS")
    if not address:
        raise SystemExit("Add MAIL_ADDRESS and MAIL_PASSWORD to .env first.")
    try:
        send_mail(address, "Epochify email test", "It works! Epochify can send emails.")
    except MailProblem as problem:
        raise SystemExit(f"The email was not sent. {problem}")
    print("Sent! Check the inbox of", address)
