import re
import secrets
import sqlite3
import time
from pathlib import Path
from datetime import datetime, timezone, timedelta

TOPICS = [
    "💻 Разработка",
    "🎨 Дизайн",
    "🎬 Видео и анимация",
    "✍️ Тексты",
    "📣 Маркетинг",
    "🤖 ИИ и автоматизация",
]
ZONE = timezone(timedelta(hours=2))
PRICE = 10


def now():
    return int(time.time())


def normalize(record):
    topic, title, body, url, contact, date = [
        str(record[k]).strip()
        for k in ("topic", "title", "body", "url", "contact", "date")
    ]
    if not topic.isdigit() or not 1 <= int(topic) <= len(TOPICS):
        raise ValueError("Неверная тема")
    if not (4 <= len(title) <= 120 and 10 <= len(body) <= 2500):
        raise ValueError("Заголовок 4–120 символов, описание 10–2500")
    if not re.fullmatch(r'https://[\w.-]+/[^\s<>"]{1,280}', url):
        raise ValueError("Нужна прямая HTTPS-ссылка на публикацию")
    contact = contact.removeprefix("https://t.me/").lstrip("@")
    if (
        not re.fullmatch(r"[A-Za-z0-9_]{5,32}|[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}", contact)
        or len(contact) > 120
    ):
        raise ValueError("Укажите @username или email")
    if "@" not in contact:
        contact = "@" + contact
    ts = int(datetime.strptime(date, "%Y-%m-%d %H:%M").replace(tzinfo=ZONE).timestamp())
    if ts > now():
        raise ValueError("Дата в будущем")
    return int(topic), title, body, url, contact, ts, ts + 7 * 86400


class Store:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.q = self.db.execute
        self.db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS jobs(
            id INTEGER PRIMARY KEY, topic INT, title TEXT, body TEXT, url TEXT,
            contact TEXT COLLATE NOCASE, published INT, expires INT,
            state TEXT DEFAULT 'review', UNIQUE(url,contact));
        CREATE TABLE IF NOT EXISTS bills(
            ref TEXT PRIMARY KEY, uid INT, job INT, expires INT, hold INT DEFAULT 0);
        CREATE TABLE IF NOT EXISTS payments(
            id INTEGER PRIMARY KEY, charge TEXT UNIQUE, uid INT, job INT, ref TEXT,
            status TEXT, created INT);
        CREATE UNIQUE INDEX IF NOT EXISTS one_sale ON payments(uid,job) WHERE status='paid';
        CREATE INDEX IF NOT EXISTS user_bills ON bills(uid,job);
        """)

    def one(self, *args):
        return self.q(*args).fetchone()

    def add(self, rows):
        valid = [normalize(r) for r in rows]
        added = expired = 0
        with self.db:
            for r in valid:
                if r[-1] <= now():
                    expired += 1
                    continue
                added += self.q(
                    "INSERT OR IGNORE INTO jobs(topic,title,body,url,contact,published,expires) VALUES(?,?,?,?,?,?,?)",
                    r,
                ).rowcount
        return added, expired, len(rows) - added - expired

    def job(self, n):
        return self.one("SELECT * FROM jobs WHERE id=?", (n,))

    def bought(self, u, n):
        return self.one(
            "SELECT * FROM payments WHERE uid=? AND job=? AND status='paid'", (u, n)
        )

    def available(self, u, topic=None):
        return self.q(
            """SELECT * FROM jobs j WHERE state='live' AND expires>?
            AND (? IS NULL OR topic=?) AND NOT EXISTS
            (SELECT 1 FROM payments p WHERE p.uid=? AND p.job=j.id)
            ORDER BY published DESC,id DESC""",
            (now(), topic, topic, u),
        ).fetchall()

    def bill(self, u, n):
        j = self.job(n)
        if not j or j["state"] != "live" or j["expires"] <= now() or self.bought(u, n):
            return
        ref = "single:" + secrets.token_urlsafe(16)
        with self.db:
            self.q(
                "INSERT INTO bills(ref,uid,job,expires) VALUES(?,?,?,?)",
                (ref, u, n, now() + 900),
            )
        return ref

    def checkout(self, u, ref, amount, currency):
        if (amount, currency) != (PRICE, "XTR"):
            return False
        with self.db:
            return (
                self.q(
                    """UPDATE bills SET hold=? WHERE ref=? AND uid=? AND expires>?
                AND job IN (SELECT id FROM jobs WHERE state='live' AND expires>?)
                AND job NOT IN (SELECT job FROM payments WHERE uid=? AND status='paid')
                AND job NOT IN (SELECT job FROM bills WHERE uid=? AND hold>?)""",
                    (now() + 180, ref, u, now(), now(), u, u, now()),
                ).rowcount
                == 1
            )

    def settle(self, u, ref, amount, currency, charge):
        # Grant only after Telegram confirms payment. Duplicate updates are idempotent.
        with self.db:
            previous = self.one("SELECT * FROM payments WHERE charge=?", (charge,))
            if previous:
                return previous if previous["uid"] == u else None
            b = self.one("SELECT * FROM bills WHERE uid=? AND ref=?", (u, ref))
            n = b["job"] if b else 0
            j = self.job(n)
            ok = (
                j
                and b["hold"]
                and amount == PRICE
                and currency == "XTR"
                and not self.one("SELECT id FROM payments WHERE ref=?", (ref,))
                and j["state"] == "live"
                and j["expires"] > now()
                and not self.bought(u, n)
            )
            self.q(
                "INSERT INTO payments(charge,uid,job,ref,status,created) VALUES(?,?,?,?,?,?)",
                (charge, u, n, ref, "paid" if ok else "refund", now()),
            )
            return self.one("SELECT * FROM payments WHERE charge=?", (charge,))

    def refunded(self, charge):
        with self.db:
            self.q("UPDATE payments SET status='returned' WHERE charge=?", (charge,))
