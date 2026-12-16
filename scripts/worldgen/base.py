"""Build customers, merchants and ordinary transactions for the mock bank."""

import hashlib
import random
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from services.world.models import (
    Account,
    Card,
    Currency,
    Customer,
    Document,
    FraudScore,
    Merchant,
    MerchantRecord,
    PastDispute,
    Transaction,
    World,
)

CAIRO = ZoneInfo("Africa/Cairo")
TODAY = date(2026, 12, 10)  # the mock bank's fixed "today"; every generated case is filed on this day
HISTORY_DAYS = 180

FIRST = (
    "Amina Basel Celine Dalia Eman Farid Ghada Hany Ines Jana Karim Layla Mazen Nadia Omar Perihan".split()
)
FIRST += "Ramy Salma Tarek Wael Yara Ziad Hoda Sherif".split()
LAST = "Abaza Badawi Darwish Elgohary Fahmy Gamal Haddad Iskander Kamel Lotfy Mansour Nassar Osman".split()
LAST += "Qandil Rashad Sabry Tawfik Wahba Younis Zaki".split()
CITIES = ["Cairo", "Giza", "Alexandria", "Mansoura", "Tanta", "Aswan"]

# merchant_id, name, category, country, recent dispute rate, usual dispute rate
EVERYDAY = [
    ("M-KOSHARYCORNER", "Koshary Corner", "restaurant", "EG", 0.002, 0.002),
    ("M-METROFRESH", "Metro Fresh", "groceries", "EG", 0.001, 0.001),
    ("M-CAIROPHARMA", "Cairo Pharma", "pharmacy", "EG", 0.001, 0.001),
    ("M-DELTAFUEL", "Delta Fuel", "fuel", "EG", 0.002, 0.002),
    ("M-RIDEWAVE", "RideWave", "transport", "EG", 0.004, 0.004),
    ("M-BOOKNOOK", "Book Nook", "books", "EG", 0.002, 0.002),
]
SCENARIO = [
    ("M-LOTUSHOME", "Lotus Home", "home", "EG", 0.004, 0.004),
    ("M-PYRAMIDELEC", "Pyramid Electronics", "electronics", "EG", 0.006, 0.005),
    ("M-SAHARAWEAR", "Sahara Wear", "clothing", "EG", 0.005, 0.005),
    ("M-BLUENILECAFE", "Blue Nile Cafe", "restaurant", "EG", 0.003, 0.003),
    ("M-STREAMMAX", "StreamMax", "subscription", "EG", 0.012, 0.011),
    ("M-FITCLUB", "FitClub Online", "subscription", "EG", 0.010, 0.010),
    ("M-GIZAGADGETS", "Giza Gadgets", "electronics", "EG", 0.094, 0.006),
    ("M-DELTATRAVEL", "Delta Travel", "travel", "EG", 0.015, 0.007),
    ("M-NILEMART", "NileMart", "marketplace", "EG", 0.016, 0.006),
    ("M-ATLASGEAR", "Atlas Gear", "outdoor", "US", 0.004, 0.004),
    ("M-QUICKTOPUP", "QuickTopUp Global", "digital_goods", "US", 0.071, 0.030),
]


def egyptian_iban(digits: str) -> str:
    """Build an IBAN with a valid checksum. Bank code 9999 does not belong to a real bank."""
    body = "9999" + digits
    check = 98 - int(body + "1416" + "00") % 97  # E=14, G=16
    return f"EG{check:02d}{body}"


def card_number(digits: str) -> str:
    """Build a Luhn-valid number in the 9999 99 range, which no card network uses."""
    body = "999999" + digits
    total = 0
    for position, char in enumerate(reversed(body)):
        value = int(char) * (2 if position % 2 == 0 else 1)
        total += value - 9 if value > 9 else value
    return body + str(-total % 10)


@dataclass
class Person:
    customer: Customer
    account: Account
    card: Card


@dataclass
class Builder:
    seed: int
    world: World = field(default_factory=World)
    files: dict[str, bytes] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for mid, name, category, country, rate, usual in EVERYDAY + SCENARIO:
            self.world.merchants.append(
                Merchant(
                    merchant_id=mid,
                    name=name,
                    category=category,
                    country=country,
                    dispute_rate=rate,
                    usual_dispute_rate=usual,
                )
            )

    def next_id(self, prefix: str, start: int) -> str:
        self.counts[prefix] = self.counts.get(prefix, start) + 1
        return f"{prefix}-{self.counts[prefix]}"

    def merchant(self, merchant_id: str) -> Merchant:
        return next(m for m in self.world.merchants if m.merchant_id == merchant_id)

    def person(self, rng: random.Random) -> Person:
        customer_id = self.next_id("C", 10000)
        number = int(customer_id[2:])
        first, last = rng.choice(FIRST), rng.choice(LAST)
        customer = Customer(
            customer_id=customer_id,
            name=f"{first} {last}",
            email=f"{first}.{last}.{number}@example.com".lower(),
            phone=f"+20199{number:07d}",  # 019 is not an Egyptian mobile prefix
            city=rng.choice(CITIES),
            usual_device_id=f"DEV-{number}-A",
        )
        account = Account(
            account_id=self.next_id("A", 55000),
            customer_id=customer_id,
            iban=egyptian_iban(f"{rng.randrange(10**21):021d}"),
            currency="EGP",
        )
        card = Card(
            card_id=self.next_id("K", 70000),
            account_id=account.account_id,
            pan=card_number(f"{rng.randrange(10**9):09d}"),
        )
        self.world.customers.append(customer)
        self.world.accounts.append(account)
        self.world.cards.append(card)
        person = Person(customer, account, card)
        for _ in range(rng.randint(12, 20)):
            merchant_id = rng.choice(EVERYDAY)[0]
            when = moment(rng, rng.randint(1, HISTORY_DAYS))
            self.transaction(rng, person, merchant_id, money(rng, 40, 900), when, channel="in_store")
        return person

    def transaction(
        self,
        rng: random.Random,
        person: Person,
        merchant_id: str,
        amount: Decimal,
        at: datetime,
        *,
        currency: Currency = "EGP",
        score: float | None = None,
        signals: tuple[str, ...] = (),
        **extra: Any,
    ) -> Transaction:
        fields: dict[str, Any] = {
            "txn_id": self.next_id("T", 880000),
            "account_id": person.account.account_id,
            "card_id": person.card.card_id,
            "merchant_id": merchant_id,
            "amount": amount,
            "currency": currency,
            "at": at,
            "channel": "online",
            "city": person.customer.city,
        }
        fields |= extra
        if fields["channel"] == "online" and fields.get("kind", "purchase") == "purchase":
            fields.setdefault("device_id", person.customer.usual_device_id)
        txn = Transaction.model_validate(fields)
        self.world.transactions.append(txn)
        if txn.kind == "purchase":
            value = round(rng.uniform(0.02, 0.30), 2) if score is None else score
            self.world.fraud_scores.append(FraudScore(txn_id=txn.txn_id, score=value, signals=list(signals)))
        return txn

    def merchant_record(
        self, txn: Transaction, kind: str, on: date, note: str, **extra: Any
    ) -> MerchantRecord:
        record_id = self.next_id("R", 30000)
        fields: dict[str, Any] = {
            "record_id": record_id,
            "txn_id": txn.txn_id,
            "kind": kind,
            "on": on,
            "reference": f"REF-{record_id[2:]}",
            "note": note,
        }
        record = MerchantRecord.model_validate(fields | extra)
        self.world.merchant_records.append(record)
        return record

    def past_dispute(self, person: Person, dispute_type: str, amount: Decimal, days_ago: int) -> None:
        self.world.past_disputes.append(
            PastDispute.model_validate(
                {
                    "dispute_id": self.next_id("D", 4000),
                    "customer_id": person.customer.customer_id,
                    "dispute_type": dispute_type,
                    "amount": amount,
                    "currency": "EGP",
                    "filed_on": day(days_ago),
                    "outcome": "refund",
                }
            )
        )

    def document(self, person: Person, filename: str, media_type: str, content: bytes) -> Document:
        doc = Document.model_validate(
            {
                "document_id": filename.rsplit(".", 1)[0],
                "customer_id": person.customer.customer_id,
                "filename": filename,
                "media_type": media_type,
                "sha256": hashlib.sha256(content).hexdigest(),
            }
        )
        self.world.documents.append(doc)
        self.files[filename] = content
        return doc


def day(days_ago: int) -> date:
    return TODAY - timedelta(days=days_ago)


def moment(rng: random.Random, days_ago: int) -> datetime:
    """A daytime moment, so that a gap of minutes or a few hours stays on the same date."""
    return datetime.combine(day(days_ago), time(rng.randint(9, 20), rng.randint(0, 59)), CAIRO)


def money(rng: random.Random, low: int, high: int) -> Decimal:
    return (Decimal(rng.randint(low * 100, high * 100)) / 100).quantize(Decimal("0.01"))
