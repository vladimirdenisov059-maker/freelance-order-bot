"""Read order notifications from the dedicated mailbox without modifying messages."""
import email
import email.policy
import imaplib
import re
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header
from html.parser import HTMLParser
from urllib.parse import urlsplit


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
    links, texts = [], []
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
            parser = Links()
            parser.feed(content)
            links.extend(parser.links)
        else:
            texts.append(content)
            links.extend((url, '') for url in re.findall(r'https://[^\s<>"\']+', content))
    # Generic digest subjects and labels are not reliable project descriptions.
    # Keep one project per meaningful link and never invent its contents.
    seen = set()
    for url, label in links:
        match = project_link(url)
        if not match or match[0] in seen:
            continue
        seen.add(match[0])
        title = label.strip() or subject.strip()
        if not title:
            continue
        description = ' '.join(' '.join(texts).split())[:3000] if len(links) == 1 else ''
        yield {'id': match[0], 'source': match[1], 'url': match[2], 'title': title[:250],
               'description': description, 'category': '', 'origin': 'mail'}


def mailbox_jobs(username, password):
    """Read recent INBOX messages in read-only mode; no status changes or deletion."""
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
