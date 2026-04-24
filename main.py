import telebot
from telebot import types
import sqlite3
import requests
from bs4 import BeautifulSoup
import re
import threading
import time
import schedule
from datetime import datetime
import logging
import dotenv
import os

dotenv.load_dotenv()

# --- НАСТРОЙКИ ---
# Сюда вставьте токен вашего бота, полученный от @BotFather
BOT_TOKEN = os.getenv("BOTTOKEN")

# Настройка логирования для отслеживания ошибок
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

bot = telebot.TeleBot(BOT_TOKEN)

# --- РАБОТА С БАЗОЙ ДАННЫХ SQLite ---
def init_db():
    """Создает таблицы для пользователей и их отслеживаемых товаров, если они еще не созданы."""
    conn = sqlite3.connect('price_monitor.db')
    cur = conn.cursor()
    # Таблица для хранения отслеживаемых товаров
    cur.execute('''
        CREATE TABLE IF NOT EXISTS tracked_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            url TEXT NOT NULL,
            desired_price REAL NOT NULL,
            last_price REAL,
            last_check TEXT,
            is_active INTEGER DEFAULT 1
        )
    ''')
    # Таблица для хранения состояния пользователя (например, ожидание ввода цены)
    cur.execute('''
        CREATE TABLE IF NOT EXISTS user_states (
            user_id INTEGER PRIMARY KEY,
            state TEXT,
            temp_url TEXT
        )
    ''')
    conn.commit()
    conn.close()
    logger.info("База данных инициализирована")

# --- ФУНКЦИЯ ПАРСИНГА ЦЕНЫ ---
def get_product_price(url):
    """
    Получает URL товара и возвращает его название и текущую цену.
    Поддерживает Ozon и Wildberries.
    """
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'
    }
    try:
        response = requests.get(url, headers=headers, timeout=15)
        response.raise_for_status() # Проверяем, успешен ли запрос
        soup = BeautifulSoup(response.text, 'html.parser')

        # --- Парсинг OZON ---
        if 'ozon.ru' in url:
            # Ищем мета-тег с ценой (более надежный способ)
            price_meta = soup.find('meta', {'itemprop': 'price'})
            if price_meta and price_meta.get('content'):
                price_str = price_meta['content']
            else:
                # Альтернативный поиск в JavaScript-данных
                price_match = re.search(r'"price":"([\d\s]+?)"', response.text)
                if not price_match:
                    price_match = re.search(r'"final_price":(\d+),', response.text)
                if price_match:
                    price_str = price_match.group(1)
                else:
                    # Резервный вариант: поиск по блоку с ценой (менее надежен)
                    price_block = soup.find('span', class_='tsHeadline600Large')
                    if price_block:
                        price_str = price_block.text.strip()
                    else:
                        logger.error(f"Не удалось найти цену на Ozon: {url}")
                        return None, None

            # Очищаем строку от лишних символов и пробелов
            price_str = re.sub(r'[^\d]', '', price_str)
            if not price_str:
                return None, None
            price = float(price_str)

            # Парсим название товара
            title_tag = soup.find('h1')
            if title_tag:
                title = title_tag.text.strip()
            else:
                title_match = re.search(r'"name":"([^"]+?)"', response.text)
                title = title_match.group(1) if title_match else "Неизвестный товар"

            return title, price

        # --- Парсинг WILDBERRIES ---
        elif 'wildberries.ru' in url:
            # Цена часто хранится в JSON-подобном блоке
            price_match = re.search(r'"price":(\d+),', response.text)
            if not price_match:
                price_match = re.search(r'"priceU":(\d+),', response.text)
            if price_match:
                # Цена может быть в копейках, делим на 100
                price = float(price_match.group(1)) / 100
            else:
                # Резервный вариант
                price_block = soup.find('ins', class_='price__lower-price')
                if price_block:
                    price_str = price_block.text.strip()
                    price_str = re.sub(r'[^\d]', '', price_str)
                    if price_str:
                        price = float(price_str)
                    else:
                        logger.error(f"Не удалось найти цену на WB: {url}")
                        return None, None
                else:
                    logger.error(f"Не удалось найти цену на WB: {url}")
                    return None, None

            # Парсим название товара
            title_tag = soup.find('h1')
            if title_tag:
                title = title_tag.text.strip()
            else:
                title_match = re.search(r'"goods_name":"([^"]+?)"', response.text)
                title = title_match.group(1) if title_match else "Неизвестный товар"

            return title, price

        else:
            logger.warning(f"Ссылка на неподдерживаемый сайт: {url}")
            return None, None

    except requests.exceptions.RequestException as e:
        logger.error(f"Ошибка сети при запросе {url}: {e}")
        return None, None
    except Exception as e:
        logger.error(f"Непредвиденная ошибка при парсинге {url}: {e}")
        return None, None

# --- ФУНКЦИИ БАЗЫ ДАННЫХ ДЛЯ ХРАНЕНИЯ ТОВАРОВ---
def add_tracked_item(user_id, url, desired_price, title=''):
    """Добавляет новый товар в список отслеживания."""
    conn = sqlite3.connect('price_monitor.db')
    cur = conn.cursor()
    cur.execute('''
        INSERT INTO tracked_items (user_id, url, desired_price, last_check)
        VALUES (?, ?, ?, ?)
    ''', (user_id, url, desired_price, datetime.now()))
    conn.commit()
    conn.close()
    logger.info(f"Пользователь {user_id} добавил товар {url} с целевой ценой {desired_price}")

def get_all_tracked_items():
    """Возвращает все активные товары из базы данных."""
    conn = sqlite3.connect('price_monitor.db')
    cur = conn.cursor()
    cur.execute('SELECT id, user_id, url, desired_price, last_price FROM tracked_items WHERE is_active = 1')
    items = cur.fetchall()
    conn.close()
    return items

def update_item_price(item_id, new_price):
    """Обновляет цену товара и время последней проверки."""
    conn = sqlite3.connect('price_monitor.db')
    cur = conn.cursor()
    cur.execute('''
        UPDATE tracked_items
        SET last_price = ?, last_check = ?
        WHERE id = ?
    ''', (new_price, datetime.now(), item_id))
    conn.commit()
    conn.close()

def deactivate_item(item_id):
    """Деактивирует товар (например, если пользователь удалил его)."""
    conn = sqlite3.connect('price_monitor.db')
    cur = conn.cursor()
    cur.execute('UPDATE tracked_items SET is_active = 0 WHERE id = ?', (item_id,))
    conn.commit()
    conn.close()

def get_user_items(user_id):
    """Возвращает список всех отслеживаемых товаров для конкретного пользователя."""
    conn = sqlite3.connect('price_monitor.db')
    cur = conn.cursor()
    cur.execute('SELECT id, url, desired_price, last_price FROM tracked_items WHERE user_id = ? AND is_active = 1', (user_id,))
    items = cur.fetchall()
    conn.close()
    return items

def delete_user_item(user_id, item_id):
    """Удаляет товар из списка отслеживания пользователя."""
    conn = sqlite3.connect('price_monitor.db')
    cur = conn.cursor()
    # Проверяем, принадлежит ли товар этому пользователю
    cur.execute('DELETE FROM tracked_items WHERE id = ? AND user_id = ?', (item_id, user_id))
    deleted = cur.rowcount > 0
    conn.commit()
    conn.close()
    return deleted

# --- ФУНКЦИИ ДЛЯ ХРАНЕНИЯ СОСТОЯНИЙ ПОЛЬЗОВАТЕЛЕЙ (FSA)---
def set_user_state(user_id, state, temp_url=None):
    """Устанавливает состояние пользователя (например, ожидание ввода цены)."""
    conn = sqlite3.connect('price_monitor.db')
    cur = conn.cursor()
    cur.execute('''
        INSERT OR REPLACE INTO user_states (user_id, state, temp_url)
        VALUES (?, ?, ?)
    ''', (user_id, state, temp_url))
    conn.commit()
    conn.close()

def get_user_state(user_id):
    """Получает состояние пользователя."""
    conn = sqlite3.connect('price_monitor.db')
    cur = conn.cursor()
    cur.execute('SELECT state, temp_url FROM user_states WHERE user_id = ?', (user_id,))
    result = cur.fetchone()
    conn.close()
    if result:
        return result[0], result[1]
    return None, None

def clear_user_state(user_id):
    """Очищает состояние пользователя."""
    conn = sqlite3.connect('price_monitor.db')
    cur = conn.cursor()
    cur.execute('DELETE FROM user_states WHERE user_id = ?', (user_id,))
    conn.commit()
    conn.close()

# --- ФУНКЦИЯ ФОНОВОЙ ПРОВЕРКИ ЦЕН ---
def check_prices_and_notify():
    """Фоновая задача: проверяет все товары и отправляет уведомления."""
    logger.info("Запуск плановой проверки цен...")
    items = get_all_tracked_items()
    for item_id, user_id, url, desired_price, last_price in items:
        title, current_price = get_product_price(url)
        if current_price is None:
            logger.warning(f"Не удалось получить цену для товара {item_id} (URL: {url})")
            continue

        update_item_price(item_id, current_price)
        message = f"*{title}*\nТекущая цена: {current_price:,.0f} ₽\nЖелаемая цена: {desired_price:,.0f} ₽"

        # Проверяем, упала ли цена ниже желаемой
        if current_price <= desired_price:
            if last_price is None or last_price > desired_price:
                # Цена упала! Отправляем восторженное уведомление
                bot.send_message(
                    user_id,
                    f"🎉 *ЦЕНА УПАЛА!* 🎉\n\n{message}\n\nСсылка: {url}",
                    parse_mode='Markdown'
                )
                logger.info(f"Уведомление отправлено пользователю {user_id} о падении цены на товар {item_id}")
            # В противном случае цена уже была ниже, повторно не уведомляем
        elif last_price and current_price < last_price:
            # Цена просто снизилась, но не достигла желаемой
            bot.send_message(
                user_id,
                f"📉 *Цена снизилась!*\n\n{message}\n\nДо желаемой цены осталось: {current_price - desired_price:,.0f} ₽\nСсылка: {url}",
                parse_mode='Markdown'
            )
            logger.info(f"Уведомление о снижении цены отправлено пользователю {user_id} для товара {item_id}")

    logger.info("Плановая проверка цен завершена.")

# --- ЗАПУСК ФОНОВОГО ПЛАНИРОВЩИКА В ОТДЕЛЬНОМ ПОТОКЕ ---
def run_scheduler():
    """Запускает планировщик в бесконечном цикле."""
    # Проверяем цены раз в 30 минут. Можно изменить интервал.
    schedule.every(30).minutes.do(check_prices_and_notify)
    # Также запускаем проверку при старте бота
    schedule.run_all()

    while True:
        schedule.run_pending()
        time.sleep(1)

# --- ОБРАБОТЧИКИ КОМАНД ТЕЛЕГРАМ ---
@bot.message_handler(commands=['start'])
def send_welcome(message):
    """Приветственное сообщение и описание команд."""
    welcome_text = """
🤖 *Привет! Я - Шторм-бот для мониторинга цен!*

Я помогу тебе отслеживать скидки на Ozon и Wildberries.

*Как это работает:*
1. Отправь мне ссылку на товар с Ozon или Wildberries.
2. Введи желаемую цену.
3. Я буду проверять цену каждые 30 минут.
4. Когда цена упадет до твоей или ниже, я сразу же пришлю уведомление!

*Доступные команды:*
/start - Показать это сообщение
/list - Показать все твои отслеживаемые товары
/help - Помощь

Просто отправь мне ссылку на товар, чтобы начать!
    """
    bot.reply_to(message, welcome_text, parse_mode='Markdown')

@bot.message_handler(commands=['help'])
def send_help(message):
    """Помощь пользователю."""
    help_text = """
*Как пользоваться ботом:*

1️⃣ *Добавить товар:*
   Просто отправь мне ссылку на товар с сайта Ozon (ozon.ru) или Wildberries (wildberries.ru).
   После этого, введи желаемую цену в рублях (только число).

2️⃣ *Посмотреть мои товары:*
   Используй команду /list

3️⃣ *Удалить товар:*
   В меню команды /list нажми на кнопку "Удалить" рядом с нужным товаром.

4️⃣ *Как часто проверяются цены?*
   Бот проверяет цены автоматически каждые 30 минут.
    """
    bot.reply_to(message, help_text, parse_mode='Markdown')

@bot.message_handler(commands=['list'])
def list_items(message):
    """Показывает все отслеживаемые товары пользователя с кнопками для удаления."""
    user_id = message.from_user.id
    items = get_user_items(user_id)

    if not items:
        bot.send_message(user_id, "📭 У вас пока нет отслеживаемых товаров. Отправьте ссылку, чтобы добавить!")
        return

    markup = types.InlineKeyboardMarkup(row_width=1)
    for item_id, url, desired_price, last_price in items:
        # Краткое название для кнопки
        title = url.split('/')[-2] if '/catalog/' in url else 'Товар'
        button_text = f"❌ {title[:30]} (цель: {desired_price:,.0f}₽)"
        callback_data = f"del_{item_id}"
        markup.add(types.InlineKeyboardButton(button_text, callback_data=callback_data))

    bot.send_message(user_id, "📋 *Ваши товары:*\nНажмите на кнопку, чтобы удалить товар из отслеживания.", reply_markup=markup, parse_mode='Markdown')

@bot.callback_query_handler(func=lambda call: call.data.startswith("del_"))
def handle_delete_callback(call):
    """Обрабатывает нажатие на кнопку удаления товара."""
    user_id = call.from_user.id
    item_id = int(call.data.split("_")[1])

    if delete_user_item(user_id, item_id):
        bot.answer_callback_query(call.id, "✅ Товар удален из отслеживания!")
        # Обновляем сообщение, чтобы убрать удаленный товар из списка
        list_items(call.message) # Вызываем команду /list заново для этого сообщения
    else:
        bot.answer_callback_query(call.id, "❌ Ошибка: товар не найден или не принадлежит вам.")

# Обработчик обычных текстовых сообщений (ссылок)
@bot.message_handler(func=lambda message: True)
def handle_text(message):
    """Обрабатывает ссылки и ожидание ввода цены."""
    user_id = message.from_user.id
    text = message.text.strip()
    state, temp_url = get_user_state(user_id)

    # --- Случай 1: Пользователь ожидает ввода цены ---
    if state == 'awaiting_price':
        try:
            # Пробуем преобразовать введенное число в float
            desired_price = float(text.replace(',', '.'))
            if desired_price <= 0:
                raise ValueError("Цена должна быть положительной")

            # Парсим название товара
            title, current_price = get_product_price(temp_url)
            if title is None:
                bot.send_message(user_id, "❌ Не удалось получить информацию о товаре. Попробуйте отправить ссылку еще раз.")
                clear_user_state(user_id)
                return

            # Добавляем товар в базу
            add_tracked_item(user_id, temp_url, desired_price, title)
            clear_user_state(user_id)

            # Отправляем подтверждение
            confirm_text = (
                f"✅ *Товар добавлен в отслеживание!*\n\n"
                f"📦 *Название:* {title}\n"
                f"💰 *Текущая цена:* {current_price:,.0f} ₽\n"
                f"🎯 *Желаемая цена:* {desired_price:,.0f} ₽\n\n"
                f"Я буду проверять цену каждые 30 минут и пришлю уведомление, когда она упадет до желаемой."
            )
            bot.send_message(user_id, confirm_text, parse_mode='Markdown')

            # Если цена уже ниже или равна целевой, уведомляем сразу
            if current_price <= desired_price:
                bot.send_message(
                    user_id,
                    f"🎉 *Отличные новости!* Цена уже ниже или равна вашей целевой!\n"
                    f"Можете покупать сейчас: {temp_url}",
                    parse_mode='Markdown'
                )
        except ValueError:
            bot.send_message(user_id, "❌ Пожалуйста, введите корректную цену (например, 5000 или 4999.99).")
        return

    # --- Случай 2: Обработка ссылки ---
    if 'ozon.ru' in text or 'wildberries.ru' in text:
        # Проверяем, что ссылка ведет на товар, а не на главную страницу
        if '/catalog/' not in text and '/product/' not in text and '/detail.aspx' not in text:
            bot.send_message(user_id, "❌ Пожалуйста, отправьте ссылку непосредственно на страницу *товара*, а не на главную страницу или каталог.", parse_mode='Markdown')
            return

        # Получаем информацию о товаре
        title, current_price = get_product_price(text)
        if title is None:
            bot.send_message(user_id, "❌ Не удалось получить информацию о товаре. Убедитесь, что ссылка верна, и попробуйте снова.")
            return

        # Сохраняем ссылку во временном состоянии и просим ввести цену
        set_user_state(user_id, 'awaiting_price', text)

        ask_price_msg = (
            f"🔍 *Товар найден:*\n\n"
            f"📦 *Название:* {title}\n"
            f"💰 *Текущая цена:* {current_price:,.0f} ₽\n\n"
            f"👇 *Введите желаемую цену* (только число, например, 5000):"
        )
        bot.send_message(user_id, ask_price_msg, parse_mode='Markdown')
    else:
        # Пользователь прислал что-то не то
        bot.send_message(user_id, "❌ Я понимаю только ссылки на товары с Ozon (ozon.ru) или Wildberries (wildberries.ru).\nОтправьте мне ссылку, чтобы начать отслеживание!")

# --- ЗАПУСК БОТА ---
if __name__ == '__main__':
    init_db()
    logger.info("Бот запущен...")

    # Запускаем планировщик в отдельном потоке, чтобы он не блокировал основную работу бота
    scheduler_thread = threading.Thread(target=run_scheduler, daemon=True)
    scheduler_thread.start()

    # Запускаем бота
    bot.infinity_polling()