"""Turn evidence text into files with a real text layer. Output is byte-for-byte repeatable."""

from datetime import date, datetime, time
from email.message import EmailMessage
from email.utils import format_datetime

from fpdf import FPDF

from scripts.worldgen.base import CAIRO


def pdf(title: str, lines: list[str], on: date) -> bytes:
    document = FPDF()
    document.set_compression(False)  # compressed bytes can differ between zlib versions
    document.set_creation_date(datetime.combine(on, time(12), CAIRO))
    document.add_page()
    document.set_font("Helvetica", style="B", size=16)
    document.cell(text=title, new_x="LMARGIN", new_y="NEXT")
    document.set_font("Helvetica", size=11)
    for line in lines:
        document.multi_cell(w=0, text=line or " ", new_x="LMARGIN", new_y="NEXT")
    return bytes(document.output() or b"")


def email(sender: str, to: str, subject: str, lines: list[str], on: date) -> bytes:
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = sender, to, subject
    message["Date"] = format_datetime(datetime.combine(on, time(10, 30), CAIRO))
    message.set_content("\n".join(lines))
    return message.as_bytes()


def chat(lines: list[str]) -> bytes:
    return ("\n".join(lines) + "\n").encode()
