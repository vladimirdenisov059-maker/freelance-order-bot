"""Opt-in collection of FL.ru notifications from one Telegram conversation.

The Telegram session grants account-wide access: it must be created and stored
securely by the account owner. This module does not authenticate interactively,
send messages, mark messages read, or enumerate other conversations.
"""
import asyncio
import os
from datetime import datetime, timedelta, timezone

from telegram_fl import parse_fl_business_message

FL_BOT = 'flru_projects_bot'


def convert_message(message, peer_id):
    """Translate one notification into the same validated order format."""
    if getattr(message, 'sender_id', None) != peer_id or getattr(message, 'out', True):
        return None
    text = getattr(message, 'message', '') or ''
    links = []
    for entity in getattr(message, 'entities', None) or []:
        url = getattr(entity, 'url', None)
        if url:
            links.append({'type': 'text_link', 'url': url})
    keyboard = []
    markup = getattr(message, 'reply_markup', None)
    for row in getattr(markup, 'rows', None) or []:
        buttons = []
        for button in getattr(row, 'buttons', None) or []:
            url = getattr(button, 'url', None)
            if url:
                buttons.append({'url': url})
        keyboard.append(buttons)
    return parse_fl_business_message({
        'from': {'id': peer_id, 'username': FL_BOT, 'is_bot': True},
        'chat': {'id': peer_id, 'type': 'private'},
        'text': text, 'entities': links, 'reply_markup': {'inline_keyboard': keyboard},
    })


async def _read_notifications(api_id, api_hash, session):
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    client = TelegramClient(StringSession(session), int(api_id), api_hash,
                            receive_updates=False, timeout=20, request_retries=1,
                            connection_retries=1, flood_sleep_threshold=0)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            raise RuntimeError('Telegram account authorization required')
        peer = await client.get_entity(FL_BOT)
        if not getattr(peer, 'bot', False) or (getattr(peer, 'username', '') or '').casefold() != FL_BOT:
            raise RuntimeError('Unexpected FL notification sender')
        cutoff = datetime.now(timezone.utc) - timedelta(days=3)
        jobs = []
        async for message in client.iter_messages(peer, limit=100):
            if message.date and message.date < cutoff:
                break
            job = convert_message(message, peer.id)
            if job:
                jobs.append(job)
        return jobs
    finally:
        await client.disconnect()


def fl_telegram_jobs():
    """Fetch only the FL bot's last 100 messages or three days, whichever is less."""
    return asyncio.run(_read_notifications(os.environ['TG_USER_API_ID'],
                                           os.environ['TG_USER_API_HASH'],
                                           os.environ['TG_USER_SESSION']))
