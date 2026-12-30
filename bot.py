import os, re, asyncio, sqlite3, logging, html
from decimal import Decimal, InvalidOperation
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET
from bs4 import BeautifulSoup
from aiogram import Bot, Dispatcher, F
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, InputMediaPhoto
from aiogram.filters import CommandStart
from aiogram.utils.keyboard import InlineKeyboardBuilder

TOKEN = os.getenv("BOT_TOKEN", "")
FEED_URL = os.getenv("FEED_URL", "")
ORDER_USERNAME = os.getenv("ORDER_USERNAME", "").lstrip("@")
SYNC_MINUTES = int(os.getenv("SYNC_MINUTES", "30"))
DB = "shop.db"
PAGE_SIZE = 8

logging.basicConfig(level=logging.INFO)
bot = Bot(TOKEN)
dp = Dispatcher()

def db():
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    return con

def money(v):
    try:
        n = Decimal(str(v).replace(",", "."))
        price = n + 100 if n < 100 else n
        return int(price) if price == price.to_integral() else float(price)
    except (InvalidOperation, TypeError):
        return None

def clean_description(raw):
    if not raw:
        return ""
    soup = BeautifulSoup(raw, "html.parser")
    txt = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    return txt[:500]

def tag_text(node, tag):
    el = node.find(tag)
    return (el.text or "").strip() if el is not None else ""

def parse_xml(data):
    root = ET.fromstring(data)
    offers = root.findall(".//offer")
    products = []
    for o in offers:
        qty_raw = tag_text(o, "quantity_in_stock")
        try: qty = float(qty_raw or 0)
        except ValueError: qty = 0
        status = tag_text(o, "stock_status").lower()
        # Trust explicit stock quantity/status, not an empty available attribute.
        in_stock = qty > 0 and status not in ("outofstock", "out_of_stock", "немає")
        if not in_stock:
            continue
        raw_price = tag_text(o, "price")
        price = money(raw_price)
        if price is None:
            continue
        name = tag_text(o, "name_ua") or tag_text(o, "name")
        if not name:
            continue
        pics = [x.text.strip() for x in o.findall("picture") if x.text and x.text.strip()]
        category = tag_text(o, "category_ua") or tag_text(o, "category") or "Інші товари"
        desc = clean_description(tag_text(o, "description_ua") or tag_text(o, "description"))
        products.append((str(o.get("id","")), name, category, price, desc, pics[0] if pics else "", pics[1] if len(pics)>1 else "", int(qty)))
    return products

def save_products(products):
    con = db()
    con.execute("""CREATE TABLE IF NOT EXISTS products(
        id TEXT PRIMARY KEY, name TEXT, category TEXT, price REAL, description TEXT,
        photo1 TEXT, photo2 TEXT, quantity INTEGER)""")
    con.execute("DELETE FROM products")
    con.executemany("INSERT OR REPLACE INTO products VALUES(?,?,?,?,?,?,?,?)", products)
    con.commit()
    con.close()

async def sync():
    if not FEED_URL:
        return 0
    req = Request(FEED_URL, headers={"User-Agent":"Mozilla/5.0 TelegramShopBot/1.0"})
    with urlopen(req, timeout=90) as response:
        data = response.read()
    products = parse_xml(data)
    save_products(products)
    logging.info("Synced %s available products", len(products))
    return len(products)

def get_categories():
    con=db()
    rows=con.execute("SELECT category, COUNT(*) n FROM products GROUP BY category ORDER BY category").fetchall()
    con.close()
    return rows

def get_products(category=None, page=0):
    con=db()
    if category:
        rows=con.execute("SELECT * FROM products WHERE category=? ORDER BY name LIMIT ? OFFSET ?", (category,PAGE_SIZE,page*PAGE_SIZE)).fetchall()
        total=con.execute("SELECT COUNT(*) FROM products WHERE category=?",(category,)).fetchone()[0]
    else:
        rows=con.execute("SELECT * FROM products ORDER BY name LIMIT ? OFFSET ?",(PAGE_SIZE,page*PAGE_SIZE)).fetchall()
        total=con.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    con.close()
    return rows,total

def main_keyboard():
    b=InlineKeyboardBuilder()
    b.button(text="🛍 Каталог товарів", callback_data="cats")
    b.button(text="🔥 Усі товари", callback_data="list|*|0")
    b.adjust(1)
    return b.as_markup()

def category_keyboard():
    b=InlineKeyboardBuilder()
    for row in get_categories():
        b.button(text=f"📦 {row['category']} ({row['n']})", callback_data=f"list|{row['category']}|0")
    b.button(text="⬅️ Головне меню", callback_data="home")
    b.adjust(1)
    return b.as_markup()

def listing_keyboard(category, page, total):
    b=InlineKeyboardBuilder()
    rows,_=get_products(category if category!="*" else None,page)
    for p in rows:
        b.button(text=f"{p['name'][:42]} · {p['price']:g} грн", callback_data=f"item|{p['id']}|{category}|{page}")
    nav=[]
    if page>0: nav.append(InlineKeyboardButton(text="⬅️",callback_data=f"list|{category}|{page-1}"))
    if (page+1)*PAGE_SIZE<total: nav.append(InlineKeyboardButton(text="➡️",callback_data=f"list|{category}|{page+1}"))
    if nav: b.row(*nav)
    b.button(text="📂 Категорії",callback_data="cats")
    b.button(text="🏠 Меню",callback_data="home")
    b.adjust(1)
    return b.as_markup()

@dp.message(CommandStart())
async def start(m: Message):
    await m.answer("✨ Вітаємо у нашому магазині!\\n\\nОбирай категорію, переглядай фото та актуальні ціни. Для замовлення натискай кнопку під товаром.", reply_markup=main_keyboard())

@dp.callback_query(F.data=="home")
async def home(c: CallbackQuery):
    await c.message.edit_text("🛍 Головне меню\\nОбирай, що тебе цікавить:",reply_markup=main_keyboard())
    await c.answer()

@dp.callback_query(F.data=="cats")
async def cats(c: CallbackQuery):
    if not get_categories():
        await c.answer("Каталог ще не завантажено. Спробуйте пізніше.",show_alert=True); return
    await c.message.edit_text("📂 Категорії товарів:",reply_markup=category_keyboard())
    await c.answer()

@dp.callback_query(F.data.startswith("list|"))
async def listing(c: CallbackQuery):
    _,cat,page=c.data.split("|",2); page=int(page)
    rows,total=get_products(None if cat=="*" else cat,page)
    if not total:
        await c.answer("У цій категорії поки немає товарів.",show_alert=True); return
    await c.message.edit_text(f"🛍 Товари: {cat if cat!='*' else 'Усі категорії'}\\nСторінка {page+1}",reply_markup=listing_keyboard(cat,page,total))
    await c.answer()

@dp.callback_query(F.data.startswith("item|"))
async def item(c: CallbackQuery):
    _,pid,cat,page=c.data.split("|",3)
    con=db(); p=con.execute("SELECT * FROM products WHERE id=?",(pid,)).fetchone(); con.close()
    if not p:
        await c.answer("Товар більше недоступний.",show_alert=True); return
    desc=p["description"] or "Деталі уточнюйте у продавця."
    if len(desc)>650: desc=desc[:647]+"..."
    caption=f"✨ <b>{html.escape(p['name'])}</b>\\n\\n💰 <b>{p['price']:g} грн</b>\\n📦 В наявності: {p['quantity']} шт.\\n\\n{html.escape(desc)}"
    username=ORDER_USERNAME
    url=f"https://t.me/{username}?text="+__import__("urllib.parse").parse.quote(f"Вітаю! Хочу замовити: {p['name']} (код {p['id']}), ціна {p['price']:g} грн")
    kb=InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📩 Замовити",url=url)] if username else [InlineKeyboardButton(text="📩 Написати продавцю",url="https://t.me/")],
        [InlineKeyboardButton(text="⬅️ Назад до товарів",callback_data=f"list|{cat}|{page}")]
    ])
    if p["photo1"]:
        try: await c.message.answer_photo(p["photo1"],caption=caption,parse_mode="HTML",reply_markup=kb)
        except Exception: await c.message.answer(caption,parse_mode="HTML",reply_markup=kb)
    else:
        await c.message.answer(caption,parse_mode="HTML",reply_markup=kb)
    await c.answer()

async def periodic_sync():
    while True:
        try: await sync()
        except Exception: logging.exception("Feed sync failed")
        await asyncio.sleep(SYNC_MINUTES*60)

async def main():
    if not TOKEN:
        raise RuntimeError("Set BOT_TOKEN in .env")
    if FEED_URL:
        try: await sync()
        except Exception: logging.exception("Initial sync failed")
    asyncio.create_task(periodic_sync())
    await dp.start_polling(bot)

if __name__=="__main__":
    asyncio.run(main())
