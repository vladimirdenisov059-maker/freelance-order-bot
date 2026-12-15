import os
import unittest
from unittest.mock import patch

import main as bot

DRAFT = {'facts': ['Сайт из трёх страниц'], 'questions': ['Какой бюджет?'], 'fit': 7, 'spend': 'да', 'need': 'Сайт',
         'risks': 'Объём', 'price': 'уточнить', 'days': 'уточнить', 'case': 'нет', 'reply': 'Нужен сайт из трёх страниц. Какой бюджет?'}
JOB = {'title': 'Сайт', 'description': 'Сайт из трёх страниц', 'url': 'https://www.fl.ru/projects/1/x.html'}


class Quality(unittest.TestCase):
    def run_ai(self, replies):
        with patch.dict(os.environ, {'OPENROUTER_API_KEY': 'test'}), patch.object(bot, 'ai_call', side_effect=replies) as call:
            return bot.ask_ai(JOB), call

    def test_internal_rules_do_not_leak(self):
        for text in ('Мой минимальный бюджет 5000 ₽', 'минимальный отклик начинается с 5000 рублей', 'у меня мало платных откликов',
                     'В профиле нет такого опыта', 'Мой профиль — боты', 'см. кейс 9 в портфолио'):
            with self.assertRaises(ValueError, msg=text):
                self.run_ai([dict(DRAFT, reply=text)])

    def test_ordinary_words_are_not_leaks(self):
        result, _ = self.run_ai([dict(DRAFT, reply='Нужен специалист с профильным опытом? Напишу инструкцию по установке.'), {'problems': []}])
        self.assertIn('профильным', result['reply'])

    def test_clean_draft_passes_check(self):
        result, call = self.run_ai([dict(DRAFT), {'problems': []}])
        self.assertEqual(result['check'], [])
        self.assertEqual(call.call_count, 2)
        self.assertIn(bot.PORTFOLIO_URL, result['reply'])

    def test_critic_problems_cause_one_rewrite(self):
        bad = dict(DRAFT, reply='Сделаю лендинг для вашей кофейни')
        result, call = self.run_ai([bad, {'problems': ['«кофейни» — нет в заказе']}, dict(DRAFT), {'problems': []}])
        self.assertEqual(call.call_count, 4)
        self.assertIn('кофейни', call.call_args_list[2].args[1])
        self.assertEqual(result['check'], [])
        self.assertNotIn('кофейн', result['reply'])

    def test_remaining_problems_are_shown_not_hidden(self):
        result, _ = self.run_ai([dict(DRAFT), {'problems': ['a']}, dict(DRAFT), {'problems': ['b']}])
        self.assertEqual(result['check'], ['b'])
        self.assertIn('⚠️', bot.card_text(1, JOB, result))

    def test_critic_failure_is_flagged(self):
        result, _ = self.run_ai([dict(DRAFT), ValueError('bad json')])
        self.assertTrue(result['check'])

    def test_lists_are_normalised(self):
        result, _ = self.run_ai([dict(DRAFT, facts='один факт', questions=None), {'problems': []}])
        self.assertEqual(result['facts'], ['один факт'])
        self.assertEqual(result['questions'], [])


    def test_fallback_model_on_http_error(self):
        import io, json as j, urllib.error
        ok = j.dumps({'choices': [{'message': {'content': '{"problems": []}'}}]}).encode()
        err = urllib.error.HTTPError(bot.AI_URL, 429, 'rate', {}, io.BytesIO(b'{"error":"rate limited"}'))
        with patch.dict(os.environ, {'OPENROUTER_API_KEY': 'test'}), patch.object(bot, 'fetch', side_effect=[err, ok]) as f:
            self.assertEqual(bot.ai_call('s', 'u'), {'problems': []})
        models = [j.loads(c.kwargs['data'])['model'] for c in f.call_args_list]
        self.assertEqual(models, [bot.AI_MODEL, bot.AI_FALLBACK.split(';')[0]])

    def test_explicit_model_has_no_fallback(self):
        import io, urllib.error
        err = urllib.error.HTTPError(bot.AI_URL, 400, 'bad', {}, io.BytesIO(b'bad'))
        with patch.dict(os.environ, {'OPENROUTER_API_KEY': 'test'}), patch.object(bot, 'fetch', side_effect=[err]):
            with self.assertRaises(urllib.error.HTTPError):
                bot.ai_call('s', 'u', model='x/y:free')


    def test_missing_problems_field_is_not_success(self):  # от Codex
        result, _ = self.run_ai([dict(DRAFT), {}])
        self.assertTrue(result['check'])

    def test_no_approve_button_when_check_has_findings(self):  # от Codex
        self.assertNotIn('a:4', str(bot.card_buttons(4, {'spend': 'да', 'check': ['нет подтверждения']})))
        self.assertIn('a:4', str(bot.card_buttons(4, {'spend': 'да', 'check': []})))


    def test_time_budget_stops_ai_calls(self):
        import time
        bot.AI_DEADLINE[0] = time.monotonic() + 5
        try:
            with patch.dict(os.environ, {'OPENROUTER_API_KEY': 'test'}), patch.object(bot, 'fetch') as f:
                with self.assertRaises(TimeoutError):
                    bot.ai_call('s', 'u')
                f.assert_not_called()
        finally:
            bot.AI_DEADLINE[0] = None



class CardQueue(unittest.TestCase):
    def setUp(self):
        import sqlite3
        self.db = sqlite3.connect(':memory:')
        self.db.execute('CREATE TABLE drafts (key INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, job TEXT, ai TEXT, status TEXT, updated TEXT)')
        bot.enqueue_cards(self.db, [dict(JOB, id='fl:1'), dict(JOB, id='fl:2')])

    def statuses(self):
        return [r[0] for r in self.db.execute('SELECT status FROM drafts ORDER BY key')]

    def run_queue(self, side_effect):
        with patch.object(bot, 'ask_ai_checked', side_effect=side_effect), patch.object(bot, 'tg') as tg, \
             patch.dict(os.environ, {'TELEGRAM_CHAT_ID': '1'}):
            bot.process_queue(self.db)
        return tg

    def test_unavailable_ai_keeps_cards_queued_then_gives_up(self):
        tg = self.run_queue(TimeoutError('slow'))
        self.assertEqual(self.statuses(), ['queued:1', 'queued:0'])
        tg.assert_not_called()
        self.run_queue(TimeoutError('slow'))
        self.assertEqual(self.statuses(), ['queued:2', 'queued:0'])
        tg = self.run_queue([TimeoutError('slow'), TimeoutError('slow')])
        self.assertEqual(self.statuses(), ['new', 'queued:1'])
        self.assertIn('Анализ не удался', tg.call_args.kwargs['text'])

    def test_success_sends_all_cards(self):
        tg = self.run_queue([dict(DRAFT, check=[]), dict(DRAFT, check=[])])
        self.assertEqual(self.statuses(), ['new', 'new'])
        self.assertEqual(tg.call_count, 2)

    def test_bad_answer_waits_for_next_run(self):
        tg = self.run_queue([ValueError('Invalid AI response')])
        self.assertEqual(self.statuses(), ['queued:1', 'queued:0'])
        tg.assert_not_called()

    def test_telegram_failure_keeps_card_queued(self):
        with patch.object(bot, 'ask_ai_checked', return_value=dict(DRAFT, check=[])), \
             patch.object(bot, 'tg', side_effect=RuntimeError('down')), patch.dict(os.environ, {'TELEGRAM_CHAT_ID': '1'}):
            bot.process_queue(self.db)
        self.assertEqual(self.statuses(), ['queued:0', 'queued:0'])

    def test_tg_retries_network_errors(self):
        import urllib.error
        ok = b'{"ok": true, "result": 1}'
        with patch.object(bot, 'fetch', side_effect=[urllib.error.URLError('reset'), ok]) as f, \
             patch.dict(os.environ, {'TELEGRAM_BOT_TOKEN': 't'}), patch('time.sleep'):
            self.assertEqual(bot.tg('sendMessage', text='x'), 1)
        self.assertEqual(f.call_count, 2)

if __name__ == '__main__':
    unittest.main()
