import os
import json
import logging
import io
import base64
from datetime import datetime, timedelta
from ydb import Driver, SessionPool, credentials
import requests
import matplotlib.pyplot as plt
import matplotlib
matplotlib.use('Agg')  # Для работы без GUI

logger = logging.getLogger()
logger.setLevel(logging.INFO)

# Конфигурация YDB
YDB_ENDPOINT = 'grpcs://ydb.serverless.yandexcloud.net:2135'
YDB_DATABASE = '/ru-central1/b1grm0ldsic1m9gmo025/etn9b8rieaoghjd2ls3e'

# Глобальные переменные
driver = None
bot_token = None

def get_iam_token():
    """Получение IAM-токена из метаданных"""
    try:
        url = "http://169.254.169.254/computeMetadata/v1/instance/service-accounts/default/token"
        headers = {"Metadata-Flavor": "Google"}
        response = requests.get(url, headers=headers, timeout=5)
        response.raise_for_status()
        return response.json()['access_token']
    except Exception as e:
        logger.error(f"Error getting IAM token: {e}")
        raise

class LockboxManager:
    @staticmethod
    def get_secret(secret_id, key):
        """Получение секрета из Lockbox"""
        try:
            iam_token = get_iam_token()
            headers = {
                'Authorization': f'Bearer {iam_token}',
                'Content-Type': 'application/json'
            }
            
            url = f'https://payload.lockbox.api.cloud.yandex.net/lockbox/v1/secrets/{secret_id}/payload'
            response = requests.get(url, headers=headers, timeout=10)
            response.raise_for_status()
            
            secret_data = response.json()
            for entry in secret_data['entries']:
                if entry['key'] == key:
                    return entry['textValue']
            
            raise ValueError(f"Key {key} not found in secret")
        except Exception as e:
            logger.error(f"Error getting secret from Lockbox: {e}")
            raise

def init_ydb():
    """Инициализация подключения к YDB"""
    global driver
    if driver is not None:
        return driver

    try:
        iam_token = get_iam_token()
        driver = Driver(
            endpoint=YDB_ENDPOINT,
            database=YDB_DATABASE,
            credentials=credentials.AccessTokenCredentials(iam_token)
        )
        driver.wait(timeout=5)
        logger.info("YDB connection initialized successfully")
        return driver
    except Exception as e:
        logger.error(f"Error initializing YDB: {e}")
        raise

def ensure_table_exists(session):
    """Создание таблиц если они не существуют"""
    try:
        # Таблица расходов
        session.execute_scheme('''
            CREATE TABLE IF NOT EXISTS expenses (
                id Utf8,
                user_id Utf8,
                amount Double,
                category Utf8,
                description Utf8,
                created_at Timestamp,
                PRIMARY KEY (id, user_id)
            )
        ''')
        
        # Таблица доходов
        session.execute_scheme('''
            CREATE TABLE IF NOT EXISTS incomes (
                id Utf8,
                user_id Utf8,
                amount Double,
                category Utf8,
                description Utf8,
                created_at Timestamp,
                PRIMARY KEY (id, user_id)
            )
        ''')
        logger.info("Tables created or already exist")
    except Exception as e:
        logger.error(f"Error creating tables: {e}")

def add_expense(user_id, amount, category, description=""):
    """Добавление нового расхода"""
    try:
        with SessionPool(init_ydb()) as pool:
            with pool.checkout() as session:
                ensure_table_exists(session)
                import uuid
                expense_id = str(uuid.uuid4())
                
                query = '''
                    INSERT INTO expenses (id, user_id, amount, category, description, created_at)
                    VALUES ("{id}", "{user_id}", {amount}, "{category}", "{description}", CurrentUtcTimestamp())
                '''.format(
                    id=expense_id,
                    user_id=str(user_id),
                    amount=float(amount),
                    category=category.replace('"', '""'),
                    description=description.replace('"', '""')
                )
                
                session.transaction().execute(query, commit_tx=True)
                logger.info(f"Expense added for user {user_id}: {amount} {category}")
                return True
    except Exception as e:
        logger.error(f"Error adding expense: {e}")
        return False

def add_income(user_id, amount, category, description=""):
    """Добавление нового дохода"""
    try:
        with SessionPool(init_ydb()) as pool:
            with pool.checkout() as session:
                ensure_table_exists(session)
                import uuid
                income_id = str(uuid.uuid4())
                
                query = '''
                    INSERT INTO incomes (id, user_id, amount, category, description, created_at)
                    VALUES ("{id}", "{user_id}", {amount}, "{category}", "{description}", CurrentUtcTimestamp())
                '''.format(
                    id=income_id,
                    user_id=str(user_id),
                    amount=float(amount),
                    category=category.replace('"', '""'),
                    description=description.replace('"', '""')
                )
                
                session.transaction().execute(query, commit_tx=True)
                logger.info(f"Income added for user {user_id}: {amount} {category}")
                return True
    except Exception as e:
        logger.error(f"Error adding income: {e}")
        return False

def delete_all_transactions(user_id):
    """Удаление всех транзакций пользователя"""
    try:
        with SessionPool(init_ydb()) as pool:
            with pool.checkout() as session:
                user_id_str = str(user_id)
                
                # Удаляем расходы
                delete_expenses_query = f'''
                    DELETE FROM expenses
                    WHERE user_id = "{user_id_str}"
                '''
                
                # Удаляем доходы
                delete_incomes_query = f'''
                    DELETE FROM incomes
                    WHERE user_id = "{user_id_str}"
                '''
                
                session.transaction().execute(delete_expenses_query, commit_tx=True)
                session.transaction().execute(delete_incomes_query, commit_tx=True)
                logger.info(f"All transactions deleted for user {user_id}")
                return True
    except Exception as e:
        logger.error(f"Error deleting transactions: {e}")
        return False

def get_financial_stats(user_id, period_days=30):
    """Получение финансовой статистики за период"""
    try:
        with SessionPool(init_ydb()) as pool:
            with pool.checkout() as session:
                user_id_str = str(user_id)
                
                # Расходы по категориям
                expenses_query = f'''
                    SELECT category, SUM(amount) as total
                    FROM expenses
                    WHERE user_id = "{user_id_str}"
                    AND created_at >= DateTime::MakeTimestamp(DateTime::IntervalFromDays({period_days}) * -1 + CurrentUtcTimestamp())
                    GROUP BY category
                '''
                
                expenses_result = session.transaction().execute(expenses_query, commit_tx=True)
                
                # Общие расходы
                total_expenses_query = f'''
                    SELECT SUM(amount) as total
                    FROM expenses
                    WHERE user_id = "{user_id_str}"
                    AND created_at >= DateTime::MakeTimestamp(DateTime::IntervalFromDays({period_days}) * -1 + CurrentUtcTimestamp())
                '''
                
                total_expenses_result = session.transaction().execute(total_expenses_query, commit_tx=True)
                
                # Общие доходы
                total_income_query = f'''
                    SELECT SUM(amount) as total
                    FROM incomes
                    WHERE user_id = "{user_id_str}"
                    AND created_at >= DateTime::MakeTimestamp(DateTime::IntervalFromDays({period_days}) * -1 + CurrentUtcTimestamp())
                '''
                
                total_income_result = session.transaction().execute(total_income_query, commit_tx=True)
                
                # Доходы по категориям
                income_by_category_query = f'''
                    SELECT category, SUM(amount) as total
                    FROM incomes
                    WHERE user_id = "{user_id_str}"
                    AND created_at >= DateTime::MakeTimestamp(DateTime::IntervalFromDays({period_days}) * -1 + CurrentUtcTimestamp())
                    GROUP BY category
                '''
                
                income_by_category_result = session.transaction().execute(income_by_category_query, commit_tx=True)
                
                expenses_by_category = [(row.category, row.total) for row in expenses_result[0].rows]
                income_by_category = [(row.category, row.total) for row in income_by_category_result[0].rows]
                total_expenses = total_expenses_result[0].rows[0].total if total_expenses_result[0].rows else 0
                total_income = total_income_result[0].rows[0].total if total_income_result[0].rows else 0
                balance = total_income - total_expenses
                
                # Расчет разницы по категориям
                category_difference = []
                expense_dict = dict(expenses_by_category)
                income_dict = dict(income_by_category)
                
                all_categories = set(list(expense_dict.keys()) + list(income_dict.keys()))
                for category in all_categories:
                    expense_amount = expense_dict.get(category, 0)
                    income_amount = income_dict.get(category, 0)
                    difference = income_amount - expense_amount
                    category_difference.append((category, difference))
                
                # Сортируем по абсолютной величине разницы
                category_difference.sort(key=lambda x: abs(x[1]), reverse=True)
                
                return {
                    'expenses_by_category': expenses_by_category,
                    'income_by_category': income_by_category,
                    'category_difference': category_difference,
                    'total_expenses': total_expenses,
                    'total_income': total_income,
                    'balance': balance
                }
    except Exception as e:
        logger.error(f"Error getting stats: {e}")
        return {
            'expenses_by_category': [],
            'income_by_category': [],
            'category_difference': [],
            'total_expenses': 0,
            'total_income': 0,
            'balance': 0
        }

def get_transaction_history(user_id, period_days=7, limit=20):
    """Получение истории операций"""
    try:
        with SessionPool(init_ydb()) as pool:
            with pool.checkout() as session:
                user_id_str = str(user_id)
                
                # Расходы
                expenses_query = f'''
                    SELECT 'expense' as type, amount, category, description, created_at
                    FROM expenses
                    WHERE user_id = "{user_id_str}"
                    AND created_at >= DateTime::MakeTimestamp(DateTime::IntervalFromDays({period_days}) * -1 + CurrentUtcTimestamp())
                    ORDER BY created_at DESC
                    LIMIT {limit}
                '''
                
                expenses_result = session.transaction().execute(expenses_query, commit_tx=True)
                
                # Доходы
                incomes_query = f'''
                    SELECT 'income' as type, amount, category, description, created_at
                    FROM incomes
                    WHERE user_id = "{user_id_str}"
                    AND created_at >= DateTime::MakeTimestamp(DateTime::IntervalFromDays({period_days}) * -1 + CurrentUtcTimestamp())
                    ORDER BY created_at DESC
                    LIMIT {limit}
                '''
                
                incomes_result = session.transaction().execute(incomes_query, commit_tx=True)
                
                # Объединяем
                all_transactions = []
                for row in expenses_result[0].rows:
                    all_transactions.append({
                        'type': 'expense',
                        'amount': row.amount,
                        'category': row.category,
                        'description': row.description,
                        'created_at': row.created_at
                    })
                
                for row in incomes_result[0].rows:
                    all_transactions.append({
                        'type': 'income',
                        'amount': row.amount,
                        'category': row.category,
                        'description': row.description,
                        'created_at': row.created_at
                    })
                
                # Сортируем по дате (новые сначала)
                all_transactions.sort(key=lambda x: x['created_at'], reverse=True)
                return all_transactions[:limit]
    except Exception as e:
        logger.error(f"Error getting history: {e}")
        return []

def get_balance_history(user_id, limit=10):
    """Получение истории баланса за последние транзакции"""
    try:
        transactions = get_transaction_history(user_id, period_days=30, limit=limit)
        if not transactions:
            return []
        
        # Сортируем по дате (от старых к новым)
        transactions_sorted = sorted(transactions, key=lambda x: x['created_at'])
        
        balance_history = []
        current_balance = 0
        
        for transaction in transactions_sorted:
            if transaction['type'] == 'income':
                current_balance += transaction['amount']
            else:
                current_balance -= transaction['amount']
            
            balance_history.append({
                'balance': current_balance,
                'date': timestamp_to_datetime(transaction['created_at']),
                'type': transaction['type'],
                'amount': transaction['amount']
            })
        
        return balance_history
    except Exception as e:
        logger.error(f"Error getting balance history: {e}")
        return []

def create_balance_chart(user_id):
    """Создание графика баланса"""
    try:
        balance_history = get_balance_history(user_id, limit=10)
        if not balance_history:
            return None
        
        # Подготавливаем данные для графика
        dates = [item['date'] for item in balance_history]
        balances = [item['balance'] for item in balance_history]
        types = [item['type'] for item in balance_history]
        amounts = [item['amount'] for item in balance_history]
        
        # Создаем график
        plt.figure(figsize=(10, 6))
        
        # Основная линия баланса
        plt.plot(dates, balances, marker='o', linewidth=2, markersize=6, color='#2E86AB', label='Баланс')
        
        # Добавляем точки для доходов и расходов разными цветами
        for i, (date, balance, trans_type, amount) in enumerate(zip(dates, balances, types, amounts)):
            if trans_type == 'income':
                color = '#4CAF50'  # Зеленый для доходов
                marker = '^'
                size = 80
            else:
                color = '#F44336'  # Красный для расходов
                marker = 'v'
                size = 80
            
            plt.scatter(date, balance, color=color, marker=marker, s=size, zorder=5)
            
            # Подписываем суммы
            plt.annotate(f'{amount:.0f}', 
                        (date, balance),
                        textcoords="offset points",
                        xytext=(0,10),
                        ha='center',
                        fontsize=8,
                        color=color)
        
        # Настройки графика
        plt.title('📈 Динамика баланса за последние 10 операций', fontsize=14, pad=20)
        plt.xlabel('Дата')
        plt.ylabel('Баланс (руб.)')
        plt.grid(True, alpha=0.3)
        plt.legend()
        
        # Форматируем ось Y для отображения рублей
        plt.gca().yaxis.set_major_formatter(plt.FuncFormatter(lambda x, p: f'{x:.0f} руб.'))
        
        # Форматируем даты
        plt.gcf().autofmt_xdate()
        
        # Сохраняем в буфер
        buffer = io.BytesIO()
        plt.savefig(buffer, format='png', dpi=100, bbox_inches='tight')
        buffer.seek(0)
        plt.close()
        
        return buffer
    except Exception as e:
        logger.error(f"Error creating balance chart: {e}")
        return None

def timestamp_to_datetime(timestamp_microseconds):
    """Преобразование временной метки YDB (микросекунды) в объект datetime"""
    try:
        # YDB возвращает временные метки в микросекундах
        timestamp_seconds = timestamp_microseconds / 1000000
        return datetime.fromtimestamp(timestamp_seconds)
    except Exception as e:
        logger.error(f"Error converting timestamp: {e}")
        return datetime.now()

def create_main_keyboard():
    """Основная клавиатура"""
    return {
        "inline_keyboard": [
            [
                {"text": "💸 Добавить расход", "callback_data": "add_expense"},
                {"text": "💰 Добавить доход", "callback_data": "add_income"}
            ],
            [
                {"text": "📊 Статистика", "callback_data": "show_stats"},
                {"text": "📋 История", "callback_data": "show_history"}
            ],
            [
                {"text": "📈 График баланса", "callback_data": "show_balance_chart"},
                {"text": "ℹ️ Помощь", "callback_data": "help"}
            ],
            [
                {"text": "🗑️ Удалить все", "callback_data": "delete_all"}
            ]
        ]
    }

def create_stats_keyboard():
    """Клавиатура для статистики"""
    return {
        "inline_keyboard": [
            [
                {"text": "📅 Сегодня", "callback_data": "stats_today"},
                {"text": "📅 Неделя", "callback_data": "stats_week"}
            ],
            [
                {"text": "📅 Месяц", "callback_data": "stats_month"},
                {"text": "📅 3 месяца", "callback_data": "stats_quarter"}
            ],
            [
                {"text": "🔙 Назад", "callback_data": "main_menu"}
            ]
        ]
    }

def create_history_keyboard():
    """Клавиатура для истории"""
    return {
        "inline_keyboard": [
            [
                {"text": "📅 Сегодня", "callback_data": "history_today"},
                {"text": "📅 Неделя", "callback_data": "history_week"}
            ],
            [
                {"text": "📅 Месяц", "callback_data": "history_month"},
                {"text": "📅 Все", "callback_data": "history_all"}
            ],
            [
                {"text": "🔙 Назад", "callback_data": "main_menu"}
            ]
        ]
    }

def create_confirm_delete_keyboard():
    """Клавиатура для подтверждения удаления"""
    return {
        "inline_keyboard": [
            [
                {"text": "✅ Да, удалить все", "callback_data": "confirm_delete"},
                {"text": "❌ Отмена", "callback_data": "main_menu"}
            ]
        ]
    }

def send_telegram_message(chat_id, text, reply_markup=None):
    """Отправка сообщения в Telegram"""
    try:
        url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        data = {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML"
        }
        if reply_markup:
            data["reply_markup"] = reply_markup
            
        response = requests.post(url, json=data, timeout=10)
        logger.info(f"Message sent to {chat_id}")
        return response.json()
    except Exception as e:
        logger.error(f"Error sending message: {e}")
        return None

def send_telegram_photo(chat_id, photo_buffer, caption=None):
    """Отправка фото в Telegram"""
    try:
        url = f"https://api.telegram.org/bot{bot_token}/sendPhoto"
        files = {'photo': ('chart.png', photo_buffer, 'image/png')}
        data = {'chat_id': chat_id}
        if caption:
            data['caption'] = caption
            data['parse_mode'] = 'HTML'
            
        response = requests.post(url, files=files, data=data, timeout=15)
        logger.info(f"Photo sent to {chat_id}")
        return response.json()
    except Exception as e:
        logger.error(f"Error sending photo: {e}")
        return None

def answer_callback_query(callback_query_id, text=None, show_alert=False):
    """Ответ на callback query"""
    try:
        url = f"https://api.telegram.org/bot{bot_token}/answerCallbackQuery"
        data = {"callback_query_id": callback_query_id}
        if text:
            data["text"] = text
        if show_alert:
            data["show_alert"] = show_alert
            
        response = requests.post(url, json=data, timeout=10)
        logger.info(f"Callback answered: {callback_query_id}")
        return response.json()
    except Exception as e:
        logger.error(f"Error answering callback: {e}")
        return None

def edit_telegram_message(chat_id, message_id, text, reply_markup=None):
    """Редактирование сообщения"""
    try:
        url = f"https://api.telegram.org/bot{bot_token}/editMessageText"
        data = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "parse_mode": "HTML"
        }
        if reply_markup:
            data["reply_markup"] = reply_markup
            
        response = requests.post(url, json=data, timeout=10)
        logger.info(f"Message edited for {chat_id}")
        return response.json()
    except Exception as e:
        logger.error(f"Error editing message: {e}")
        return None

def parse_message(text):
    """Парсинг сообщения с расходом/доходом"""
    try:
        parts = text.split(' ', 2)
        if len(parts) < 2:
            return None, None, None
        
        amount = float(parts[0])
        category = parts[1]
        description = parts[2] if len(parts) > 2 else ""
        return amount, category, description
    except ValueError:
        return None, None, None

def format_stats(stats, period_name):
    """Форматирование статистики"""
    text = f"<b>📊 Статистика за {period_name}</b>\n\n"
    
    text += f"<b>Доходы:</b> {stats['total_income']:.2f} руб.\n"
    text += f"<b>Расходы:</b> {stats['total_expenses']:.2f} руб.\n"
    
    # Разница доходов и расходов
    difference = stats['total_income'] - stats['total_expenses']
    if difference > 0:
        text += f"<b>💰 Разница (доходы - расходы):</b> +{difference:.2f} руб.\n"
    elif difference < 0:
        text += f"<b>💰 Разница (доходы - расходы):</b> {difference:.2f} руб.\n"
    else:
        text += f"<b>💰 Разница (доходы - расходы):</b> {difference:.2f} руб.\n"
    
    text += f"<b>Баланс:</b> {stats['balance']:.2f} руб.\n\n"
    
    if stats['expenses_by_category']:
        text += "<b>📉 Расходы по категориям:</b>\n"
        for category, amount in stats['expenses_by_category']:
            percentage = (amount / stats['total_expenses'] * 100) if stats['total_expenses'] > 0 else 0
            text += f"• {category}: {amount:.2f} руб. ({percentage:.1f}%)\n"
    else:
        text += "Расходов за этот период нет\n"
    
    if stats['income_by_category']:
        text += "\n<b>📈 Доходы по категориям:</b>\n"
        for category, amount in stats['income_by_category']:
            percentage = (amount / stats['total_income'] * 100) if stats['total_income'] > 0 else 0
            text += f"• {category}: {amount:.2f} руб. ({percentage:.1f}%)\n"
    else:
        text += "\nДоходов за этот период нет\n"
    
    # Разница по категориям (топ-5)
    if stats['category_difference']:
        text += "\n<b>⚖️ Разница по категориям (доходы - расходы):</b>\n"
        for i, (category, difference) in enumerate(stats['category_difference'][:5]):
            if difference > 0:
                text += f"• {category}: +{difference:.2f} руб.\n"
            else:
                text += f"• {category}: {difference:.2f} руб.\n"
    
    return text

def format_history(transactions):
    """Форматирование истории операций"""
    if not transactions:
        return "📝 Операций не найдено"
    
    text = "<b>📋 История операций</b>\n\n"
    
    for transaction in transactions:
        emoji = "🔴" if transaction['type'] == 'expense' else "🟢"
        sign = "-" if transaction['type'] == 'expense' else "+"
        
        # Преобразуем временную метку YDB в читаемый формат
        try:
            dt = timestamp_to_datetime(transaction['created_at'])
            date = dt.strftime("%d.%m %H:%M")
        except Exception as e:
            logger.error(f"Error formatting date: {e}")
            date = "??.?? ??:??"
        
        text += f"{emoji} <b>{date}</b>\n"
        text += f"{sign}{transaction['amount']:.2f} руб. - {transaction['category']}"
        if transaction['description']:
            text += f" ({transaction['description']})"
        text += "\n\n"
    
    return text

def handler(event, context):
    """Основной обработчик Cloud Function"""
    global bot_token
    
    logger.info("=== NEW REQUEST ===")
    
    # Инициализация бота
    if bot_token is None:
        secret_id = os.environ.get('SECRET_ID')
        if not secret_id:
            logger.error("SECRET_ID environment variable is not set")
            return {'statusCode': 500, 'body': 'Configuration error'}
        
        try:
            bot_token = LockboxManager.get_secret(secret_id, 'BOT_TOKEN')
            logger.info("Bot token retrieved successfully")
        except Exception as e:
            logger.error(f"Error getting bot token: {e}")
            return {'statusCode': 500, 'body': 'Error getting bot token'}
    
    # Парсинг входящего запроса
    try:
        body = json.loads(event['body'])
        logger.info(f"Update type: {list(body.keys())}")
    except Exception as e:
        logger.error(f"Error parsing request: {e}")
        return {'statusCode': 400, 'body': 'Invalid request'}
    
    # Обработка callback query (нажатия на кнопки)
    if 'callback_query' in body:
        callback = body['callback_query']
        chat_id = callback['from']['id']
        message_id = callback['message']['message_id']
        callback_data = callback['data']
        callback_id = callback['id']
        
        logger.info(f"📨 CALLBACK RECEIVED: {callback_data} from user {chat_id}")
        
        # Немедленно отвечаем на callback
        answer_callback_query(callback_id)
        
        if callback_data == 'main_menu':
            edit_telegram_message(
                chat_id,
                message_id,
                "🤖 <b>Бот учета личных финансов</b>\n\nВыберите действие:",
                create_main_keyboard()
            )
            
        elif callback_data == 'add_expense':
            edit_telegram_message(
                chat_id,
                message_id,
                "💸 <b>Добавление расхода</b>\n\n"
                "📝 <b>Просто отправьте сообщение в формате:</b>\n"
                "<code>СУММА КАТЕГОРИЯ [ОПИСАНИЕ]</code>\n\n"
                "📌 <b>Примеры:</b>\n"
                "• <code>1500 продукты</code>\n"
                "• <code>500 транспорт такси</code>\n"
                "• <code>3000 развлечения кино с друзьями</code>\n\n"
                "⏰ <i>После отправки сообщения операция будет автоматически добавлена</i>",
                create_main_keyboard()
            )
            
        elif callback_data == 'add_income':
            edit_telegram_message(
                chat_id,
                message_id,
                "💰 <b>Добавление дохода</b>\n\n"
                "📝 <b>Просто отправьте сообщение в формате:</b>\n"
                "<code>СУММА КАТЕГОРИЯ [ОПИСАНИЕ]</code>\n\n"
                "📌 <b>Примеры:</b>\n"
                "• <code>50000 зарплата</code>\n"
                "• <code>10000 подработка</code>\n"
                "• <code>5000 премия за проект</code>\n\n"
                "⏰ <i>После отправки сообщения операция будет автоматически добавлена</i>",
                create_main_keyboard()
            )
            
        elif callback_data == 'show_stats':
            edit_telegram_message(
                chat_id,
                message_id,
                "📊 <b>Выберите период для статистики:</b>",
                create_stats_keyboard()
            )
            
        elif callback_data == 'show_history':
            edit_telegram_message(
                chat_id,
                message_id,
                "📋 <b>Выберите период для истории операций:</b>",
                create_history_keyboard()
            )
            
        elif callback_data == 'show_balance_chart':
            # Создаем график баланса
            chart_buffer = create_balance_chart(chat_id)
            if chart_buffer:
                # Отправляем график
                send_telegram_photo(
                    chat_id,
                    chart_buffer,
                    "📈 <b>Динамика баланса за последние 10 операций</b>\n\n"
                    "🟢 Треугольники вверх - доходы\n"
                    "🔴 Треугольники вниз - расходы\n"
                    "📊 Цифры над точками - суммы операций"
                )
            else:
                edit_telegram_message(
                    chat_id,
                    message_id,
                    "❌ <b>Не удалось построить график</b>\n\n"
                    "Возможно, у вас недостаточно операций для анализа.",
                    create_main_keyboard()
                )
            
        elif callback_data.startswith('stats_'):
            period_map = {
                'stats_today': ('сегодня', 1),
                'stats_week': ('неделю', 7),
                'stats_month': ('месяц', 30),
                'stats_quarter': ('3 месяца', 90)
            }
            
            if callback_data in period_map:
                period_name, days = period_map[callback_data]
                stats = get_financial_stats(chat_id, days)
                stats_text = format_stats(stats, period_name)
                edit_telegram_message(chat_id, message_id, stats_text, create_stats_keyboard())
            else:
                answer_callback_query(callback_id, "Неизвестный период", show_alert=True)
                
        elif callback_data.startswith('history_'):
            period_map = {
                'history_today': ('сегодня', 1),
                'history_week': ('неделю', 7),
                'history_month': ('месяц', 30),
                'history_all': ('все время', 3650)
            }
            
            if callback_data in period_map:
                period_name, days = period_map[callback_data]
                transactions = get_transaction_history(chat_id, days, limit=15)
                history_text = format_history(transactions)
                edit_telegram_message(chat_id, message_id, history_text, create_history_keyboard())
            else:
                answer_callback_query(callback_id, "Неизвестный период", show_alert=True)
                
        elif callback_data == 'help':
            help_text = """
📋 <b>Помощь по использованию бота</b>

💡 <b>Как добавить операцию:</b>
1. Нажмите кнопку <b>"💸 Добавить расход"</b> или <b>"💰 Добавить доход"</b>
2. <b>Просто отправьте сообщение</b> в формате:
   <code>СУММА КАТЕГОРИЯ [ОПИСАНИЕ]</code>

📌 <b>Примеры:</b>
• <code>1500 продукты</code>
• <code>500 транспорт такси до работы</code>
• <code>50000 зарплата аванс</code>

📊 <b>Другие функции:</b>
• <b>Статистика</b> - просмотр доходов и расходов за период
• <b>История</b> - просмотр всех операций
• <b>График баланса</b> - визуализация изменения баланса
• <b>Удаление всех транзакций</b> - полная очистка вашей истории
• <b>Помощь</b> - эта инструкция

⏰ <i>После отправки сообщения в правильном формате операция автоматически добавляется</i>

⚠️ <b>Внимание:</b> Удаление всех транзакций невозможно отменить!
"""
            edit_telegram_message(chat_id, message_id, help_text, create_main_keyboard())
        
        elif callback_data == 'delete_all':
            edit_telegram_message(
                chat_id,
                message_id,
                "⚠️ <b>Удаление всех транзакций</b>\n\n"
                "Вы уверены, что хотите удалить ВСЕ ваши расходы и доходы?\n\n"
                "❌ <b>Это действие невозможно отменить!</b>\n"
                "Все ваши финансовые данные будут удалены безвозвратно.",
                create_confirm_delete_keyboard()
            )
            
        elif callback_data == 'confirm_delete':
            success = delete_all_transactions(chat_id)
            if success:
                edit_telegram_message(
                    chat_id,
                    message_id,
                    "✅ <b>Все транзакции успешно удалены!</b>\n\n"
                    "Ваша история расходов и доходов очищена.",
                    create_main_keyboard()
                )
            else:
                edit_telegram_message(
                    chat_id,
                    message_id,
                    "❌ <b>Ошибка при удалении транзакций</b>\n\n"
                    "Попробуйте еще раз или обратитесь к администратору.",
                    create_main_keyboard()
                )
        
        return {'statusCode': 200, 'body': 'OK'}
    
    # Обработка обычных сообщений
    elif 'message' in body:
        message = body['message']
        chat_id = message['chat']['id']
        text = message.get('text', '').strip()
        
        logger.info(f"📨 MESSAGE RECEIVED: '{text}' from user {chat_id}")
        
        if text.startswith('/start'):
            welcome_text = (
                "🤖 <b>Бот учета личных финансов</b>\n\n"
                "💡 <b>Просто отправьте сообщение в формате:</b>\n"
                "<code>СУММА КАТЕГОРИЯ [ОПИСАНИЕ]</code>\n\n"
                "📌 <b>Примеры:</b>\n"
                "• <code>1500 продукты</code>\n"
                "• <code>50000 зарплата</code>\n"
                "• <code>3000 развлечения кино с друзьями</code>\n\n"
                "⏰ <i>Или используйте кнопки ниже для навигации</i>"
            )
            send_telegram_message(chat_id, welcome_text, create_main_keyboard())
            
        elif text.startswith('/help'):
            help_text = """
📋 <b>Помощь по использованию бота</b>

💡 <b>Как добавить операцию:</b>
1. Нажмите кнопку <b>"💸 Добавить расход"</b> или <b>"💰 Добавить доход"</b>
2. <b>Просто отправьте сообщение</b> в формате:
   <code>СУММА КАТЕГОРИЯ [ОПИСАНИЕ]</code>

📌 <b>Примеры:</b>
• <code>1500 продукты</code>
• <code>500 транспорт такси до работы</code>
• <code>50000 зарплата аванс</code>

📊 <b>Другие функции:</b>
• <b>Статистика</b> - просмотр доходов и расходов за период
• <b>История</b> - просмотр всех операций
• <b>График баланса</b> - визуализация изменения баланса
• <b>Удаление всех транзакций</b> - полная очистка вашей истории
• <b>Помощь</b> - эта инструкция

⏰ <i>После отправки сообщения в правильном формате операция автоматически добавляется</i>

⚠️ <b>Внимание:</b> Удаление всех транзакций невозможно отменить!
"""
            send_telegram_message(chat_id, help_text, create_main_keyboard())
            
        else:
            # Пытаемся распарсить как финансовую операцию
            amount, category, description = parse_message(text)
            
            if amount is not None:
                # Определяем тип операции по контексту
                income_keywords = ['зарплата', 'доход', 'прибыль', 'пополнение', 'аванс', 'премия', 'дивиденды', 'подработка', 'долг', 'премия за проект']
                #if amount > 0:
                if any(keyword in text.lower() for keyword in income_keywords):
                    success = add_income(chat_id, amount, category, description)
                    if success:
                        response_text = (
                            f"✅ <b>Доход добавлен</b>\n\n"
                            f"💰 Сумма: <b>+{amount} руб.</b>\n"
                            f"🏷️ Категория: <b>{category}</b>"
                        )
                        if description:
                            response_text += f"\n📝 Описание: <b>{description}</b>"
                        logger.info(f"Income successfully added: {amount} {category}")
                    else:
                        response_text = "❌ <b>Ошибка при добавлении дохода</b>\n\nПопробуйте еще раз или обратитесь к администратору"
                        logger.error(f"Failed to add income: {amount} {category}")
                else:
                    success = add_expense(chat_id, amount, category, description)
                    if success:
                        response_text = (
                            f"✅ <b>Расход добавлен</b>\n\n"
                            f"💰 Сумма: <b>-{amount} руб.</b>\n"
                            f"🏷️ Категория: <b>{category}</b>"
                        )
                        if description:
                            response_text += f"\n📝 Описание: <b>{description}</b>"
                        logger.info(f"Expense successfully added: {amount} {category}")
                    else:
                        response_text = "❌ <b>Ошибка при добавлении расхода</b>\n\nПопробуйте еще раз или обратитесь к администратору"
                        logger.error(f"Failed to add expense: {amount} {category}")
                
                send_telegram_message(chat_id, response_text, create_main_keyboard())
            else:
                send_telegram_message(
                    chat_id,
                    "❌ <b>Неверный формат</b>\n\n"
                    "💡 <b>Используйте:</b> <code>СУММА КАТЕГОРИЯ [ОПИСАНИЕ]</code>\n\n"
                    "📌 <b>Примеры:</b>\n"
                    "• <code>1500 продукты</code>\n"
                    "• <code>50000 зарплата</code>\n"
                    "• <code>3000 развлечения кино с друзьями</code>\n\n"
                    "⏰ <i>Или используйте кнопки ниже для навигации</i>",
                    create_main_keyboard()
                )
        
        return {'statusCode': 200, 'body': 'OK'}
    
    logger.warning("Unknown request type")
    return {'statusCode': 400, 'body': 'Unknown request type'}