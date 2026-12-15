import unittest
from mail_orders import project_link, message_jobs


class KworkEmailLinks(unittest.TestCase):
    def test_project_id_from_offer_link(self):
        self.assertEqual(project_link('https://kwork.ru/new_offer?project=12345&utm_source=mail'),
                         ('mail-kwork:12345', 'Kwork', 'https://kwork.ru/projects/12345/view'))

    def test_untrusted_or_ambiguous_links_are_rejected(self):
        for url in ('https://evil.example/new_offer?project=12345',
                    'https://kwork.ru/new_offer?project=1&project=2',
                    'https://kwork.ru/new_offer?project=abc'):
            self.assertIsNone(project_link(url), url)

    def test_html_digest_extracts_order(self):
        raw = ('Subject: Projects\nContent-Type: text/html; charset=utf-8\n\n'
               '<a href="https://kwork.ru/new_offer?project=12345">Создать бота</a>'
               '<p>Нужно разработать Telegram-бота</p>').encode()
        jobs = list(message_jobs(raw))
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]['id'], 'mail-kwork:12345')
        self.assertIn('бот', jobs[0]['title'])
        self.assertEqual(jobs[0]['description'], '')

    def test_following_card_text_is_not_previous_description(self):
        raw = ('Subject: Projects\nContent-Type: text/html; charset=utf-8\n\n'
               '<a href="https://kwork.ru/new_offer?project=1">Первый заказ</a>'
               '<p>Категория и бюджет следующего заказа 6500 рублей</p>'
               '<a href="https://kwork.ru/new_offer?project=2">Второй заказ</a>').encode()
        jobs = list(message_jobs(raw))
        self.assertEqual([j['description'] for j in jobs], ['', ''])


if __name__ == '__main__':
    unittest.main()
