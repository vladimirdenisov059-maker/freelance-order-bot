import email.message
import json
import sqlite3
import unittest
from unittest.mock import patch

import main
from mail_orders import html_blocks, message_jobs

FL_MAIL = '''<html><head><style>a{color:red}</style><title>FL</title></head><body>
<h2>Заказы для вас за 13 декабря</h2>
<table><tr><td><a href="https://www.fl.ru/projects/111/reklamnaya-illyustratsiya.html?utm_source=mail">Рекламная иллюстрация для каталога</a></td></tr>
<tr><td>Нужна иллюстрация в стиле акварели для обложки каталога. Бюджет: 15 000 ₽</td></tr>
<tr><td><a href="https://www.fl.ru/projects/111/reklamnaya-illyustratsiya.html">Откликнуться</a></td></tr>
<tr><td><a href="https://www.fl.ru/projects/222/obuchenie.html">Провести обучение по работе с нейросетями</a></td></tr>
<tr><td>Обучить сотрудников работе с ChatGPT и автоматизации рутинных задач.</td></tr>
<tr><td><a href="https://www.fl.ru/users/settings">Настроить список специализаций</a> для рассылки. Отписаться от рассылки</td></tr>
</table></body></html>'''


def fl_message():
    msg = email.message.EmailMessage()
    msg['Subject'] = 'Новые заказы на FL.ru'
    msg.set_content('Заказы для вас')
    msg.add_alternative(FL_MAIL, subtype='html')
    return msg.as_bytes()


class MailBlocks(unittest.TestCase):
    def test_description_is_text_under_each_project(self):
        jobs = list(message_jobs(fl_message()))
        self.assertEqual([j['title'] for j in jobs], ['Рекламная иллюстрация для каталога', 'Провести обучение по работе с нейросетями'])
        self.assertIn('акварели', jobs[0]['description'])
        self.assertIn('15 000 ₽', jobs[0]['description'])
        self.assertNotIn('ChatGPT', jobs[0]['description'])
        self.assertIn('ChatGPT', jobs[1]['description'])
        self.assertNotIn('Отписаться', jobs[1]['description'])
        self.assertNotIn('color', jobs[0]['description'])

    def test_generic_button_label_is_not_title(self):
        blocks = html_blocks('<a href="https://www.fl.ru/projects/5/x.html">Откликнуться</a> текст')
        self.assertEqual(blocks[0][1], '')

    def test_descriptions_now_pass_scoring(self):
        jobs = list(message_jobs(fl_message()))
        self.assertIsNotNone(main.score(jobs[1])[0])

    def test_personal_fl_mail_bonus_needs_a_real_skill_match(self):
        illustration = list(message_jobs(fl_message()))[0]
        self.assertIsNotNone(main.score(illustration)[0])
        self.assertIn('заказ для вас', main.score(illustration)[1])
        montage = dict(illustration, title='Монтаж трейлера для игры', description='Смонтировать трейлер 1 минута')
        self.assertIsNone(main.score(montage)[0])
        self.assertIsNone(main.score(dict(illustration, origin=None, description='Иллюстрация к каталогу'))[0])

    def test_saved_title_only_order_is_enriched(self):
        db = sqlite3.connect(':memory:')
        db.execute('CREATE TABLE seen (id TEXT PRIMARY KEY, data TEXT, score INTEGER, why TEXT, found_at TEXT NOT NULL)')
        job = list(message_jobs(fl_message()))[1]
        bare = dict(job, description='')
        db.execute('INSERT INTO seen VALUES (?, ?, NULL, ?, ?)', (job['id'], json.dumps(bare, ensure_ascii=False), 'мало', '2026-12-15'))
        errors, stats = main.collect(db, [('Почта', lambda: [job])])
        self.assertEqual((errors, stats['new'], stats.get('enriched')), ([], 0, 1))
        data, points = db.execute('SELECT data, score FROM seen').fetchone()
        self.assertIn('ChatGPT', json.loads(data)['description'])
        self.assertIsNotNone(points)
        self.assertEqual(db.execute('SELECT found_at FROM seen').fetchone()[0], '2026-12-15')



class MailRetry(unittest.TestCase):
    def test_retry_after_dropped_connection(self):
        import imaplib
        import mail_orders
        calls = []

        def flaky(user, password):
            calls.append(1)
            if len(calls) == 1:
                raise imaplib.IMAP4.abort('socket error: EOF')
            return iter([{'id': 'fl:x'}])
        with patch.object(mail_orders, '_mailbox_jobs_once', side_effect=flaky):
            self.assertEqual(mail_orders.mailbox_jobs('u', 'p', pause=0), [{'id': 'fl:x'}])
        self.assertEqual(len(calls), 2)

    def test_gives_up_after_attempts(self):
        import mail_orders
        with patch.object(mail_orders, '_mailbox_jobs_once', side_effect=OSError('unreachable')):
            with self.assertRaises(OSError):
                mail_orders.mailbox_jobs('u', 'p', attempts=2, pause=0)



class SendImmediately(unittest.TestCase):
    def db(self):
        from datetime import datetime, timedelta, timezone
        db = sqlite3.connect(':memory:')
        db.execute('CREATE TABLE seen (id TEXT PRIMARY KEY, data TEXT, score INTEGER, why TEXT, found_at TEXT NOT NULL)')
        db.execute('CREATE TABLE sent (id TEXT PRIMARY KEY, sent_at TEXT NOT NULL)')
        now = datetime.now(timezone.utc)
        for n in range(7):
            db.execute('INSERT INTO seen VALUES (?, ?, ?, ?, ?)', (f'fl:{n}', json.dumps({'title': str(n)}), 10 - n, 'x', (now - timedelta(minutes=n)).isoformat()))
        db.execute('INSERT INTO seen VALUES (?, ?, ?, ?, ?)', ('fl:old', json.dumps({'title': 'old'}), 99, 'x', (now - timedelta(hours=30)).isoformat()))
        return db, now

    def test_fresh_only_best_first_and_daily_cap(self):
        db, now = self.db()
        self.assertEqual([p[3] for p in main.pick(db)], ['fl:0', 'fl:1', 'fl:2', 'fl:3', 'fl:4'])
        for n in range(3):
            db.execute('INSERT INTO sent VALUES (?, ?)', (f'fl:{n}', now.isoformat()))
        self.assertEqual([p[3] for p in main.pick(db)], ['fl:3', 'fl:4'])

    def test_nothing_after_five_today(self):
        db, now = self.db()
        for n in range(5):
            db.execute('INSERT INTO sent VALUES (?, ?)', (f'fl:{n}', now.isoformat()))
        self.assertEqual(main.pick(db), [])


if __name__ == '__main__':
    unittest.main()
