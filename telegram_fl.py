"""Parse FL notifications received through an explicitly connected Telegram chat."""
from urllib.parse import urlsplit
import re


def parse_fl_business_message(message):
    """Return one order from FL's bot, or None. Never process unrelated chats."""
    sender = message.get('from') or {}
    chat = message.get('chat') or {}
    if (str(sender.get('username', '')).casefold() != 'flru_projects_bot'
            or not sender.get('is_bot') or chat.get('type') != 'private'
            or sender.get('id') != chat.get('id')):
        return None
    text = message.get('text') or message.get('caption') or ''
    if not text.strip():
        return None
    links = []
    for entity in (message.get('entities') or []) + (message.get('caption_entities') or []):
        if entity.get('type') == 'text_link':
            links.append(entity.get('url', ''))
    links.extend(re.findall(r'https://[^\s<>"\']+', text))
    for row in (message.get('reply_markup') or {}).get('inline_keyboard', []):
        links.extend(button.get('url', '') for button in row if isinstance(button, dict))
    for link in links:
        try:
            url = urlsplit(link.rstrip('.,)>'))
            if (url.scheme != 'https' or url.hostname not in ('fl.ru', 'www.fl.ru')
                    or url.username or url.password or url.port not in (None, 443)):
                continue
            match = re.match(r'^/projects/(\d{1,15})(?:/|$)', url.path)
            if not match:
                continue
            clean_url = 'https://www.fl.ru' + url.path
            lines = [line.strip() for line in text.splitlines() if line.strip()]
            return {'id': 'tg-fl:' + match.group(1), 'title': lines[0][:250],
                    'description': '\n'.join(lines[1:])[:3000], 'url': clean_url,
                    'source': 'FL.ru · Telegram', 'category': '', 'origin': 'telegram'}
        except (TypeError, ValueError):
            continue
    return None
