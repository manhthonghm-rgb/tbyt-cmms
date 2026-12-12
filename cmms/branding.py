"""Local presentation settings. Only substitute escaped, plain text in HTML."""
from html import escape
import os

def organization():
    name = os.getenv("CMMS_ORGANIZATION", "").strip() or "CMMS Community"
    if len(name)>100 or any(not c.isprintable() for c in name):
        raise ValueError("CMMS_ORGANIZATION expects 1 to 100 printable characters")
    return name

def render(content):
    return content.replace(b"__ORGANIZATION__", escape(organization()).encode("utf-8"))
