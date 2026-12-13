import unittest
import json
import sqlite3
import main
from telegram_fl import parse_fl_business_message


class TelegramFlTests(unittest.TestCase):
    def message(self):
        return {'from': {'id': 7, 'is_bot': True, 'username': 'flru_projects_bot'},
                'chat': {'id': 7, 'type': 'private'}, 'text': 'Создать Telegram-бота\nБюджет: 15000 руб.',
                'reply_markup': {'inline_keyboard': [[{'text': 'Откликнуться', 'url': 'https://www.fl.ru/projects/123/example.html'}]]}}

    def test_accepts_fl_bot_and_preserves_order(self):
        result = parse_fl_business_message(self.message())
        self.assertEqual(result['id'], 'tg-fl:123')
        self.assertIn('15000', result['description'])

    def test_rejects_other_chat_and_false_domain(self):
        msg = self.message()
        msg['chat']['id'] = 8
        self.assertIsNone(parse_fl_business_message(msg))
        msg = self.message()
        msg['reply_markup']['inline_keyboard'][0][0]['url'] = 'https://fl.ru.evil.example/projects/123/'
        self.assertIsNone(parse_fl_business_message(msg))

    def test_accepts_hidden_text_link(self):
        msg = self.message()
        msg.pop('reply_markup')
        msg['entities'] = [{'type': 'text_link', 'url': 'https://fl.ru/projects/234/task/'}]
        self.assertEqual(parse_fl_business_message(msg)['id'], 'tg-fl:234')

    def test_digest_deduplicates_rss_and_telegram(self):
        db = sqlite3.connect(':memory:')
        db.execute('CREATE TABLE seen (id TEXT, data TEXT, score INTEGER, why TEXT, found_at TEXT)')
        db.execute('CREATE TABLE sent (id TEXT, sent_at TEXT)')
        job = parse_fl_business_message(self.message())
        for identifier in ('tg-fl:123', 'fl:123'):
            db.execute("INSERT INTO seen VALUES (?, ?, 5, '', datetime('now'))", (identifier, json.dumps(job)))
        self.assertEqual(len(main.pick(db)), 1)
        db.execute("INSERT INTO sent VALUES ('fl:123', datetime('now'))")
        self.assertEqual(main.pick(db), [])


if __name__ == '__main__':
    unittest.main()
