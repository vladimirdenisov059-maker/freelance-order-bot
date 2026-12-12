import email.message
import sqlite3
import unittest
from unittest.mock import patch

import main
from mail_orders import mailbox_jobs, message_jobs, project_link


class MailOrderTests(unittest.TestCase):
    def test_extract_real_project_links_only(self):
        msg = email.message.EmailMessage()
        msg['Subject'] = 'Новые проекты'
        msg.set_content('Уведомление')
        msg.add_alternative('<a href="https://kwork.ru/projects/123/view?utm_source=mail">Создать Telegram бота</a>'
                            '<a href="https://evil.example/projects/2/view">Бот</a>'
                            '<a href="https://kwork.ru.evil.example/projects/3/view">Бот</a>'
                            '<a href="https://www.fl.ru/projects/987/test.html">Разработать сайт</a>', subtype='html')
        jobs = list(message_jobs(msg.as_bytes()))
        self.assertEqual([j['source'] for j in jobs], ['Kwork', 'FL.ru'])
        self.assertEqual(jobs[0]['title'], 'Создать Telegram бота')
        self.assertEqual(jobs[0]['url'], 'https://kwork.ru/projects/123/view')
        self.assertIsNone(project_link('https://kwork.ru@evil.example/projects/123/view'))

    def test_mailbox_read_only_and_no_seen_flag(self):
        msg = email.message.EmailMessage()
        msg['Subject'] = 'Новый проект: Telegram бот'
        msg.set_content('https://kwork.ru/projects/123/view')

        class FakeIMAP:
            def __init__(self, *args, **kwargs): self.calls = []
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def login(self, *args): pass
            def select(self, name, readonly=False):
                self.assert_readonly = readonly
                return 'OK', []
            def uid(self, cmd, *args):
                self.calls.append((cmd, args))
                if cmd == 'search': return 'OK', [b'42']
                return 'OK', [(b'metadata', msg.as_bytes())]

        fake = FakeIMAP()
        with patch('mail_orders.imaplib.IMAP4_SSL', return_value=fake):
            jobs = list(mailbox_jobs('address', 'app password'))
        self.assertTrue(fake.assert_readonly)
        self.assertEqual(fake.calls[-1], ('fetch', (b'42', '(BODY.PEEK[])')))
        self.assertEqual(jobs[0]['id'], 'mail-kwork:123')

    def test_kwork_mail_eligible_old_scraped_entries_excluded(self):
        db = sqlite3.connect(':memory:')
        db.execute('CREATE TABLE seen (id TEXT, data TEXT, score INTEGER, why TEXT, found_at TEXT)')
        db.execute('CREATE TABLE sent (id TEXT, sent_at TEXT)')
        job = '{"title":"Telegram bot", "description":"", "source":"Kwork", "url":"https://kwork.ru/projects/123/view"}'
        for key in ('kwork:123', 'mail-kwork:123'):
            db.execute("INSERT INTO seen VALUES (?, ?, 3, '', datetime('now'))", (key, job))
        self.assertEqual([item[3] for item in main.pick(db)], ['mail-kwork:123'])


if __name__ == '__main__':
    unittest.main()
