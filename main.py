import html
import json
import os
import re
import sqlite3
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

FL_URL = 'https://www.fl.ru/rss/all.xml'
DEFAULT_TERMS = 'telegram;телеграм;чат-бот;чатбот;chatbot;бота;ботов;бот для;бот на;ии;искусственн;нейросет;gpt;llm;ai агент;автоматизац;n8n;python;парсинг;парсер'
DB = os.getenv('DB_PATH', 'vacancies.sqlite3')

# --- Профиль Владимира: что интересно и что отсекать ---
MIN_BUDGET_RUB = int(os.getenv('MIN_BUDGET_RUB', '5000'))
DIGEST_SIZE = int(os.getenv('DIGEST_SIZE', '5'))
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
    for word in STOP:
        if word in low:
            return None, 'стоп-слово: ' + word
    rub, raw = budget(job['title'] + ' ' + job['description'][:300])
    hourly = 'за час' in low
    if rub is not None and not hourly and rub < MIN_BUDGET_RUB:
        return None, f'бюджет {raw} < {MIN_BUDGET_RUB} ₽'
    strong, medium = found(text, STRONG), found(text, MEDIUM)
    points = 3 * len(strong) + 2 * len(medium)
    cat = job.get('category', '').casefold()
    if any(w in cat for w in ('программ', 'бот', 'ai', 'ии', 'автоматиз')):
        points += 2
    if rub and rub >= 20000:
        points += 2
    elif rub and rub >= 10000:
        points += 1
    if points < MIN_SCORE:
        return None, 'мало совпадений с профилем'
    reasons = ', '.join(sorted(strong) + sorted(medium - strong))
    money = (raw + (' в час' if hourly else '')) if raw else 'бюджет не указан'
    return points, f'{reasons} · {money}'


def fetch(url, data=None, headers=None):
    req = urllib.request.Request(url, data=data, headers=headers or {'User-Agent': 'VacancyFinder/1.0'})
    with urllib.request.urlopen(req, timeout=30) as response:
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



def freelancehunt_rss_jobs(data, terms=None):
    root = ET.fromstring(data)
    items = root.findall('./channel/item')
    if not items:
        raise ValueError('Freelancehunt RSS has no items')
    for item in items:
        title = clean(item.findtext('title'))
        description = clean(item.findtext('description'))
        url = (item.findtext('link') or '').strip()
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != 'https' or parsed.hostname != 'freelancehunt.com' or not parsed.path.startswith('/project/'):
            continue
        canonical = urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, '', ''))
        cats = ' / '.join(c.text or '' for c in item.findall('category'))
        yield {'id': 'freelancehunt-rss:' + canonical, 'title': title, 'description': description, 'url': canonical, 'source': 'Freelancehunt', 'category': cats}


def freelancehunt_jobs(terms):
    token = os.environ['FREELANCEHUNT_TOKEN']
    headers = {'Authorization': 'Bearer ' + token, 'Accept-Language': 'ru', 'User-Agent': 'VacancyFinder/1.0'}
    payload = json.loads(fetch('https://api.freelancehunt.com/v2/projects', headers=headers))
    for project in payload['data']:
        attrs = project.get('attributes') or {}
        title = clean(attrs.get('name', ''))
        description = clean(attrs.get('description_html') or attrs.get('description') or '')
        url = (project.get('links') or {}).get('self', '')
        if matches(title + ' ' + description, terms) and url.startswith('https://freelancehunt.com/'):
            yield {'id': 'freelancehunt:' + str(project['id']), 'title': title, 'description': description, 'url': url, 'source': 'Freelancehunt'}


def hh_jobs():
    queries = os.getenv('SEARCH_QUERIES', 'разработчик telegram ботов;разработчик чат-ботов;автоматизация python;AI агент').split(';')
    for query in filter(None, (q.strip() for q in queries)):
        params = {'text': query, 'area': os.getenv('HH_AREA', '113'), 'per_page': 30, 'order_by': 'publication_time', 'period': 3, 'schedule': 'remote'}
        headers = {'User-Agent': os.environ['HH_USER_AGENT']}
        payload = json.loads(fetch('https://api.hh.ru/vacancies?' + urllib.parse.urlencode(params), headers=headers))
        for job in payload['items']:
            yield {'id': 'hh:' + str(job['id']), 'title': job['name'], 'description': (job.get('employer') or {}).get('name', ''), 'url': job.get('alternate_url', ''), 'source': 'hh.ru'}


def send_text(text):
    data = urllib.parse.urlencode({'chat_id': os.environ['TELEGRAM_CHAT_ID'], 'text': text, 'parse_mode': 'HTML', 'disable_web_page_preview': 'true'}).encode()
    result = json.loads(fetch('https://api.telegram.org/bot' + os.environ['TELEGRAM_BOT_TOKEN'] + '/sendMessage', data))
    if not result.get('ok'):
        raise RuntimeError('Telegram did not accept the message')


def digest_text(rows):
    if not rows:
        return '<b>Подборка заказов</b>\nСегодня подходящих заказов не нашлось.'
    parts = [f'<b>Подборка заказов: {len(rows)}</b>']
    for n, (job, points, why) in enumerate(rows, 1):
        parts.append(f"\n<b>{n}. {html.escape(job['title'][:150])}</b>\n{html.escape(job['source'])} · {points} баллов\n"
                     f"Почему: {html.escape(why)}\n{html.escape(job['description'][:220])}…\n{html.escape(job['url'])}")
    return '\n'.join(parts)[:4000]


def collect(db, sources):
    errors, stats = [], {'new': 0, 'kept': 0}
    for source, get_jobs in sources:
        try:
            for job in get_jobs():
                if db.execute('SELECT 1 FROM seen WHERE id = ?', (job['id'],)).fetchone():
                    continue
                points, why = score(job)
                db.execute('INSERT INTO seen VALUES (?, ?, ?, ?, ?)', (job['id'], json.dumps(job, ensure_ascii=False), points, why, datetime.now(timezone.utc).isoformat()))
                stats['new'] += 1
                stats['kept'] += points is not None
            db.commit()
        except Exception as exc:
            status = getattr(exc, 'code', None)
            errors.append(f'{source}: {type(exc).__name__}' + (f' HTTP {status}' if status else ''))
    return errors, stats


def pick(db):
    rows = db.execute("SELECT id, data, score, why FROM seen WHERE score IS NOT NULL AND id NOT IN (SELECT id FROM sent) "
                      "AND found_at >= datetime('now', '-3 days') ORDER BY score DESC, found_at DESC LIMIT ?", (DIGEST_SIZE,)).fetchall()
    return [(json.loads(d), sc, why, i) for i, d, sc, why in rows]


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
        fl_file, fh_file = os.getenv('FL_FILE'), os.getenv('FH_FILE')  # для проверки на сохранённых лентах
        sources = [('FL.ru', lambda: fl_jobs(open(fl_file, 'rb').read() if fl_file else fetch(FL_URL), None)),
                   ('Freelancehunt', lambda: freelancehunt_rss_jobs(open(fh_file, 'rb').read() if fh_file else fetch('https://freelancehunt.com/projects.rss'), None))]
        if os.getenv('ENABLE_HH', '').lower() == 'true':
            sources.append(('hh.ru', hh_jobs))
        errors, stats = collect(db, sources)
        print(f"Новых заказов: {stats['new']}, подходят профилю: {stats['kept']}")
        if os.getenv('DIGEST') == 'true':
            picked = pick(db)
            text = digest_text([(j, sc, why) for j, sc, why, _ in picked])
            if dry:
                print(re.sub(r'<[^>]+>', '', text))
            else:
                send_text(text)
                for *_, job_id in picked:
                    db.execute('INSERT OR IGNORE INTO sent VALUES (?, ?)', (job_id, datetime.now(timezone.utc).isoformat()))
                db.commit()
        if errors:
            raise SystemExit('Ошибки источников или Telegram: ' + '; '.join(errors))


if __name__ == '__main__':
    main()
