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


def fetch(url, data=None, headers=None):
    req = urllib.request.Request(url, data=data, headers=headers or {'User-Agent': 'VacancyFinder/1.0'})
    with urllib.request.urlopen(req, timeout=30) as response:
        return response.read(2_000_000)


def clean(value):
    return html.unescape(re.sub(r'<[^>]+>', ' ', value or '')).strip()


def matches(text, terms):
    text = text.casefold()
    return any(re.search(r'(?<!\w)' + re.escape(term.casefold()) + (r'(?!\w)' if len(term) <= 3 else ''), text) for term in terms)


def fl_jobs(data, terms):
    root = ET.fromstring(data)
    for item in root.findall('./channel/item'):
        title = clean(item.findtext('title'))
        description = clean(item.findtext('description'))
        url = (item.findtext('link') or '').strip()
        if not url.startswith(('https://www.fl.ru/', 'https://fl.ru/')):
            continue
        if matches(title + ' ' + description, terms):
            yield {'id': 'fl:' + (item.findtext('guid') or url), 'title': title, 'description': description, 'url': url, 'source': 'FL.ru'}



def freelancehunt_rss_jobs(data, terms):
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
        if matches(title + ' ' + description, terms):
            yield {'id': 'freelancehunt-rss:' + canonical, 'title': title, 'description': description, 'url': canonical, 'source': 'Freelancehunt'}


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


def send(job):
    text = f"<b>{html.escape(job['title'])}</b>\n{html.escape(job['source'])}\n{html.escape(job['description'][:800])}\n{html.escape(job['url'])}"
    data = urllib.parse.urlencode({'chat_id': os.environ['TELEGRAM_CHAT_ID'], 'text': text, 'parse_mode': 'HTML', 'disable_web_page_preview': 'true'}).encode()
    result = json.loads(fetch('https://api.telegram.org/bot' + os.environ['TELEGRAM_BOT_TOKEN'] + '/sendMessage', data))
    if not result.get('ok'):
        raise RuntimeError('Telegram did not accept the message')


def main():
    if not os.getenv('TELEGRAM_BOT_TOKEN') or not os.getenv('TELEGRAM_CHAT_ID'):
        raise SystemExit('Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID')
    if os.getenv('TEST_TELEGRAM') == 'true':
        send({'title': 'Проверка бота', 'description': 'Доставка в Telegram работает.', 'url': 'https://www.fl.ru/', 'source': 'Тест'})
        return
    terms = [t.strip() for t in os.getenv('SEARCH_TERMS', DEFAULT_TERMS).split(';') if t.strip()]
    errors = []
    with sqlite3.connect(DB) as db:
        db.execute('CREATE TABLE IF NOT EXISTS sent (id TEXT PRIMARY KEY, sent_at TEXT NOT NULL)')
        sources = [('FL.ru', lambda: fl_jobs(fetch(FL_URL), terms))]
        sources.append(('Freelancehunt', lambda: freelancehunt_rss_jobs(fetch('https://freelancehunt.com/projects.rss'), terms)))
        if os.getenv('ENABLE_HH', '').lower() == 'true':
            sources.append(('hh.ru', hh_jobs))
        for source, get_jobs in sources:
            try:
                for job in get_jobs():
                    if db.execute('SELECT 1 FROM sent WHERE id = ?', (job['id'],)).fetchone():
                        continue
                    send(job)
                    db.execute('INSERT INTO sent VALUES (?, ?)', (job['id'], datetime.now(timezone.utc).isoformat()))
                    db.commit()
            except Exception as exc:
                status = getattr(exc, 'code', None)
                errors.append(f'{source}: {type(exc).__name__}' + (f' HTTP {status}' if status else ''))
        if errors:
            raise SystemExit('Ошибки источников или Telegram: ' + '; '.join(errors))

if __name__ == '__main__':
    main()
