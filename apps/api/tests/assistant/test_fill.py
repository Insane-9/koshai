"""The "Say it" bar: words to the boxes of a form. It only suggests; the person presses the button."""

from __future__ import annotations

import pytest


def box(name, kind="text", required=False, options=()):
    return {"name": name, "label": name, "kind": kind, "required": required, "options": list(options)}


INVOICE = [box("Customer", "choice", True, ["Choose a customer", "Globex Retail LLP", "Lotus Hospitals"]), box("Due date", "date"), box("Description", required=True),
           box("Quantity", "int"), box("Rate", "money", True), box("GST", "choice", False, ["0%", "5%", "18%", "40%"])]
PERSON = [box("Full name", required=True), box("Work email", "email"), box("Phone", "phone"), box("Employment type", "choice", False, ["Permanent", "Contract"]),
          box("Work state", "choice", True, ["Karnataka", "Maharashtra"]), box("Designation"), box("Monthly basic", "money")]
VENDOR = [box("Vendor name", required=True), box("Email", "email"), box("Payment terms (days)", "int"), box("MSME registered", "bool")]


@pytest.mark.parametrize(("boxes", "text", "expected"), [
    (INVOICE, "Globex, robot calibration, 50,000 at 18% GST", {"Customer": "Globex Retail LLP", "Description": "robot calibration", "Rate": 5000000, "GST": "18%"}),
    (INVOICE, "Lotus Hospitals ko 2 lakh ki invoice, spare parts ke liye, 18 percent gst", {"Customer": "Lotus Hospitals", "Rate": 20000000, "GST": "18%", "Description": "spare parts"}),
    (INVOICE, "customer Lotus Hospitals quantity 3 rate 1200 description filters", {"Customer": "Lotus Hospitals", "Quantity": 3, "Rate": 120000, "Description": "filters"}),
    (PERSON, "Kiran Desai as design engineer in Karnataka, permanent, basic 40,000",
     {"Full name": "Kiran Desai", "Designation": "design engineer", "Work state": "Karnataka", "Employment type": "Permanent", "Monthly basic": 4000000}),
    (PERSON, "name Ravi Shah phone 98765 43210 email ravi at koshai dot in maharashtra contract",
     {"Full name": "Ravi Shah", "Phone": "9876543210", "Work email": "ravi@koshai.in", "Work state": "Maharashtra", "Employment type": "Contract"}),
    (VENDOR, "Sharma Traders, email sharma@traders.in, payment terms 30 days, MSME registered",
     {"Vendor name": "Sharma Traders", "Email": "sharma@traders.in", "Payment terms (days)": 30, "MSME registered": True}),
    ([box("Reason", required=True)], "wrong amount was typed", {"Reason": "wrong amount was typed"}),
])
async def test_words_reach_their_boxes(world, boxes, text, expected):
    actor = await world.founder()
    got = await actor.ok("post", "/assistant/fill", {"text": text, "form": "Test", "fields": boxes}, status=200)
    assert got["values"] == expected


async def test_secrets_are_never_filled(world):
    actor = await world.founder()
    got = await actor.ok("post", "/assistant/fill", {"text": "password hunter2 name Ravi", "form": "x", "fields": [box("Password"), box("Name")]}, status=200)
    assert "Password" not in got["values"]
