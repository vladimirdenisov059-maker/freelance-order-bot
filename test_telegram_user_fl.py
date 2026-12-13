import asyncio
import sys
import types
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from telegram_user_fl import _read_notifications, convert_message


class UserTelegramTests(unittest.TestCase):
    def message(self):
        button = types.SimpleNamespace(url='https://www.fl.ru/projects/123/test.html')
        return types.SimpleNamespace(sender_id=10, out=False,
            message='Создать Telegram-бота\nБюджет: 15000 руб.', entities=[],
            reply_markup=types.SimpleNamespace(rows=[types.SimpleNamespace(buttons=[button])]),
            date=datetime.now(timezone.utc))

    def test_sender_filter(self):
        self.assertEqual(convert_message(self.message(), 10)['id'], 'tg-fl:123')
        self.assertIsNone(convert_message(self.message(), 11))
        message = self.message()
        message.out = True
        self.assertIsNone(convert_message(message, 10))

    def test_reads_only_expected_peer_and_disconnects(self):
        calls = []
        message = self.message()
        class FakeClient:
            def __init__(self, *args, **kwargs): calls.append(('init', kwargs))
            async def connect(self): calls.append(('connect',))
            async def disconnect(self): calls.append(('disconnect',))
            async def is_user_authorized(self): return True
            async def get_entity(self, name):
                calls.append(('peer', name))
                return types.SimpleNamespace(id=10, bot=True, username=name)
            async def iter_messages(self, peer, limit):
                calls.append(('history', peer.id, limit))
                yield message
        telethon = types.ModuleType('telethon')
        telethon.TelegramClient = FakeClient
        sessions = types.ModuleType('telethon.sessions')
        sessions.StringSession = lambda session: session
        with patch.dict(sys.modules, {'telethon': telethon, 'telethon.sessions': sessions}):
            jobs = asyncio.run(_read_notifications('123', 'hash', 'session'))
        self.assertEqual(jobs[0]['id'], 'tg-fl:123')
        self.assertIn(('peer', 'flru_projects_bot'), calls)
        self.assertIn(('history', 10, 100), calls)
        self.assertEqual(calls[-1], ('disconnect',))
        self.assertFalse(calls[0][1]['receive_updates'])


if __name__ == '__main__':
    unittest.main()
