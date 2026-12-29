import asyncio
import logging
import os
import json
from datetime import datetime
from pathlib import Path
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.types import (
    InlineKeyboardButton as Button,
    InlineKeyboardMarkup,
    LabeledPrice,
    LinkPreviewOptions,
)
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramAPIError
from store import Store, PRICE, TOPICS, ZONE, now

ADMIN = int(os.getenv("ADMIN_ID", "7325597184"))
SUPPORT = os.getenv("SUPPORT", "bannermark").lstrip("@")
SALES = os.getenv("ENABLE_STARS", "1") == "1"
router = Router()
router.message.filter(F.chat.type == "private")
router.callback_query.filter(F.message.chat.type == "private")
db: Store
HOME = ("‹ В меню", "home")
TERMS = """Otkli  /  Условия покупки

10 ⭐ за одну карточку из открытых источников. В неё входят описание задачи, контакт и ссылка на публикацию. Карточка приходит после подтверждения Telegram и сохраняется в «Моих заказах».

Другие исполнители тоже могут открыть этот заказ. Автор может закрыть набор в любой момент. Ответ, выбор исполнителем и заработок не гарантированы.

Если карточка не пришла, контакт неверный или заказ уже был закрыт при покупке, сообщите номер покупки в поддержку для проверки и возврата. Бот хранит ваш Telegram ID и данные покупки для выдачи и возвратов."""
ADD = """Пришлите JSON-файл или одно сообщение по образцу для сегодняшней публикации.

 /add 2
Обложка для выпуска
https://t.me/channel/123
@username
Описание задачи и условия отклика

Отправьте команду без начального пробела. Все заявки сначала попадают на проверку.

""" + "\n".join(f"{i} · {t}" for i, t in enumerate(TOPICS, 1))


def kb(*rows):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                Button(
                    text=t,
                    **(
                        {"url": v} if v.startswith("https://") else {"callback_data": v}
                    ),
                )
            ]
            for t, v in rows
        ]
    )


def date(j):
    return datetime.fromtimestamp(j["published"], ZONE).strftime("%d.%m · %H:%M")


def full(j):
    return f"№{j['id']}  /  {TOPICS[j['topic']-1]}\n{j['title']}\n{date(j)} Калининград\n\n{j['body']}\n\nОтклик → {j['contact']}\n{j['url']}"


async def card(bot, p):
    j = db.job(p["job"])
    links = []
    if j["contact"].startswith("@"):
        links.append(("Написать в Telegram", "https://t.me/" + j["contact"][1:]))
    await bot.send_message(
        p["uid"],
        f"Покупка №{p['id']}  ·  10 ⭐\n\n" + full(j),
        reply_markup=kb(*links, ("Публикация", j["url"]), HOME),
    )


async def refund(bot, p):
    if not p or p["status"] == "returned":
        return
    try:
        await bot.refund_star_payment(
            user_id=p["uid"], telegram_payment_charge_id=p["charge"]
        )
    except TelegramAPIError as e:
        if "CHARGE_ALREADY_REFUNDED" not in str(e):
            await bot.send_message(
                ADMIN, f"Возврат №{p['id']} требует проверки. /refund {p['id']}"
            )
            await bot.send_message(
                p["uid"], f"Проверяем возврат №{p['id']}. Поддержка @{SUPPORT}"
            )
            return
    db.refunded(p["charge"])
    await bot.send_message(
        p["uid"], f"Возврат по покупке №{p['id']} оформлен в Telegram."
    )


@router.pre_checkout_query()
async def check(q):
    ok = SALES and db.checkout(
        q.from_user.id, q.invoice_payload, q.total_amount, q.currency
    )
    await q.answer(
        ok=ok,
        error_message=(
            None
            if ok
            else "Счёт устарел, уже обрабатывается или заказ недоступен. Проверьте «Мои заказы»."
        ),
    )


@router.message(F.successful_payment)
async def paid(m):
    s = m.successful_payment
    if not s.invoice_payload.startswith("single:"):
        await m.bot.send_message(
            ADMIN, f"Платёж из прежней версии бота от {m.chat.id}. Проверьте вручную."
        )
        return
    p = db.settle(
        m.chat.id,
        s.invoice_payload,
        s.total_amount,
        s.currency,
        s.telegram_payment_charge_id,
    )
    if p and p["status"] == "paid":
        await card(m.bot, p)
    elif p and p["status"] == "refund":
        await refund(m.bot, p)


@router.message(F.refunded_payment)
async def returned(m):
    db.refunded(m.refunded_payment.telegram_payment_charge_id)


async def home(m):
    u = m.chat.id
    jobs = db.available(u)
    buttons = [
        (f"{name}  ·  {sum(j['topic']==i for j in jobs)}", f"list:{i}:0")
        for i, name in enumerate(TOPICS, 1)
    ]
    buttons += [("🗂 Мои заказы", "list:0:0"), ("Условия и поддержка", "help")]
    if u == ADMIN:
        buttons.append(("Управление", "admin"))
    await m.answer(
        "Otkli  /  Заказы\n\nВыберите направление. Сначала посмотрите задачу, затем откройте контакт за 10 ⭐. Без подписки."
        + ("\n\nПродажи приостановлены." if not SALES else ""),
        reply_markup=kb(*buttons),
    )


async def admin(m):
    stats = db.one("""SELECT count(*) AS sales FROM payments WHERE status='paid'""")[
        "sales"
    ]
    pending = db.one(
        "SELECT count(*) FROM jobs WHERE state='review' AND expires>?", (now(),)
    )[0]
    issues = db.q(
        "SELECT id FROM payments WHERE status='refund' ORDER BY id DESC LIMIT 10"
    ).fetchall()
    await m.answer(
        f"Управление  /  Otkli\n\nПокупок без возврата · {stats}\nСумма · {stats*PRICE} ⭐\nНа проверке · {pending}\nПродажи · {'включены' if SALES else 'выключены'}"
        + "".join(f"\nПроверить возврат /refund {p[0]}" for p in issues),
        reply_markup=kb(
            ("Проверить заявки", "review"),
            ("Добавить", "add"),
            ("Снять с продажи", "list:9:0"),
            HOME,
        ),
    )


async def review(m):
    j = db.one(
        "SELECT * FROM jobs WHERE state='review' AND expires>? ORDER BY published DESC,id DESC LIMIT 1",
        (now(),),
    )
    if not j:
        return await m.answer(
            "Очередь пуста.", reply_markup=kb(("Управление", "admin"), HOME)
        )
    await m.answer(
        "Проверьте источник и актуальность\n\n" + full(j),
        reply_markup=kb(
            ("Опубликовать", f"approve:{j['id']}"),
            ("Отклонить", f"reject:{j['id']}"),
            ("Управление", "admin"),
        ),
    )


async def listing(m, t, page):
    u = m.chat.id
    if t == 0:
        rows = db.q(
            "SELECT j.* FROM jobs j JOIN payments p ON j.id=p.job WHERE uid=? AND status='paid' ORDER BY p.id DESC",
            (u,),
        ).fetchall()
        title = "Мои заказы"
    elif t == 9 and u == ADMIN:
        rows = db.available(-1)
        title = "Управление публикациями"
    elif 1 <= t <= len(TOPICS):
        rows = db.available(u, t)
        title = TOPICS[t - 1]
    else:
        return
    page = min(page, max(0, (len(rows) - 1) // 5))
    actions = []
    for j in rows[page * 5 : page * 5 + 5]:
        actions.append(
            (
                f"№{j['id']} · {j['title'][:45]}",
                f"{'manage' if t==9 else 'view'}:{j['id']}",
            )
        )
    if page:
        actions.append(("↑ Назад", f"list:{t}:{page-1}"))
    if len(rows) > 5 * (page + 1):
        actions.append(("↓ Ещё", f"list:{t}:{page+1}"))
    await m.answer(
        title + ("  /  " + str(len(rows)) if rows else "\n\nЗдесь пока пусто."),
        reply_markup=kb(*actions, HOME),
    )


@router.callback_query()
async def clicked(c):
    await c.answer()
    m, u = c.message, c.from_user.id
    if m.chat.id != u:
        return
    op, *args = c.data.split(":")
    n = int(args[0]) if args and args[0].isdigit() else 0
    if op == "home":
        return await home(m)
    if op == "help":
        return await help_message(m)
    if op == "list" and len(args) == 2 and args[1].isdigit():
        return await listing(m, n, int(args[1]))
    if op in ("view", "buy"):
        p = db.bought(u, n)
        if p:
            return await card(c.bot, p)
        j = db.job(n)
        if not j or j["state"] != "live" or j["expires"] <= now():
            return await m.answer("Заказ уже недоступен.", reply_markup=kb(HOME))
        if not SALES:
            return await m.answer("Продажи приостановлены.", reply_markup=kb(HOME))
        if op == "view":
            return await m.answer(
                f"{TOPICS[j['topic']-1]}  /  №{n}\n\n{j['title']}\n{date(j)} Калининград\n\nЗа 10 ⭐ откроются описание, источник и контакт. Доступ неэксклюзивный. Ответ заказчика не гарантирован. Оплачивая, вы принимаете условия /terms.",
                reply_markup=kb(
                    ("Открыть за 10 ⭐", f"buy:{n}"),
                    ("‹ К списку", f"list:{j['topic']}:0"),
                    HOME,
                ),
            )
        ref = db.bill(u, n)
        if ref:
            await c.bot.send_invoice(
                chat_id=u,
                title=f"Otkli · Заказ №{n}",
                description=j["title"]
                + " — доступ к одной карточке с контактом. Счёт на 15 минут.",
                payload=ref,
                currency="XTR",
                prices=[LabeledPrice(label="Карточка заказа", amount=PRICE)],
                provider_token="",
                start_parameter="otkli",
            )
        return
    if u != ADMIN:
        return
    if op == "admin":
        await admin(m)
    elif op == "add":
        await m.answer(ADD)
    elif op == "review":
        await review(m)
    elif op in ("approve", "reject", "close"):
        with db.db:
            db.q(
                "UPDATE jobs SET state=? WHERE id=? AND state=?",
                (
                    "live" if op == "approve" else "closed",
                    n,
                    "live" if op == "close" else "review",
                ),
            )
        if op == "close":
            await admin(m)
        else:
            await review(m)
    elif op == "manage" and db.job(n):
        await m.answer(
            full(db.job(n)), reply_markup=kb(("Снять с продажи", f"close:{n}"), HOME)
        )
    elif op == "refund":
        await refund(c.bot, db.one("SELECT * FROM payments WHERE id=?", (n,)))
        await admin(m)


@router.message(Command("terms", "paysupport", "help", "support"))
async def help_message(m):
    await m.answer(
        TERMS + f"\n\nПоддержка @{SUPPORT}",
        reply_markup=kb(("Связаться", "https://t.me/" + SUPPORT), HOME),
    )


@router.message(Command("admin"), F.from_user.id == ADMIN)
async def panel(m):
    await admin(m)


@router.message(Command("refund"), F.from_user.id == ADMIN)
async def manual(m):
    arg = m.text.split()[-1]
    p = db.one("SELECT * FROM payments WHERE id=? AND status!='returned'", (arg,))
    if not p:
        return await m.answer("Нет такой покупки для возврата. Пример /refund 1")
    await m.answer(
        f"Вернуть платёж №{p['id']} пользователю {p['uid']} за заказ №{p['job']}?",
        reply_markup=kb(("Подтвердить возврат", f"refund:{p['id']}"), HOME),
    )


@router.message(F.document, F.from_user.id == ADMIN)
@router.message(Command("add"), F.from_user.id == ADMIN)
async def upload(m):
    try:
        if m.document:
            if (
                not (m.document.file_name or "").endswith(".json")
                or (m.document.file_size or 0) > 1500000
            ):
                return await m.answer("Нужен JSON до 1,5 МБ.")
            rows = json.loads((await m.bot.download(m.document)).read())
            if not isinstance(rows, list) or not 1 <= len(rows) <= 200:
                raise ValueError()
        else:
            command, title, url, contact, body = m.text.split("\n", 4)
            rows = [
                dict(
                    topic=command.split()[1],
                    title=title,
                    url=url,
                    contact=contact,
                    body=body,
                    date=datetime.now(ZONE).strftime("%Y-%m-%d %H:%M"),
                )
            ]
        a, e, d = db.add(rows)
    except (ValueError, TypeError, KeyError, IndexError, OverflowError):
        return await m.answer(
            "Не удалось добавить. Проверьте формат, дату и контакт.\n\n" + ADD
        )
    await m.answer(
        f"На проверку · {a}\nСтарше недели · {e}\nПовторы · {d}",
        reply_markup=kb(("К проверке", "review"), HOME),
    )


@router.message()
async def start(m):
    await home(m)


async def run():
    global db
    logging.basicConfig(level=logging.INFO)
    bot = Bot(
        os.environ["BOT_TOKEN"].strip(),
        default=DefaultBotProperties(link_preview=LinkPreviewOptions(is_disabled=True)),
    )
    db = Store(Path(os.getenv("DATA_DIR", "data")) / "otkli-stars.sqlite")
    dp = Dispatcher()
    dp.include_router(router)
    await bot.delete_webhook(drop_pending_updates=False)
    await dp.start_polling(bot, handle_as_tasks=False)


if __name__ == "__main__":
    asyncio.run(run())
