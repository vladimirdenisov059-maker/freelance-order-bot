"""Interactive setup; run by the account owner only after reviewing access.

This creates a Telegram login session with account-wide privileges and stores
it in GitHub Actions secrets. Do not run for someone else's account. No login
code, password, or session value is printed or saved to a file.
"""
import getpass
import subprocess

from telethon import TelegramClient
from telethon.sessions import StringSession

REPO = 'vladimirdenisov059-maker/freelance-order-bot'


def save_secret(name, value):
    subprocess.run(['gh', 'secret', 'set', name, '--repo', REPO],
                   input=value.encode(), stdout=subprocess.DEVNULL, check=True)


def main():
    print('Telegram предоставит созданной сессии доступ ко всему аккаунту.')
    print('Код бота запрашивает только сообщения @flru_projects_bot, но сам ключ шире.')
    if input('Для продолжения введите YES: ').strip() != 'YES':
        print('Отменено.')
        return
    api_id = input('Telegram API ID: ').strip()
    if not api_id.isdecimal():
        raise SystemExit('Некорректный API ID')
    api_hash = getpass.getpass('Telegram API hash (не отображается): ').strip()
    phone = input('Номер телефона Telegram: ').strip()
    client = TelegramClient(StringSession(), int(api_id), api_hash, receive_updates=False)
    try:
        client.start(phone=phone,
                     code_callback=lambda: getpass.getpass('Код входа Telegram (не отображается): '),
                     password=lambda: getpass.getpass('Пароль двухэтапной проверки, если включена: '))
        session = client.session.save()
        save_secret('TG_USER_API_ID', api_id)
        save_secret('TG_USER_API_HASH', api_hash)
        save_secret('TG_USER_SESSION', session)
        print('Секреты сохранены в GitHub. Автоматический источник пока не включён.')
    finally:
        client.disconnect()


if __name__ == '__main__':
    main()
