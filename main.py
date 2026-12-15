import html
import json
import os
import re
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from mail_orders import mailbox_jobs, mailbox_diagnostics, confirm_forwarding

FL_URL = 'https://www.fl.ru/rss/all.xml'
KWORK_URL = 'https://kwork.ru/projects'
DEFAULT_TERMS = 'telegram;телеграм;чат-бот;чатбот;chatbot;бота;ботов;бот для;бот на;ии;искусственн;нейросет;gpt;llm;ai агент;автоматизац;n8n;python;парсинг;парсер'
DB = os.getenv('DB_PATH', 'vacancies.sqlite3')

# --- Профиль Владимира: что интересно и что отсекать ---
MIN_BUDGET_RUB = int(os.getenv('MIN_BUDGET_RUB', '5000'))
DIGEST_SIZE = max(1, min(5, int(os.getenv('DIGEST_SIZE', '5'))))
MIN_SCORE = int(os.getenv('MIN_SCORE', '3'))
# Примерные курсы для сравнения бюджетов; при необходимости поправить в настройках
RATES = {'RUB': 1.0, 'UAH': float(os.getenv('UAH_RUB', '2.0')), 'USD': float(os.getenv('USD_RUB', '80')), 'EUR': float(os.getenv('EUR_RUB', '90'))}
STRONG = {  # 3 балла: основное направление
    'telegram': 'Telegram', 'телеграм': 'Telegram', 'чат-бот': 'чат-бот', 'чатбот': 'чат-бот', 'chatbot': 'чат-бот',
    'бот': 'бот', 'бота': 'бот', 'боты': 'бот', 'ботов': 'бот', 'gpt': 'GPT', 'chatgpt': 'GPT', 'нейросет': 'нейросети',
    'ии': 'ИИ', 'ai': 'ИИ', 'llm': 'ИИ', 'openai': 'ИИ', 'claude': 'ИИ', 'автоматизац': 'автоматизация', 'n8n': 'n8n',
    'make.com': 'автоматизация', 'zapier': 'автоматизация', 'парсер': 'парсинг', 'парсинг': 'парсинг', 'интеграц': 'интеграция', 'api': 'API',
}
MEDIUM = {  # 2 балла: дополнительные направления
    'сайт': 'сайт', 'лендинг': 'сайт', 'landing': 'сайт', 'tilda': 'сайт', 'тильд': 'сайт', 'логотип': 'логотип', 'иллюстрац': 'иллюстрации',
    'презентац': 'презентация', 'перевод': 'перевод', 'французск': 'французский', 'субтитр': 'субтитры', 'транскриб': 'транскрибация',
    'midjourney': 'ИИ-изображения', 'генерац': 'генерация', 'инфографик': 'инфографика', 'аватар': 'аватар', 'обложк': 'обложка', 'python': 'Python',
}
STOP = ['курьер', 'промоутер', 'расклей', 'в офис', 'офлайн', 'на объект', 'dwg', 'гост', 'autocad', 'чертеж', 'чертёж', 'восстановлен доступ',
        'восстановление доступа', 'взлом', 'накрут', 'отзывы на', 'казино', 'ставки', 'холодн', 'call-центр', 'колл-центр', 'грузчик', 'водител', 'бухгалтер', 'фоп', 'арбитраж', 'гражданин', 'прогрев', 'написание отзыв']
BUDGET_RE = re.compile(r'(\d[\d\s\u00a0]{2,})\s*(₽|руб|р\.|uah|грн|₴|\$|usd|€|eur)', re.I)
CUR = {'₽': 'RUB', 'руб': 'RUB', 'р.': 'RUB', 'uah': 'UAH', 'грн': 'UAH', '₴': 'UAH', '$': 'USD', 'usd': 'USD', '€': 'EUR', 'eur': 'EUR'}


def budget(text):
    """Возвращает (сумма в рублях, исходная запись) или (None, '')."""
    m = BUDGET_RE.search(text)
    if not m:
        return None, ''
    amount = int(re.sub(r'\D', '', m.group(1)))
    cur = CUR[m.group(2).lower()]
    return round(amount * RATES[cur]), f"{amount:,} {m.group(2)}".replace(',', ' ')


def found(text, table):
    return {label for term, label in table.items() if matches(text, [term])}


def score(job):
    """Оценка заказа: (баллы, причины) или (None, причина отказа)."""
    text = ' '.join([job['title'], job['title'], job['description'], job.get('category', '')])
    low = text.casefold()
    title = job['title'].casefold()
    if re.search(r'\bgeo[\s-]*(продвиж|оптимизац)', title):
        return None, 'продвижение в поисковых системах, не разработка ИИ'
    if re.search(r'монтаж\s+рилс|рилс\s*\+|smm[\s-]*специалист', title):
        return None, 'задача не относится к основным услугам'
    if 'иллюстрации' in found(text, MEDIUM) and not found(job['title'], STRONG) and not found(job['title'], MEDIUM):
        return None, 'направление не подтверждено названием заказа'
    for word in STOP:
        if word in low:
            return None, 'стоп-слово: ' + word
    rub, raw = budget(job['title'] + ' ' + job['description'][:300])
    hourly = 'за час' in low
    if rub is not None and not hourly and rub < MIN_BUDGET_RUB:
        return None, f'бюджет {raw} < {MIN_BUDGET_RUB} ₽'
    strong, medium = found(text, STRONG), found(text, MEDIUM)
    title_skills = found(job['title'], STRONG) | found(job['title'], MEDIUM)
    if strong == {'ИИ'} and not medium and not title_skills:
        return None, 'ИИ упомянут лишь в описании продукта, задача не определена'
    points = 3 * len(strong) + 2 * len(medium)
    cat = job.get('category', '').casefold()
    if any(w in cat for w in ('программ', 'бот', 'ai', 'ии', 'автоматиз')):
        points += 2
    personal = job.get('origin') == 'mail' and job.get('source') == 'FL.ru' and points > 0
    if personal:  # письмо FL «Заказы для вас» уже отобрано под специализации пользователя
        points += 1
    if rub and rub >= 20000:
        points += 2
    elif rub and rub >= 10000:
        points += 1
    if points < MIN_SCORE:
        return None, 'мало совпадений с профилем'
    reasons = ', '.join(sorted(strong) + sorted(medium - strong))
    if personal:
        reasons += ' · FL: заказ для вас'
    money = (raw + (' в час' if hourly else '')) if raw else 'бюджет не указан'
    return points, f'{reasons} · {money}'


def fetch(url, data=None, headers=None, timeout=30):
    req = urllib.request.Request(url, data=data, headers=headers or {'User-Agent': 'VacancyFinder/1.0'})
    context = None
    with urllib.request.urlopen(req, timeout=timeout, context=context) as response:
        return response.read(2_000_000)


def clean(value):
    return html.unescape(re.sub(r'<[^>]+>', ' ', value or '')).strip()


def matches(text, terms):
    text = text.casefold()
    return any(re.search(r'(?<!\w)' + re.escape(term.casefold()) + (r'(?!\w)' if len(term) <= 3 else ''), text) for term in terms)


def fl_jobs(data, terms=None):
    root = ET.fromstring(data)
    for item in root.findall('./channel/item'):
        title = clean(item.findtext('title'))
        description = clean(item.findtext('description'))
        url = (item.findtext('link') or '').strip()
        if not url.startswith(('https://www.fl.ru/', 'https://fl.ru/')):
            continue
        cats = ' / '.join(c.text or '' for c in item.findall('category'))
        yield {'id': 'fl:' + (item.findtext('guid') or url), 'title': title, 'description': description, 'url': url, 'source': 'FL.ru', 'category': cats}


def kwork_jobs(data):
    text = data.decode('utf-8', 'replace')
    match = re.search(r'window\.stateData\s*=\s*', text)
    if not match:
        raise ValueError('Kwork project data unavailable')
    payload, _ = json.JSONDecoder().raw_decode(text[match.end():])
    wants = payload.get('wants')
    if not isinstance(wants, list):
        raise ValueError('Unexpected Kwork response')
    for item in wants:
        project_id = str(item.get('id', ''))
        if not project_id.isdigit() or not item.get('isWantActive') or item.get('isWantArchive'):
            continue
        amounts = []
        for field in ('priceLimit', 'possiblePriceLimit'):
            try:
                value = float(item.get(field) or 0)
            except (TypeError, ValueError):
                continue
            if 0 < value < 100_000_000:
                amounts.append(value)
        amount = max(amounts, default=0)
        price = f'Бюджет до {int(amount)} руб. ' if amount else ''
        yield {'id': 'kwork:' + project_id, 'title': clean(item.get('name', '')),
               'description': price + clean(item.get('description', '')),
               'url': f'https://kwork.ru/projects/{project_id}/view', 'source': 'Kwork', 'category': ''}



def hh_jobs():
    queries = os.getenv('SEARCH_QUERIES', 'разработчик telegram ботов;разработчик чат-ботов;автоматизация python;AI агент').split(';')
    for query in filter(None, (q.strip() for q in queries)):
        params = {'text': query, 'area': os.getenv('HH_AREA', '113'), 'per_page': 30, 'order_by': 'publication_time', 'period': 3, 'schedule': 'remote'}
        headers = {'User-Agent': os.environ['HH_USER_AGENT']}
        payload = json.loads(fetch('https://api.hh.ru/vacancies?' + urllib.parse.urlencode(params), headers=headers))
        for job in payload['items']:
            yield {'id': 'hh:' + str(job['id']), 'title': job['name'], 'description': (job.get('employer') or {}).get('name', ''), 'url': job.get('alternate_url', ''), 'source': 'hh.ru'}


def send_text(text):
    tg('sendMessage', chat_id=os.environ['TELEGRAM_CHAT_ID'], text=text, parse_mode='HTML', disable_web_page_preview='true')


def digest_text(rows, header='Новые заказы'):
    if not rows:
        return '<b>Новые заказы</b>\nПодходящих новых заказов пока нет.'
    parts = [f'<b>{header}: {len(rows)}</b>']
    for n, (job, points, why) in enumerate(rows, 1):
        parts.append(f"\n<b>{n}. {html.escape(job['title'][:150])}</b>\n{html.escape(job['source'])} · {points} баллов\n"
                     f"Почему: {html.escape(why)}\n{html.escape(job['description'][:220])}…\n{html.escape(job['url'])}")
    return '\n'.join(parts)[:4000]


def collect(db, sources):
    errors, stats = [], {'new': 0, 'kept': 0}
    for source, get_jobs in sources:
        source_new, source_kept = 0, 0
        try:
            for job in get_jobs():
                row = db.execute('SELECT data FROM seen WHERE id = ?', (job['id'],)).fetchone()
                if row:
                    old = json.loads(row[0])
                    if len(job.get('description') or '') > len(old.get('description') or ''):  # письмо дало описание — дополняем и переоцениваем
                        points, why = score(job)
                        db.execute('UPDATE seen SET data = ?, score = ?, why = ? WHERE id = ?', (json.dumps(job, ensure_ascii=False), points, why, job['id']))
                        stats['enriched'] = stats.get('enriched', 0) + 1
                    continue
                points, why = score(job)
                db.execute('INSERT INTO seen VALUES (?, ?, ?, ?, ?)', (job['id'], json.dumps(job, ensure_ascii=False), points, why, datetime.now(timezone.utc).isoformat()))
                stats['new'] += 1
                stats['kept'] += points is not None
                source_new += 1
                source_kept += points is not None
            db.commit()
            print(f'{source}: новых заказов: {source_new}, подходят профилю: {source_kept}')
        except Exception as exc:
            status = getattr(exc, 'code', None)
            errors.append(f'{source}: {type(exc).__name__}' + (f' HTTP {status}' if status else ''))
            print(f'{source}: ошибка источника ({type(exc).__name__}' + (f', HTTP {status}' if status else '') + ')')
    return errors, stats


def rescore_saved(db):
    for job_id, data in db.execute("SELECT id, data FROM seen WHERE id LIKE 'fl:%' OR id LIKE 'hh:%' OR id LIKE 'kwork:%' OR id LIKE 'mail-kwork:%'").fetchall():
        points, why = score(json.loads(data))
        db.execute('UPDATE seen SET score = ?, why = ? WHERE id = ?', (points, why, job_id))
    db.commit()


def pick(db):
    """Свежие подходящие заказы (найдены за последние сутки), ещё не отправленные; не больше DIGEST_SIZE за один запуск."""
    fresh_since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
    rows = db.execute("SELECT id, data, score, why FROM seen WHERE score IS NOT NULL AND (id LIKE 'fl:%' OR id LIKE 'hh:%' OR id LIKE 'mail-kwork:%') "
                      "AND id NOT IN (SELECT id FROM sent) AND found_at >= ? ORDER BY score DESC, found_at DESC LIMIT ?", (fresh_since, DIGEST_SIZE)).fetchall()
    return [(json.loads(d), sc, why, i) for i, d, sc, why in rows]


# ===================== ИИ-агент откликов =====================
AI_URL = 'https://openrouter.ai/api/v1/chat/completions'
AI_MODEL = os.getenv('AI_MODEL', 'nvidia/nemotron-3-ultra-550b-a55b:free')  # бесплатная модель OpenRouter, лучшая по сравнению 14.12
AI_DEADLINE = [None]  # общий бюджет времени ИИ на запуск (time.monotonic), задаётся в main
AI_BUDGET_SEC = int(os.getenv('AI_BUDGET_SEC', '480'))
AI_FALLBACK = os.getenv('AI_FALLBACK', 'nvidia/nemotron-3.5-lightning:free;google/gemma-4-31b-it:free')  # запасные по очереди, через ;
AI_MAX_TRIES = 3  # запусков подряд, в которых ИИ был недоступен, прежде чем прислать карточку без разбора
PROFILE_FILE = Path(__file__).with_name('profile.md')
PORTFOLIO_URL = 'https://disk.yandex.ru/d/lIRDHX13EpFSbg'
AI_INSTRUCTIONS = """Ты помощник фрилансера Владимира. Тебе дан его профиль и заказ с фриланс-биржи. Владимир — исполнитель, а не заказчик: не обращайся к заказчику по этому имени. Название Claude не переводи и не заменяй.

ГЛАВНОЕ ПРАВИЛО — НИЧЕГО НЕ ВЫДУМЫВАТЬ.
- Сначала выпиши в "facts" только то, что ПРЯМО написано в заказе (короткими пересказами). Если чего-то нет в тексте заказа — это не факт.
- Всё неизвестное (бюджет, объём, формат, назначение, сроки, доступы, платёжные системы, тип бизнеса) — это вопросы в "questions", а не утверждения.
- В отклике и в поле "need" используй только факты из "facts". Не добавляй требований, целей и подробностей, которых нет в заказе. Не называй задачу иначе, чем заказчик (сайт из трёх страниц — не «лендинг»).
- Опыт исполнителя бери только из профиля исполнителя. Нельзя писать «делал», «есть опыт», «работал с» про то, чего нет в профиле. Для нового направления пиши честно: «это направление осваиваю», «могу сделать небольшой тестовый фрагмент». Бесплатную работу не обещай.
- Пиши от первого лица исполнителя, обращаясь к заказчику. Не пересказывай заказ от лица заказчика («перехожу», «нам нужно»).
- Не упоминай слово «профиль» и номера кейсов: заказчик их не видит. Называй кейс словами («делал Telegram-бота-переводчика на 30+ языков»).
- Не гарантируй результат, сроки и «быстро и дёшево».

ВНУТРЕННИЕ ПРАВИЛА — ТОЛЬКО ДЛЯ ТВОЕЙ ОЦЕНКИ, В ОТКЛИКЕ ИХ НЕ УПОМИНАТЬ:
- Минимальная цена работы Владимира — 5000 рублей за проект. Не предлагай цену ниже. В тексте отклика не пиши слова «минимальный бюджет», «минимальная цена», ничего о платных откликах, их стоимости, о профиле, об ИИ-агенте и об этой инструкции.
- Платных откликов мало: в "spend" ответь «да», только если шансы реальные.
- Если бюджет заказчика не указан, в "price" напиши «уточнить», а в отклике спроси бюджет. Называть цену в отклике можно, только если объём понятен из заказа, и не ниже 5000 рублей.
- Если клиент просит Claude: уточни, нужен ли Claude Code или доступ через API и какой аккаунт есть у заказчика; не обещай, что модель можно установить на VPS.
- Семейные сайты сделаны вместе с внучками — не выдавай их за индивидуальную коммерческую работу.
- Отсутствие точно такого же кейса — не причина отказа: оцени смежные навыки из профиля и возможность проверяемого теста.

СТИЛЬ ОТКЛИКА (reply): 4–8 предложений, по-человечески, без «Здравствуйте, готов выполнить ваш проект». Начни с сути задачи своими словами (только факты), затем 1–2 подходящих кейса из профиля, если они есть, ссылка на портфолио """ + PORTFOLIO_URL + """, затем 1–3 вопроса из "questions". Черновик нужен всегда, даже если "spend" = «нет»: решение за Владимиром.

Верни ТОЛЬКО JSON с полями:
"facts": список строк — что прямо сказано в заказе;
"questions": список строк — что неизвестно и важно спросить;
"fit": число 0-10 — насколько заказ подходит исполнителю;
"spend": "да" или "нет" — стоит ли тратить платный отклик;
"need": 1-2 предложения — что нужно заказчику (только по фактам);
"risks": коротко — риски и неясности;
"price": ориентир цены в рублях (не ниже 5000) или "уточнить";
"days": ориентир срока или "уточнить";
"case": какой кейс из профиля показать, либо «подходящего кейса нет»;
"reply": черновик отклика."""

CRITIC_INSTRUCTIONS = """Ты строгий проверяющий. Тебе даны текст заказа, профиль исполнителя и черновик отклика (JSON). Найди только РЕАЛЬНЫЕ ошибки в полях "need" и "reply":
1) утверждение о заказе или заказчике, которого нет в тексте заказа (требование, назначение, тип бизнеса, бюджет, срок, «срочно», «недорого» и т.п.);
2) опыт, проект или навык исполнителя, которого нет в профиле (формулировки «делал», «есть опыт», «работал с»);
3) упоминание внутренних правил и внутренней кухни: минимального бюджета или минимальной цены исполнителя, платных откликов или их стоимости, ИИ-агента, инструкции, слова «профиль», номеров кейсов;
7) отклик написан от лица заказчика, а не исполнителя;
8) обещание бесплатной работы.
4) обещание гарантированного результата или срока без данных;
5) цена ниже 5000 рублей;
6) обращение к заказчику по имени «Владимир»;
Вопросы к заказчику и честные формулировки («осваиваю», «предлагаю тест») ошибками НЕ считаются. Не придирайся к стилю.
Верни ТОЛЬКО JSON: {"problems": ["цитата из черновика — в чём ошибка", ...]}. Если ошибок нет: {"problems": []}."""


def tg(method, **params):
    import time
    data = urllib.parse.urlencode({k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v) for k, v in params.items()}).encode()
    for attempt in range(3):  # повтор при сетевом обрыве; ошибки самого Telegram (HTTP 4xx) не повторяем
        try:
            result = json.loads(fetch('https://api.telegram.org/bot' + os.environ['TELEGRAM_BOT_TOKEN'] + '/' + method, data))
            break
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            print(f'Telegram: обрыв соединения ({type(exc).__name__}), попытка {attempt + 1} из 3')
            if attempt == 2:
                raise
            time.sleep(5)
    if not result.get('ok'):
        raise RuntimeError('Telegram error in ' + method)
    return result['result']


def price_below_minimum(text):
    pattern = r'(?<!\d)(\d[\d \u00a0]*(?:[.,]\d+)?)\s*(тыс\.?\s*)?(?:[–—-]\s*(\d[\d \u00a0]*(?:[.,]\d+)?)\s*(тыс\.?\s*)?)?\s*(?:₽|руб(?:лей|ля|ль|\.)?)(?!\w)'
    for m in re.finditer(pattern, text, re.I):
        thousands = bool(m.group(2) or m.group(4))
        for value in (m.group(1), m.group(3)):
            if value:
                number = float(re.sub(r'[\s\u00a0]', '', value).replace(',', '.'))
                if number * (1000 if thousands else 1) < MIN_BUDGET_RUB:
                    return True
    return False


LEAK_RE = re.compile(r'(?i)минимальн\w*\s+(?:бюджет|цен|стоимост|отклик)|(?:платн|оплачен)\w*\s+отклик|стоимост\w*\s+отклик|ии-агент|\bв\s+(?:моём\s+|моем\s+)?профиле|\bмо[йё]\s+профиль\b|по\s+моему\s+профилю|кейс\w*\s*(?:№\s*)?\d')


def job_text(job):
    return f"{job['title']}\nКатегория: {job.get('category', '')}\n{job['description'][:3000]}\nСсылка: {job['url']}"


def ai_call(system, user, model=None, temperature=0.4):
    models = [model] if model else [AI_MODEL] + [m.strip() for m in AI_FALLBACK.split(';') if m.strip() and m.strip() != AI_MODEL]
    headers = {'Authorization': 'Bearer ' + os.environ['OPENROUTER_API_KEY'].strip(), 'Content-Type': 'application/json', 'Accept': 'application/json'}
    import time
    for i, name in enumerate(models):
        left = AI_DEADLINE[0] - time.monotonic() if AI_DEADLINE[0] else 120
        if left < 15:
            raise TimeoutError('AI time budget exhausted')
        body = json.dumps({'model': name, 'temperature': temperature, 'max_tokens': 2200, 'reasoning': {'enabled': False},
                           'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}]}).encode()
        try:
            raw = fetch(AI_URL, data=body, headers=headers, timeout=min(90, left)).decode('utf-8', 'replace')
            content = json.loads(raw)['choices'][0]['message']['content']
            break
        except urllib.error.HTTPError as exc:
            detail = exc.read(300).decode('utf-8', 'replace') if exc.fp else ''
            print(f'AI HTTP {exc.code} ({name}): {detail}')
            if i == len(models) - 1:
                raise
        except (urllib.error.URLError, TimeoutError, KeyError, IndexError) as exc:
            print(f'AI failure ({name}): {type(exc).__name__}')
            if i == len(models) - 1:
                raise
    if not isinstance(content, str):
        raise ValueError('empty AI response')
    content = re.sub(r'^```(?:json)?\s*|\s*```$', '', content.strip())
    return json.loads(content[content.find('{'):content.rfind('}') + 1])


def draft_ai(job, comment=None, model=None):
    user = f"ПРОФИЛЬ:\n{PROFILE_FILE.read_text(encoding='utf-8')}\n\nЗАКАЗ:\n{job_text(job)}"
    if comment:
        user += f"\n\nПРЕДЫДУЩИЙ ЧЕРНОВИК ОТКЛОНЁН. Замечания: {comment}\nПерепиши с учётом замечаний."
    try:
        result = ai_call(AI_INSTRUCTIONS, user, model)
        if not isinstance(result, dict) or not all(k in result for k in ('fit', 'spend', 'need', 'risks', 'price', 'days', 'case', 'reply')):
            raise ValueError('incomplete AI response')
        for k in ('facts', 'questions'):
            value = result.get(k) or []
            result[k] = [str(v) for v in value] if isinstance(value, list) else [str(value)]
        if isinstance(result['fit'], str) and result['fit'].strip().isdigit():
            result['fit'] = int(result['fit'].strip())
        if not isinstance(result['fit'], (int, float)) or isinstance(result['fit'], bool) or not 0 <= result['fit'] <= 10:
            raise ValueError('invalid fit score')
        if str(result['spend']).strip().casefold() not in ('да', 'нет'):
            raise ValueError('invalid recommendation')
        if not all(isinstance(result[k], str) and result[k].strip() for k in ('need', 'risks', 'price', 'days', 'case', 'reply')):
            raise ValueError('empty field')
        if re.search(r'отклик\s+не\s+рекомендуется', result['reply'], re.I):
            raise ValueError('contradictory recommendation')
        price_text = result['price'].strip()
        if re.fullmatch(r'\d[\d\s ]*(?:[–—-]\s*\d[\d\s ]*)?', price_text):
            price_text += ' ₽'
        if price_below_minimum(price_text) or price_below_minimum(result['reply']):
            raise ValueError('price below minimum')
        if LEAK_RE.search(result['reply']):
            raise ValueError('internal rule leak')
        if PORTFOLIO_URL not in result['reply']:
            result['reply'] += '\nПортфолио: ' + PORTFOLIO_URL
        if re.search(r'(?i)\bвладимир\s*[,!]', result['reply']) and 'владимир' not in job['description'].casefold():
            raise ValueError('reply addresses freelancer as client')
        if re.search(r'(?i)бот-клок|модель\s+claude\s+запущена\s+на\s+vps', ' '.join(result[k] for k in ('need', 'risks', 'case', 'reply'))):
            raise ValueError('invalid description of Claude')
        if re.search(r'(?i)(?:claude|клод).{0,70}локальн(?:ая|ой|ую|о)|локальн(?:ая|ой|ую|о).{0,70}(?:claude|клод)', ' '.join(result[k] for k in ('need', 'risks', 'case', 'reply'))):
            raise ValueError('invalid description of Claude')
        return result
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise ValueError('Invalid AI response') from exc


def critic_ai(job, result, model=None):
    """Вторая модель-проверяющий: ищет выдуманные факты, чужой опыт и утечку внутренних правил."""
    draft = {k: result.get(k) for k in ('need', 'price', 'days', 'reply')}
    user = (f"ЗАКАЗ:\n{job_text(job)}\n\nПРОФИЛЬ ИСПОЛНИТЕЛЯ:\n{PROFILE_FILE.read_text(encoding='utf-8')}\n\n"
            f"ЧЕРНОВИК:\n{json.dumps(draft, ensure_ascii=False)}")
    try:
        problems = ai_call(CRITIC_INSTRUCTIONS, user, model, temperature=0)['problems']  # нет поля = проверка не выполнена
    except Exception as exc:
        print('AI critic error:', type(exc).__name__)
        return None
    return [str(p) for p in problems if str(p).strip()] if isinstance(problems, list) else None


def ask_ai(job, comment=None, model=None):
    result = draft_ai(job, comment, model)
    problems = critic_ai(job, result, model)
    if problems:
        print(f'AI critic: замечаний {len(problems)}, переписываю')
        fix = 'Проверка нашла ошибки, исправь их и больше ничего не выдумывай:\n- ' + '\n- '.join(problems)
        result = draft_ai(job, '\n'.join(filter(None, (comment, fix))), model)
        problems = critic_ai(job, result, model)
    result['check'] = problems if problems is not None else ['автоматическая проверка не выполнена — прочитайте внимательно']
    return result


def card_text(key, job, ai):
    e = html.escape
    if not ai:
        return f"<b>#{key} {e(job['title'][:150])}</b>\nАнализ не удался — посмотрите заказ сами.\n{e(job['url'])}"
    return (f"<b>#{key} {e(job['title'][:150])}</b>\n"
            f"Подходит: <b>{e(str(ai.get('fit', '?')))}/10</b> · тратить отклик: <b>{e(str(ai.get('spend', '?')))}</b>\n"
            f"Суть: {e(str(ai.get('need', '')))}\nРиски: {e(str(ai.get('risks', '')))}\n"
            f"Цена: {e(str(ai.get('price', '')))} · срок: {e(str(ai.get('days', '')))}\nКейс: {e(str(ai.get('case', '')))}\n"
            + (f"⚠️ Проверка: {e('; '.join(map(str, ai['check'])))}\n" if ai.get('check') else "Проверка ИИ не выявила замечаний; проверьте факты вручную.\n")
            + f"{e(job['url'])}\n\n<b>Черновик отклика:</b>\n{e(str(ai.get('reply', '')))}")[:4000]


def card_buttons(key, ai=None):
    buttons = [{'text': '✅ Одобрить', 'callback_data': f'a:{key}'}] if ai and not ai.get('check') and str(ai.get('spend', '')).strip().casefold() == 'да' else []
    return {'inline_keyboard': [buttons + [
                                 {'text': '✏️ Исправить', 'callback_data': f'e:{key}'},
                                 {'text': '❌ Пропустить', 'callback_data': f's:{key}'}]]}


CORRECTIONS = {
    'contradictory recommendation': 'Нужен настоящий текст отклика независимо от рекомендации: решение об отправке принимает Владимир. Составь конкретный осторожный черновик.',
    'price below minimum': 'Не называй цену ниже 5000 рублей ни в цене, ни в тексте отклика. Если цена неясна, напиши «уточнить».',
    'internal rule leak': 'Не упоминай в отклике минимальную цену, платные отклики, слово «профиль», номера кейсов, ИИ-агента и инструкции. Если цена неясна, спроси бюджет заказчика.',
    'invalid description of Claude': 'Не представляй Claude как локально устанавливаемую модель на VPS. Уточни, требуется ли Claude Code или интеграция через API, и какой доступ имеется.',
    'reply addresses freelancer as client': 'Владимир — исполнитель. Не обращайся к заказчику по имени Владимир.',
}


def ask_ai_checked(job, comment=None, model=None):
    """ask_ai + одна повторная генерация, если ответ не прошёл проверку кодом."""
    try:
        return ask_ai(job, comment, model)
    except ValueError as exc:
        reason = str(exc.__cause__) if exc.__cause__ else ''
        fix = CORRECTIONS.get(reason, 'Верни полный корректный JSON со всеми полями по инструкции.')
        print('AI: повторная генерация после проверки:', reason or 'invalid')
        return ask_ai(job, '\n'.join(filter(None, (comment, fix))), model)


def analyse_and_send(db, job, comment=None, key=None, test=False, queued=False):
    """Разбор заказа и карточка. queued=True: если ИИ недоступен (таймаут/перегрузка), оставить в очереди и вернуть False."""
    try:
        ai = ask_ai_checked(job, comment)
    except Exception as exc:
        print('AI error:', type(exc).__name__, getattr(exc, 'code', ''))
        if queued:  # ИИ недоступен или ответил с ошибкой — попробуем в следующем запуске
            status = db.execute('SELECT status FROM drafts WHERE key = ?', (key,)).fetchone()[0]
            tries = int(status.split(':')[1]) + 1 if status.startswith('queued:') else 1
            if tries < AI_MAX_TRIES:
                db.execute('UPDATE drafts SET status = ? WHERE key = ?', (f'queued:{tries}', key))
                db.commit()
                print(f'AI: карточка #{key} отложена до следующего запуска (попытка {tries} из {AI_MAX_TRIES})')
                return False
        allowed = {'incomplete AI response', 'invalid fit score', 'invalid recommendation', 'empty field', 'reply addresses freelancer as client', 'invalid description of Claude', 'empty AI response', 'contradictory recommendation', 'price below minimum', 'internal rule leak'}
        if exc.__cause__ and str(exc.__cause__) in allowed:
            print('AI validation:', str(exc.__cause__))
        if getattr(exc, 'reason', None) is not None:
            print('Connection failure type:', type(exc.reason).__name__)
        if test:
            raise SystemExit('Тест не выполнен: ИИ не ответил; сообщение не отправлено.') from None
        ai = None
    now = datetime.now(timezone.utc).isoformat()
    if key is None:
        key = db.execute('INSERT INTO drafts (job_id, job, ai, status, updated) VALUES (?, ?, ?, ?, ?)',
                         (job['id'], json.dumps(job, ensure_ascii=False), json.dumps(ai, ensure_ascii=False), 'sending', now)).lastrowid
        db.commit()
    if test:
        tg('sendMessage', chat_id=os.environ['TELEGRAM_CHAT_ID'], text=card_text(key, job, ai) + '\n\nТест: кнопки пока отключены.', parse_mode='HTML', disable_web_page_preview='true')
    else:
        tg('sendMessage', chat_id=os.environ['TELEGRAM_CHAT_ID'], text=card_text(key, job, ai), parse_mode='HTML',
           disable_web_page_preview='true', reply_markup=card_buttons(key, ai))
    db.execute('UPDATE drafts SET ai = ?, status = ?, updated = ? WHERE key = ?', (json.dumps(ai, ensure_ascii=False), 'new', now, key))
    db.commit()
    return True


def enqueue_cards(db, jobs):
    now = datetime.now(timezone.utc).isoformat()
    for job in jobs:
        db.execute('INSERT INTO drafts (job_id, job, ai, status, updated) VALUES (?, ?, ?, ?, ?)',
                   (job['id'], json.dumps(job, ensure_ascii=False), 'null', 'queued:0', now))
    db.commit()


def process_queue(db):
    """Готовит отложенные ИИ-карточки в пределах бюджета времени запуска; недоступность ИИ не теряет карточки."""
    import time
    stale = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
    db.execute("UPDATE drafts SET status = 'expired' WHERE status LIKE 'queued:%' AND updated < ?", (stale,))
    db.commit()
    queue = db.execute("SELECT key, job FROM drafts WHERE status LIKE 'queued:%' ORDER BY key").fetchall()
    if not queue:
        return
    AI_DEADLINE[0] = time.monotonic() + AI_BUDGET_SEC
    try:
        for key, job in queue:
            if AI_DEADLINE[0] - time.monotonic() < 30:
                print(f'AI: бюджет времени исчерпан, в очереди осталось карточек: {len(queue)}')
                break
            try:
                done = analyse_and_send(db, json.loads(job), key=key, queued=True)
            except Exception as exc:  # например, Telegram недоступен: карточка остаётся в очереди
                print('Карточка не отправлена, остаётся в очереди:', type(exc).__name__)
                break
            if done:
                queue = queue[1:]
            else:
                break  # ИИ недоступен — остальные тоже ждут следующего запуска
    finally:
        AI_DEADLINE[0] = None


def kv(db, k, v=None):
    if v is None:
        row = db.execute('SELECT v FROM kv WHERE k = ?', (k,)).fetchone()
        return row[0] if row else None
    db.execute('INSERT OR REPLACE INTO kv VALUES (?, ?)', (k, str(v)))
    db.commit()


def handle_updates(db):
    """Обрабатывает нажатия кнопок и замечания пользователя (раз в запуск, без сервера)."""
    chat = str(os.environ['TELEGRAM_CHAT_ID'])
    offset = int(kv(db, 'offset') or 0)
    for upd in tg('getUpdates', offset=offset, timeout=0):
        kv(db, 'offset', upd['update_id'] + 1)
        cb, msg = upd.get('callback_query'), upd.get('message')
        if cb and str(cb['message']['chat']['id']) == chat:
            tg('answerCallbackQuery', callback_query_id=cb['id'])
            action, key = cb['data'].split(':')
            row = db.execute('SELECT job, ai FROM drafts WHERE key = ?', (int(key),)).fetchone()
            if not row:
                continue
            job, ai = json.loads(row[0]), json.loads(row[1] or 'null') or {}
            if action == 'a':
                db.execute("UPDATE drafts SET status = 'approved' WHERE key = ?", (int(key),))
                tg('sendMessage', chat_id=chat, parse_mode='HTML', disable_web_page_preview='true',
                   text=(f"<b>#{key} одобрен.</b> Откройте заказ, вставьте текст и отправьте (уйдёт 1 оплаченный отклик):\n{html.escape(job['url'])}\n\n"
                         f"<pre>{html.escape(str(ai.get('reply', '')))}</pre>")[:4000],
                   reply_markup={'inline_keyboard': [[{'text': '🏆 Заказчик выбрал меня', 'callback_data': f'w:{key}'}]]})
            elif action == 's':
                db.execute("UPDATE drafts SET status = 'skipped' WHERE key = ?", (int(key),))
                tg('sendMessage', chat_id=chat, text=f'#{key} пропущен.')
            elif action == 'e':
                kv(db, 'edit_key', key)
                tg('sendMessage', chat_id=chat, text=f'Напишите одним сообщением, что исправить в отклике #{key}. Новый вариант придёт в течение ~30 минут.')
            elif action == 'w':
                db.execute("UPDATE drafts SET status = 'won' WHERE key = ?", (int(key),))
                tg('sendMessage', chat_id=chat, text=f'🏆 #{key} — в работе. Для выполнения откройте Codex или Claude Code и скажите: «выполняем заказ #{key}».')
            db.commit()
        elif msg and str(msg['chat']['id']) == chat and msg.get('text') and not msg['text'].startswith('/'):
            key = kv(db, 'edit_key')
            if key and key != '0':
                kv(db, 'edit_key', '0')
                row = db.execute('SELECT job FROM drafts WHERE key = ?', (int(key),)).fetchone()
                if row:
                    analyse_and_send(db, json.loads(row[0]), comment=msg['text'], key=int(key))


def run_eval(db):
    import time
    models = [m.strip() for m in os.getenv('EVAL_MODELS', AI_MODEL).split(';') if m.strip()]
    count = max(1, min(8, int(os.getenv('EVAL_COUNT', '3'))))
    rows = db.execute("SELECT data FROM seen WHERE id LIKE 'fl:%' AND score IS NOT NULL ORDER BY found_at DESC LIMIT ?", (count,)).fetchall()
    jobs = [json.loads(r[0]) for r in rows]
    out = []
    for model in models:
        for job in jobs:
            started = time.time()
            try:
                item = {'ok': True, 'ai': ask_ai_checked(job, model=model)}
            except Exception as exc:
                item = {'ok': False, 'error': type(exc).__name__ + ': ' + str(exc.__cause__ or exc)[:200]}
            item.update(model=model, title=job['title'], url=job['url'], description=job['description'][:3000], seconds=round(time.time() - started))
            out.append(item)
            print(f"{model}: {'ok' if item['ok'] else 'ошибка'} за {item['seconds']} с")
            time.sleep(4)
    Path(os.getenv('EVAL_OUT', 'eval.json')).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding='utf-8')
    print(f'Оценка: {len(jobs)} заказов x {len(models)} моделей; результат в артефакте')


def main():
    dry = os.getenv('DRY_RUN') == 'true'
    if not dry and (not os.getenv('TELEGRAM_BOT_TOKEN') or not os.getenv('TELEGRAM_CHAT_ID')):
        raise SystemExit('Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID')
    if os.getenv('TEST_TELEGRAM') == 'true':
        send_text('<b>Проверка бота</b>\nДоставка в Telegram работает.')
        return
    with sqlite3.connect(DB) as db:
        db.execute('CREATE TABLE IF NOT EXISTS sent (id TEXT PRIMARY KEY, sent_at TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS seen (id TEXT PRIMARY KEY, data TEXT, score INTEGER, why TEXT, found_at TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS drafts (key INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, job TEXT, ai TEXT, status TEXT, updated TEXT)')
        db.execute('CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)')
        agent_on = not dry and os.getenv('AGENT', 'false') == 'true'
        if agent_on:
            try:
                handle_updates(db)
            except Exception as exc:
                print('Updates error:', type(exc).__name__)
        if os.getenv('MAIL_DIAG') == 'spam_move':
            import imaplib, email
            from email.utils import parseaddr
            from email.header import decode_header, make_header
            with imaplib.IMAP4_SSL('imap.yandex.ru', timeout=30) as box:
                box.login(os.environ['MAIL_USERNAME'], os.environ['MAIL_APP_PASSWORD'])
                _, folders = box.list()
                junk = [line for line in folders if line and b'\\Junk' in line]
                if len(junk) != 1 or 'MOVE' not in box.capabilities: raise RuntimeError('Safe move unavailable')
                folder = junk[0].rsplit(b' ', 1)[-1].decode('ascii')
                status, _ = box.select(folder)
                if status != 'OK': raise RuntimeError('Cannot open spam')
                status, data = box.uid('search', None, 'FROM', 'news@kwork.ru')
                if status != 'OK': raise RuntimeError('Cannot search spam')
                uids = data[0].split()
                if len(uids) > 25: raise RuntimeError('Too many messages')
                moved = 0
                for uid in uids:
                    status, rows = box.uid('fetch', uid, '(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])')
                    if status != 'OK': raise RuntimeError('Cannot inspect header')
                    raw = next((r[1] for r in rows if isinstance(r, tuple) and isinstance(r[1], bytes)), None)
                    if not raw: raise RuntimeError('Header missing')
                    msg = email.message_from_bytes(raw)
                    sender = parseaddr(msg.get('From', ''))[1].casefold()
                    subject = str(make_header(decode_header(msg.get('Subject', '')))).casefold()
                    if sender != 'news@kwork.ru' or 'проект' not in subject: continue
                    status, _ = box.uid('MOVE', uid, 'INBOX')
                    if status != 'OK': raise RuntimeError('Move failed')
                    moved += 1
                print('Kwork: перемещено из спама во входящие:', moved)
            return
        if os.getenv('MAIL_DIAG') == 'kwork_links':
            import imaplib, email, re
            from urllib.parse import urlsplit, parse_qsl
            from collections import Counter
            shapes = Counter()
            with imaplib.IMAP4_SSL('imap.yandex.ru', timeout=30) as box:
                box.login(os.environ['MAIL_USERNAME'], os.environ['MAIL_APP_PASSWORD'])
                box.select('INBOX', readonly=True)
                status, data = box.uid('search', None, 'FROM', 'news@kwork.ru')
                if status != 'OK': raise RuntimeError('Cannot search mail')
                for uid in data[0].split()[-10:]:
                    status, rows = box.uid('fetch', uid, '(BODY.PEEK[])')
                    if status != 'OK': raise RuntimeError('Cannot read mail')
                    raw = next((r[1] for r in rows if isinstance(r, tuple) and isinstance(r[1], bytes)), None)
                    if not raw: continue
                    msg = email.message_from_bytes(raw, policy=email.policy.default)
                    for part in msg.walk():
                        if part.get_content_type() not in ('text/plain', 'text/html'): continue
                        try: content = part.get_content()
                        except Exception: continue
                        for url in re.findall(r'https?://[^\s<>\"\']+', content):
                            u = urlsplit(url)
                            if (u.hostname or '').lower() not in ('kwork.ru','www.kwork.ru'): continue
                            parts = [x for x in u.path.split('/') if x]
                            safe = [x if x.lower() in ('projects','project','view','go','click','track','redirect','categories','user','new') else ('<number>' if x.isdigit() else '<other>') for x in parts]
                            keys = sorted(k for k, _ in parse_qsl(u.query) if k in ('id', 'project', 'project_id', 'utm_source', 'utm_medium'))
                            if 'project' in keys and len(parts) == 1 and re.fullmatch(r'[A-Za-z_-]{1,30}', parts[0]):
                                safe[0] = parts[0]
                                val = dict(parse_qsl(u.query)).get('project', '')
                                keys.append('project-value-numeric' if val.isdigit() else 'project-value-other')
                            shapes['/' + '/'.join(safe) + ('?' + '&'.join(keys) if keys else '')] += 1
            for shape, count in shapes.most_common(): print('Kwork форма ссылки:', shape, count)
            return
        if os.getenv('MAIL_DIAG') == 'kwork_detail':
            import re
            jobs = mailbox_jobs(os.environ['MAIL_USERNAME'], os.environ['MAIL_APP_PASSWORD'])
            for j in jobs:
                if j['source'] == 'Kwork' and ('описание карточек' in j['title'].casefold() or 'поздравление' in j['title'].casefold()):
                    desc = re.sub(r'https?://\S+|[\w.+-]+@[\w.-]+', '[скрыто]', j['description'])
                    print('Описание тестового публичного проекта:', desc[:300])
            return
        if os.getenv('MAIL_DIAG') == 'spam_check':
            import imaplib, email
            with imaplib.IMAP4_SSL('imap.yandex.ru', timeout=30) as box:
                box.login(os.environ['MAIL_USERNAME'], os.environ['MAIL_APP_PASSWORD'])
                status, folders = box.list()
                junk = [line for line in folders if line and b'\\Junk' in line]
                print('Спам: обнаружено папок', len(junk), '; MOVE:', 'MOVE' in box.capabilities)
                if len(junk) != 1:
                    raise RuntimeError('Cannot identify spam folder uniquely')
                folder = junk[0].rsplit(b' ', 1)[-1].decode('ascii')
                status, _ = box.select(folder, readonly=True)
                if status != 'OK': raise RuntimeError('Cannot open spam')
                status, data = box.uid('search', None, 'FROM', 'news@kwork.ru')
                if status != 'OK': raise RuntimeError('Cannot search spam')
                print('Спам Kwork: писем от news@kwork.ru', len(data[0].split()))
            return
        if os.getenv('MAIL_DIAG') == 'confirm':  # разово: подтвердить пересылку Mail.ru (по просьбе владельца)
            confirm_forwarding(os.environ['MAIL_USERNAME'], os.environ['MAIL_APP_PASSWORD'])
            return
        if os.getenv('MAIL_DIAG') == 'true':  # диагностика ящика: домены писем + публичные заказы с причиной оценки
            mailbox_diagnostics(os.environ['MAIL_USERNAME'], os.environ['MAIL_APP_PASSWORD'])
            jobs = list(mailbox_jobs(os.environ['MAIL_USERNAME'], os.environ['MAIL_APP_PASSWORD']))
            for source in ('FL.ru', 'Kwork'):
                unique = {j['id']: j for j in jobs if j['source'] == source}
                in_db = sum(bool(db.execute('SELECT 1 FROM seen WHERE id = ?', (k,)).fetchone()) for k in unique)
                with_desc = sum(bool(j['description']) for j in unique.values())
                print(f'Проверка {source}: уникальных {len(unique)}, с описанием {with_desc}, уже в базе {in_db}')
                for j in unique.values():
                    points, why = score(j)
                    saved = db.execute('SELECT score FROM seen WHERE id = ?', (j['id'],)).fetchone()
                    print(f'Оценка {source}: {j["title"][:100]} | описание {len(j["description"])} симв. | {points} | {why} | в базе: {saved[0] if saved else "нет"}')
            return
        if os.getenv('AGENT_EVAL') == 'true':  # сравнение моделей без Telegram: результат в файл-артефакт
            run_eval(db)
            return
        if os.getenv('AGENT_TEST') == 'true':  # один разбор последнего присланного заказа
            project_id = os.getenv('TEST_PROJECT_ID', '').strip()
            if project_id:
                if not re.fullmatch(r'\d{1,12}', project_id):
                    raise SystemExit('Некорректный номер заказа FL.ru')
                pattern = r'^https://(?:www\.)?fl\.ru/projects/' + re.escape(project_id) + r'/'
                saved = [json.loads(row[0]) for row in db.execute("SELECT data FROM seen WHERE id LIKE 'fl:%'")]
                job = next((item for item in saved if re.match(pattern, item['url'])), None)
                if job is None:
                    job = next((item for item in fl_jobs(fetch(FL_URL)) if re.match(pattern, item['url'])), None)
                if not job:
                    raise SystemExit('Заказ не найден в актуальной ленте FL.ru')
            else:
                rescore_saved(db)
                row = db.execute("SELECT s.data FROM seen s JOIN sent t ON s.id = t.id WHERE s.score IS NOT NULL AND s.id LIKE 'fl:%' AND julianday(t.sent_at) >= (SELECT max(julianday(sent_at)) FROM sent) - 10.0/1440 ORDER BY s.score DESC, t.sent_at DESC LIMIT 1").fetchone()
                if not row:
                    raise SystemExit('Нет присланных заказов для теста')
                job = json.loads(row[0])
            analyse_and_send(db, job, test=True)
            return
        fl_file = os.getenv('FL_FILE')  # проверка на сохранённой ленте
        sources = [('FL.ru', lambda: fl_jobs(Path(fl_file).read_bytes() if fl_file else fetch(FL_URL), None))]
        if os.getenv('MAIL_USERNAME') and os.getenv('MAIL_APP_PASSWORD'):
            sources.append(('Почта', lambda: mailbox_jobs(os.environ['MAIL_USERNAME'], os.environ['MAIL_APP_PASSWORD'])))
        if os.getenv('ENABLE_KWORK', '').lower() == 'true':
            sources.append(('Kwork', lambda: kwork_jobs(fetch(KWORK_URL, headers={'User-Agent': 'Mozilla/5.0'}))))
        if os.getenv('ENABLE_HH', '').lower() == 'true':
            sources.append(('hh.ru', hh_jobs))
        errors, stats = collect(db, sources)
        rescore_saved(db)
        print(f"Новых заказов: {stats['new']}, подходят профилю: {stats['kept']}, дополнено описанием из писем: {stats.get('enriched', 0)}")
        # Заказы отправляются сразу, в том запуске, где найдены (не больше DIGEST_SIZE за запуск, без суточного лимита).
        picked = pick(db)
        if dry:
            print(re.sub(r'<[^>]+>', '', digest_text([(j, sc, why) for j, sc, why, _ in picked])))
        elif picked:
            send_text(digest_text([(j, sc, why) for j, sc, why, _ in picked]))
            for *_, job_id in picked:
                db.execute('INSERT OR IGNORE INTO sent VALUES (?, ?)', (job_id, datetime.now(timezone.utc).isoformat()))
            db.commit()
            print(f'Отправлено в Telegram: {len(picked)}')
            if agent_on:
                enqueue_cards(db, [job for job, *_ in picked])
        else:
            waiting = db.execute("SELECT count(*) FROM seen WHERE score IS NOT NULL AND id NOT IN (SELECT id FROM sent)").fetchone()[0]
            print(f'Новых подходящих заказов для отправки нет (подходящих неотправленных за всё время: {waiting}, свежих за сутки среди них нет)')
            for jid, found_at, sc in db.execute("SELECT id, found_at, score FROM seen WHERE score IS NOT NULL AND id NOT IN (SELECT id FROM sent) ORDER BY found_at DESC LIMIT 8"):
                print(f'  ждёт: {jid[:60]} · найден {found_at[:16]} · {sc} б.')
        if agent_on:
            if not kv(db, 'requeued_failed_v1'):  # разово: карточки 15.12, не получившие разбор из-за перегрузки ИИ
                since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
                n = db.execute("UPDATE drafts SET status = 'queued:0' WHERE status = 'new' AND ai = 'null' AND updated >= ?", (since,)).rowcount
                kv(db, 'requeued_failed_v1', n)
                print(f'AI: повторно в очереди карточек без разбора: {n}')
            process_queue(db)
        if errors:
            raise SystemExit('Ошибки источников или Telegram: ' + '; '.join(errors))


if __name__ == '__main__':
    main()
