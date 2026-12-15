"""Read order notifications from the dedicated mailbox without modifying messages."""
import email
import email.policy
import imaplib
import re
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header
from html.parser import HTMLParser
from urllib.parse import urlsplit, parse_qs


class Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links, self.href, self.label = [], None, []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == 'a':
            self.href = dict(attrs).get('href')
            self.label = []

    def handle_data(self, data):
        if self.href:
            self.label.append(data)

    def handle_endtag(self, tag):
        if tag.lower() == 'a' and self.href:
            self.links.append((self.href, ' '.join(''.join(self.label).split())))
            self.href, self.label = None, []


class Flow(HTMLParser):
    """Text stream with link boundaries: lets us take the text under each project link as its description."""
    SKIP = {'script', 'style', 'head', 'title'}
    BREAK = {'br', 'p', 'div', 'tr', 'td', 'li', 'table', 'h1', 'h2', 'h3', 'h4'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.items, self.skip, self.href = [], 0, None

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in self.SKIP:
            self.skip += 1
        elif tag == 'a':
            self.href = dict(attrs).get('href') or ''
            self.items.append(('link', self.href))
        elif tag in self.BREAK:
            self.items.append(('text', '\n'))

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag == 'a':
            self.items.append(('end', None))
            self.href = None
        elif tag in self.BREAK:
            self.items.append(('text', '\n'))

    def handle_data(self, data):
        if not self.skip:
            self.items.append(('label' if self.href is not None else 'text', data))


FOOTER = re.compile(r'(?i)настроить список|отписаться|вы получили это письмо|служба поддержки|©|все заказы на')
GENERIC_LABEL = re.compile(r'(?i)^(?:откликнуться|подробнее|смотреть|открыть|перейти|ответить)\b')


def html_blocks(content):
    """[(project match, title, description)] in order of appearance."""
    flow = Flow()
    flow.feed(content)
    blocks, current, in_project = [], None, False
    for kind, value in flow.items:
        if kind == 'link':
            match = project_link(value)
            in_project = bool(match)
            if match and (current is None or current['match'][0] != match[0]):
                current = {'match': match, 'labels': [], 'text': []}
                blocks.append(current)
            if match:
                current['labels'].append('')
        elif kind == 'end':
            in_project = False
        elif kind == 'label' and in_project:
            current['labels'][-1] += value
        elif kind == 'text' and current is not None:
            current['text'].append(value)
    result = []
    for b in blocks:
        labels = [' '.join(l.split()) for l in b['labels']]
        title = max((l for l in labels if l and not GENERIC_LABEL.match(l)), key=len, default='')
        text = ''.join(b['text'])
        cut = FOOTER.search(text)
        text = ' '.join((text[:cut.start()] if cut else text).split())
        result.append((b['match'], title, text[:800]))
    return result


def project_link(url):
    """Only direct links to projects on the two permitted exchanges."""
    try:
        p = urlsplit(url.strip().rstrip('.,)>'))
        host = (p.hostname or '').lower()
        if p.scheme != 'https' or p.username or p.password or p.port not in (None, 443):
            return None
        if host in ('kwork.ru', 'www.kwork.ru'):
            m = re.fullmatch(r'/projects/(\d{1,15})(?:/view)?/?', p.path)
            if m:
                return 'mail-kwork:' + m[1], 'Kwork', f'https://kwork.ru/projects/{m[1]}/view'
            if p.path == '/new_offer':
                ids = parse_qs(p.query).get('project', [])
                if len(ids) == 1 and re.fullmatch(r'\d{1,15}', ids[0]):
                    return 'mail-kwork:' + ids[0], 'Kwork', f'https://kwork.ru/projects/{ids[0]}/view'
        if host in ('fl.ru', 'www.fl.ru'):
            m = re.match(r'^/projects/(\d{1,15})(?:/|$)', p.path)
            if m:
                return 'fl:' + 'https://www.fl.ru' + p.path, 'FL.ru', 'https://www.fl.ru' + p.path
    except ValueError:
        pass
    return None


def message_jobs(raw):
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    subject = str(make_header(decode_header(msg.get('Subject', ''))))
    parts = msg.walk() if msg.is_multipart() else [msg]
    links, blocks = [], []
    for part in parts:
        if part.get_content_disposition() == 'attachment' or part.get_content_type() not in ('text/plain', 'text/html'):
            continue
        try:
            content = part.get_content()
        except (LookupError, UnicodeError):
            continue
        if not isinstance(content, str):
            continue
        if part.get_content_type() == 'text/html':
            blocks.extend(html_blocks(content))
        else:
            links.extend((url, '') for url in re.findall(r'https://[^\s<>"\']+', content))
    # Generic digest subjects and labels are not reliable project descriptions.
    # Keep one project per meaningful link and never invent its contents.
    seen = set()
    for match, title, description in blocks:
        if match[0] in seen or not (title or subject.strip()):
            continue
        seen.add(match[0])
        # Kwork places the project link at the end of each card; following
        # text belongs to the next card, not to this project.
        if match[1] == 'Kwork':
            description = ''
        yield {'id': match[0], 'source': match[1], 'url': match[2], 'title': (title or subject.strip())[:250],
               'description': description, 'category': '', 'origin': 'mail'}
    for url, label in links:
        match = project_link(url)
        if not match or match[0] in seen:
            continue
        seen.add(match[0])
        title = label.strip() or subject.strip()
        if not title:
            continue
        yield {'id': match[0], 'source': match[1], 'url': match[2], 'title': title[:250],
               'description': '', 'category': '', 'origin': 'mail'}


def mailbox_jobs(username, password, attempts=3, pause=15):
    """Read recent INBOX messages in read-only mode; retries on dropped IMAP connections."""
    import time
    for attempt in range(attempts):
        try:
            return list(_mailbox_jobs_once(username, password))
        except (imaplib.IMAP4.abort, OSError) as exc:
            print(f'Почта: обрыв соединения ({type(exc).__name__}), попытка {attempt + 1} из {attempts}')
            if attempt == attempts - 1:
                raise
            time.sleep(pause)


def _mailbox_jobs_once(username, password):
    since = (datetime.now(timezone.utc) - timedelta(days=4)).strftime('%d-%b-%Y')
    with imaplib.IMAP4_SSL('imap.yandex.ru', timeout=30) as box:
        box.login(username, password)
        status, _ = box.select('INBOX', readonly=True)
        if status != 'OK':
            raise RuntimeError('Cannot open inbox')
        status, data = box.uid('search', None, 'SINCE', since)
        if status != 'OK':
            raise RuntimeError('Cannot search inbox')
        for uid in data[0].split()[-200:]:
            status, records = box.uid('fetch', uid, '(BODY.PEEK[])')
            if status != 'OK':
                raise RuntimeError('Cannot read inbox message')
            raw = next((r[1] for r in records if isinstance(r, tuple) and isinstance(r[1], bytes)), None)
            if raw and len(raw) <= 2_000_000:
                yield from message_jobs(raw)


def mailbox_diagnostics(username, password, days=4):
    """Diagnostics for public logs: only sender domains, link hosts and counts — no text, no addresses."""
    from collections import Counter
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime('%d-%b-%Y')
    with imaplib.IMAP4_SSL('imap.yandex.ru', timeout=30) as box:
        box.login(username, password)
        box.select('INBOX', readonly=True)
        _, data = box.uid('search', None, 'SINCE', since)
        uids = data[0].split()
        print(f'Ящик: писем за {days} дн.: {len(uids)}')
        for uid in uids[-30:]:
            _, records = box.uid('fetch', uid, '(BODY.PEEK[])')
            raw = next((r[1] for r in records if isinstance(r, tuple) and isinstance(r[1], bytes)), None)
            if not raw:
                continue
            msg = email.message_from_bytes(raw, policy=email.policy.default)
            sender = str(msg.get('From', ''))
            domain = (re.findall(r'@([\w.-]+)', sender) or ['?'])[-1].lower()
            hosts, direct = Counter(), 0
            for part in (msg.walk() if msg.is_multipart() else [msg]):
                if part.get_content_type() not in ('text/plain', 'text/html'):
                    continue
                try:
                    content = part.get_content()
                except (LookupError, UnicodeError):
                    continue
                for url in re.findall(r'https?://[^\s<>"\']+', content if isinstance(content, str) else ''):
                    hosts[(urlsplit(url).hostname or '?').lower()] += 1
                    direct += bool(project_link(url))
            fwd = 'пересылка' if msg.get('X-Forwarded-To') or msg.get('X-Forwarded-Message-Id') or msg.get('Resent-From') else ''
            service = domain.endswith(('mail.ru', 'fl.ru', 'free-lance.ru', 'kwork.ru'))
            subject = str(make_header(decode_header(msg.get('Subject', '')))) if service else '(тема скрыта)'
            paths = sorted({urlsplit(u).path for u in re.findall(r'https?://e\.mail\.ru[^\s<>"\']*', str(raw, 'latin-1'))})[:5] if service else []
            print(f'  тема: {subject[:120]}; пути e.mail.ru: {paths}')
            print(f'- от домена {domain} {fwd}; ссылок {sum(hosts.values())}, прямых на заказы {direct}; хосты: ' +
                  ', '.join(f'{h}×{n}' for h, n in hosts.most_common(6)))


def confirm_forwarding(username, password):
    """One-off: open the 'confirm' button of a Mail.ru forwarding confirmation letter (owner's request)."""
    import urllib.request
    since = (datetime.now(timezone.utc) - timedelta(days=7)).strftime('%d-%b-%Y')
    with imaplib.IMAP4_SSL('imap.yandex.ru', timeout=30) as box:
        box.login(username, password)
        box.select('INBOX', readonly=True)
        _, data = box.uid('search', None, 'SINCE', since)
        for uid in reversed(data[0].split()):
            _, records = box.uid('fetch', uid, '(BODY.PEEK[])')
            raw = next((r[1] for r in records if isinstance(r, tuple) and isinstance(r[1], bytes)), None)
            msg = email.message_from_bytes(raw, policy=email.policy.default)
            subject = str(make_header(decode_header(msg.get('Subject', ''))))
            if not str(msg.get('From', '')).lower().rstrip('>').endswith('mail.ru') or not subject.startswith('Подтвердите пересылку'):
                continue
            parser = Links()
            for part in msg.walk():
                if part.get_content_type() == 'text/html':
                    parser.feed(part.get_content())
            buttons = [(h, l) for h, l in parser.links if 'подтверд' in l.lower()]
            print('Кнопок «Подтвердить»:', len(buttons), '; подписи всех ссылок:', [l[:40] for _, l in parser.links if l][:12])
            for href, label in buttons[:1]:
                req = urllib.request.Request(href, headers={'User-Agent': 'Mozilla/5.0'})
                with urllib.request.urlopen(req, timeout=30) as resp:
                    page = resp.read(300_000).decode('utf-8', 'replace')
                    final = urlsplit(resp.geturl())
                    title = re.search(r'<title[^>]*>(.*?)</title>', page, re.S | re.I)
                    texts = re.findall(r'[^<>]{0,80}(?:пересылк|подтвержд|ошибк)[^<>]{0,80}', page, re.I)[:5]
                    print('Ответ:', resp.status, final.hostname + final.path, '| заголовок:', title and ' '.join(title[1].split())[:100])
                    print('Текст страницы:', [' '.join(t.split()) for t in texts])
            return
        print('Письмо подтверждения не найдено')
