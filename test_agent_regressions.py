import importlib.util
import json
import os
import sqlite3
from pathlib import Path
import unittest
from unittest.mock import patch

import main as candidate


class Checks(unittest.TestCase):
    def test_prices(self):
        for value in ('3000–5000 ₽', 'от 4 000 руб.', '3–5 тыс. рублей'):
            self.assertTrue(candidate.price_below_minimum(value), value)
        for value in ('5000–8000 ₽', 'Срок 3 дня', 'проект 1234', 'цена уточняется'):
            self.assertFalse(candidate.price_below_minimum(value), value)

    def ask(self, **changes):
        result = {'fit': 7, 'spend': 'да', 'need': 'Дизайн', 'risks': 'Уточнить',
                  'price': '5000 ₽', 'days': 'уточнить', 'case': 'нет', 'reply': 'Готов обсудить'}
        result.update(changes)
        raw = json.dumps({'choices': [{'message': {'content': json.dumps(result, ensure_ascii=False)}}]}).encode()
        with patch.dict(os.environ, {'OPENROUTER_API_KEY': 'test'}), patch.object(candidate, 'fetch', return_value=raw):
            return candidate.ask_ai({'title': 'Книга', 'description': 'Макет', 'url': 'https://example.com'})

    def test_contradiction(self):
        with self.assertRaises(ValueError):
            self.ask(reply='Отклик не рекомендуется')

    def test_reply_price(self):
        with self.assertRaises(ValueError):
            self.ask(reply='Цена 3000–5000 ₽')

    def test_numeric_price_without_currency(self):
        with self.assertRaises(ValueError):
            self.ask(price='3000–5000')

    def test_claude_local_model_is_not_offered(self):
        with self.assertRaises(ValueError):
            self.ask(reply='Подключим Claude как локальную модель')

    def test_valid(self):
        self.assertIn('disk.yandex.ru', self.ask()['reply'])

    def test_draft_remains_available_when_not_recommended(self):
        result = self.ask(spend='нет', reply='Могу предложить эскиз. Уточните формат?')
        self.assertEqual(result['spend'], 'нет')
        self.assertIn('Могу предложить эскиз', result['reply'])

    def test_retry_after_contradictory_response(self):
        db = sqlite3.connect(':memory:')
        db.execute('CREATE TABLE drafts (key INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, job TEXT, ai TEXT, status TEXT, updated TEXT)')
        job = {'id': 'fl:1', 'title': 'Книга', 'description': 'Макет', 'url': 'https://example.com'}
        invalid = ValueError('Invalid AI response')
        invalid.__cause__ = ValueError('contradictory recommendation')
        with patch.object(candidate, 'ask_ai', side_effect=[invalid, {'spend': 'да'}]) as ask, \
             patch.object(candidate, 'tg'), patch.object(candidate, 'card_text', return_value='test'), \
             patch.dict(os.environ, {'TELEGRAM_CHAT_ID': '123'}):
            candidate.analyse_and_send(db, job, test=True)
        self.assertEqual(ask.call_count, 2)
        self.assertIn('настоящий текст отклика', ask.call_args.args[1])


if __name__ == '__main__':
    unittest.main()
