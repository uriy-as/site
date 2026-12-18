#!/usr/bin/env python3
"""Менеджер cron-задач на PythonAnywhere для автопостинга в Telegram.

Режимы:
  check  — прочитать ключ с сервера и проверить /api/tg-post (без отправки постов)
  dump   — показать существующие cron-задачи и форму добавления (имена полей)
  add    — создать cron-задачу: Пн/Ср/Пт 06:00 UTC, вызов /api/tg-post
  leads  — показать последние заявки с сайта (leads.json с датами/контактами)

Секреты (PA_PASSWORD, ключ DIAG) в лог не печатаются — только маска.
"""
import json
import os
import re
import sys

import requests

BASE = 'https://www.pythonanywhere.com'
USER = os.environ.get('PA_USERNAME', '').strip()
PASSWORD = os.environ.get('PA_PASSWORD', '').strip()
KEY_FILE = '/home/Astap/mysite/.diag_key'
TG_URL = 'https://astap.pythonanywhere.com/api/tg-post'

MODE = sys.argv[1] if len(sys.argv) > 1 else 'check'

# Расписание: 06:00 UTC = 08:00 Kyiv, Пн/Ср/Пт (1,3,5)
CRON = {'minute': '0', 'hour': '6', 'day-of-month': '*',
        'month': '*', 'day-of-week': '1,3,5'}

if not USER or not PASSWORD:
    print('ERROR: PA_USERNAME / PA_PASSWORD env vars are required')
    sys.exit(1)

s = requests.Session()
s.headers['User-Agent'] = 'pa-cron-manager (auto)'


def mask(v):
    if not v:
        return '(empty)'
    return v[:4] + '...' + v[-3:] + f' (len={len(v)})'


def csrf_from(html):
    m = re.search(r'Anywhere\.csrfToken\s*=\s*["\']([^"\']+)["\']', html)
    return m.group(1) if m else None


def login():
    r = s.get(f'{BASE}/login/', timeout=30)
    r.raise_for_status()
    csrf = csrf_from(r.text)
    if not csrf:
        print('ERROR: no CSRF on login page')
        sys.exit(1)
    r = s.post(f'{BASE}/login/', data={
        'csrfmiddlewaretoken': csrf,
        'auth-username': USER,
        'auth-password': PASSWORD,
        'login_view-current_step': 'auth',
    }, headers={'Referer': f'{BASE}/login/'}, timeout=30)
    if USER not in r.url:
        print(f'ERROR: login failed (redirected to {r.url})')
        sys.exit(1)
    print('login: OK')


def api_get_file(path):
    url = f'{BASE}/api/v0/user/{USER}/files/path{path}'
    r = s.get(url, headers={'Referer': f'{BASE}/user/{USER}/webapps/'}, timeout=30)
    if r.status_code != 200:
        return None, f'HTTP {r.status_code}'
    return r.text.strip(), 'ok'


def get_key():
    key, detail = api_get_file(KEY_FILE)
    if not key:
        print(f'ERROR: cannot read key file {KEY_FILE}: {detail}')
        sys.exit(1)
    print(f'key file: read OK, key={mask(key)}')
    return key


def check_tg(key):
    r = requests.get(TG_URL, params={'key': key, 'dry': '1'}, timeout=45,
                     headers={'User-Agent': 'pa-cron-manager (auto)'})
    print(f'tg-post dry check: HTTP {r.status_code}')
    try:
        d = r.json()
    except Exception:
        print('  body:', r.text[:200])
        return False
    print('  ok=', d.get('ok'), 'skipped=', d.get('skipped'), 'error=', d.get('error'))
    print('  title=', (d.get('title') or '')[:60])
    return bool(d.get('ok') or d.get('skipped') in ('already_today', 'day'))


CRON_PATHS = ['/tasks_tab/', '/cron/', '/tasks/', '/cronjobs/', '/scheduled_tasks/']


def cron_page():
    last = None
    for path in CRON_PATHS:
        url = f'{BASE}/user/{USER}{path}'
        r = s.get(url, timeout=30)
        print(f'  GET {path} -> HTTP {r.status_code}')
        if r.status_code == 200:
            return r.text, csrf_from(r.text) or s.cookies.get('csrftoken', ''), path
        last = r
    print('ERROR: no cron page found among', CRON_PATHS)
    sys.exit(1)


def dump(html):
    # существующие задачи
    jobs = re.findall(r'cron/(\d+)[^>]*>\s*([^<]{0,60})', html)
    print('existing jobs (id, label):', jobs[:10] or 'none found')
    # имена полей формы
    inputs = re.findall(r'<(?:input|select|textarea)[^>]*name="([^"]+)"[^>]*>', html)
    print('form field names:', sorted(set(inputs)))
    # расписание рядом с command (крупный кусок вокруг command)
    m = re.search(r'<input[^>]*name="command"[^>]*>', html)
    print('command input:', m.group(0)[:200] if m else 'not found')


def add(key):
    html, csrf, path = cron_page()
    if not csrf:
        print('ERROR: no CSRF on cron page')
        sys.exit(1)
    command = (f'curl -s -H "X-TG-Post-Key: {key}" '
               f'"{TG_URL}" >> /home/{USER}/logs/tg_cron.log 2>&1')
    data = {
        'csrfmiddlewaretoken': csrf,
        'command': command,
        'minute': CRON['minute'],
        'hour': CRON['hour'],
        'day-of-month': CRON['day-of-month'],
        'month': CRON['month'],
        'day-of-week': CRON['day-of-week'],
    }
    print('POSTing cron job (command masked):',
          command.replace(key, mask(key))[:120])
    r = s.post(f'{BASE}/user/{USER}{path}', data=data,
               headers={'Referer': f'{BASE}/user/{USER}{path}'}, timeout=30)
    print(f'POST HTTP {r.status_code} -> {r.url}')
    # verify
    html2, _, _ = cron_page()
    found = 'tg-post' in html2
    print('verify: job with tg-post in cron page:', 'FOUND' if found else 'NOT FOUND')
    if not found:
        # показать ошибки формы
        errs = re.findall(r'class="[^"]*errorlist[^"]*"[^>]*>([\s\S]{0,200})?', html2)
        for e in errs[:3]:
            print('  form error:', re.sub(r'<[^>]+>', '', e or '').strip()[:150])
        sys.exit(1)
    print('DONE: cron job created')


def notify_url(key):
    """Отправить URL для внешнего cron в Telegram админа (ключи в лог не пишутся)."""
    token = os.environ.get('TELEGRAM_TOKEN', '').strip()
    chat = os.environ.get('TG_ADMIN_CHAT', '1994948658').strip()
    if not token:
        print('ERROR: TELEGRAM_TOKEN env not set')
        sys.exit(1)
    url = f'{TG_URL}?key={key}'
    text = (
        '⏰ <b>URL для внешнего cron (автопостинг vc/Telegram)</b>\n\n'
        f'<code>{url}</code>\n\n'
        'Как настроить (cron-job.org):\n'
        '1. Регистрация → Create cron job\n'
        '2. URL: вставить строку выше целиком\n'
        '3. Method: GET\n'
        '4. Cron: 0 6 * * 1,3,5  (Пн/Ср/Пт, 06:00 UTC = 08:00 Киев)\n'
        '5. Test now → в ответе должно быть "skipped": "already_today" (это норма)\n\n'
        'Сервер сам выберет пост, сам отправит в @webstudio_chanel и закоммитит. '
        'ПК и GitHub для этого не нужны.'
    )
    r = requests.post(f'https://api.telegram.org/bot{token}/sendMessage',
                      json={'chat_id': chat, 'text': text, 'parse_mode': 'HTML',
                            'disable_web_page_preview': True},
                      timeout=30)
    ok = r.json().get('ok')
    print('telegram notify:', 'OK' if ok else f'FAILED {r.text[:200]}')
    print('key used:', mask(key), '| url sent, not printed')
    sys.exit(0 if ok else 1)


def leads():
    """Показать последние заявки с сайта (leads.json: даты, контакты, текст)."""
    raw, detail = api_get_file('/home/Astap/mysite/leads.json')
    if raw is None:
        print(f'ERROR: cannot read leads.json: {detail}')
        sys.exit(1)
    try:
        data = json.loads(raw)
    except Exception as e:
        print('ERROR: invalid JSON in leads.json:', e)
        sys.exit(1)
    if not isinstance(data, list):
        print('ERROR: leads.json is not a list')
        sys.exit(1)
    n = int(os.environ.get('LEADS_N', '10'))
    print(f'total leads: {len(data)}; showing last {min(n, len(data))}')
    for l in reversed(data[-n:]):
        date = (l.get('date') or '?')[:16].replace('T', ' ') + ' UTC'
        name = l.get('name') or '(без имени)'
        contact = ' '.join(x for x in [l.get('phone', ''), l.get('email', '')] if x)
        msg = re.sub(r'\s+', ' ', l.get('message', '') or '')[:300]
        print('---')
        print(f'  {date} | {name} | {contact or "(нет контакта)"}')
        print(f'  page={l.get("page", "?")} source={l.get("source", "?")} ip={l.get("ip", "")}')
        print(f'  msg: {msg}')
    print('DONE')


def main():
    login()
    if MODE == 'check':
        key = get_key()
        ok = check_tg(key)
        print('RESULT:', 'OK' if ok else 'FAILED')
        sys.exit(0 if ok else 1)
    if MODE == 'notify':
        key = get_key()
        notify_url(key)
        return
    if MODE == 'leads':
        leads()
        return
    if MODE == 'dump':
        # сначала — меню личного кабинета, чтобы найти реальный путь cron
        r = s.get(f'{BASE}/user/{USER}/', timeout=30)
        print('dashboard HTTP', r.status_code)
        links = sorted(set(re.findall(rf'/user/{USER}/[a-z_\-]+/', r.text)))
        print('sections:', links)
        html, csrf, path = cron_page()
        print('page path:', path)
        print('csrf:', mask(csrf))
        dump(html)
        # что реально на странице
        text = re.sub(r'<script[\s\S]*?</script>', ' ', html)
        text = re.sub(r'<[^>]+>', ' ', text)
        text = re.sub(r'\s+', ' ', text)
        print('PAGE TEXT:', text[:1500])
        forms = re.findall(r'<form[^>]*action="([^"]*)"[^>]*>', html)
        print('forms actions:', forms)
        page_links = sorted(set(re.findall(rf'/user/{USER}/[a-z_\-]+/[a-z_\-]*/', html)))
        print('page sublinks:', page_links)
        return
    if MODE == 'add':
        key = get_key()
        if not check_tg(key):
            print('ABORT: endpoint check failed, not creating job')
            sys.exit(1)
        add(key)
        return
    if MODE == 'reload':
        r1 = s.get(f'{BASE}/user/{USER}/webapps/', timeout=30)
        names = sorted(set(re.findall(rf'/user/{USER}/webapps/([^/"\'>\s]+)/', r1.text)))
        print('webapp names found:', names)
        m = re.search(r'Anywhere\.csrfToken\s*=\s*["\']([^"\']+)', r1.text)
        page_csrf = m.group(1) if m else s.cookies.get('csrftoken', '')
        print('page csrf len:', len(page_csrf))
        if not names:
            print('ERROR: no webapp found on page')
            sys.exit(1)
        name = names[0]
        url = f'{BASE}/user/{USER}/webapps/{name}/reload'
        hdr = {'Referer': f'{BASE}/user/{USER}/webapps/', 'X-CSRFToken': page_csrf}
        # Попытка 1: form-field + заголовок
        r = s.post(url, data={'csrfmiddlewaretoken': page_csrf}, headers=hdr, timeout=120)
        print('try1:', r.status_code, '->', r.url[:130])
        if '/login' not in r.url:
            print('RELOAD DONE try1')
            return
        # Попытка 2: повторный вход с next=reload и повтор POST
        print('bounced to login -> re-login with next')
        nxt = url
        lg = s.get(f'{BASE}/login/?next={nxt}', timeout=30)
        m2 = re.search(r'Anywhere\.csrfToken\s*=\s*["\']([^"\']+)', lg.text)
        lgcsrf = m2.group(1) if m2 else s.cookies.get('csrftoken', '')
        r = s.post(f'{BASE}/login/?next={nxt}', data={
            'csrfmiddlewaretoken': lgcsrf,
            'auth-username': USER,
            'auth-password': PASSWORD,
            'login_view-current_step': 'auth',
        }, headers={'Referer': lg.url}, timeout=30)
        print('relogin:', r.status_code, '->', r.url[:130])
        # свежая страница + csrf + POST
        r2 = s.get(url if '/login' not in r.url else r.url, timeout=30)
        m3 = re.search(r'Anywhere\.csrfToken\s*=\s*["\']([^"\']+)', r2.text)
        csrf3 = m3.group(1) if m3 else s.cookies.get('csrftoken', '')
        r3 = s.post(url, data={'csrfmiddlewaretoken': csrf3},
                    headers={'Referer': url, 'X-CSRFToken': csrf3}, timeout=120)
        print('try2:', r3.status_code, '->', r3.url[:130])
        body = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', r3.text))
        print('body:', body[:300])
        return
    if MODE == 'webapp':
        r = s.get(f'{BASE}/user/{USER}/webapps/', timeout=30)
        print('webapps HTTP', r.status_code)
        for m in sorted(set(re.findall(r'/[^"\'<>\s]+\.py', r.text))):
            print('FILE:', m)
        text = re.sub(r'<script[\s\S]*?</script>', ' ', r.text)
        text = re.sub(r'<[^>]+>', ' ', text)
        text = re.sub(r'\s+', ' ', text)
        print('PAGE:', text[:3000])
        return
    if MODE == 'read':
        path = (sys.argv[2] if len(sys.argv) > 2 else '').strip()
        if not path:
            print('read mode requires a path argument')
            sys.exit(2)
        content, detail = api_get_file(path)
        if content is None:
            print(f'read {path}: ERROR {detail}')
            sys.exit(1)
        print(f'read {path}: OK ({len(content)} chars)')
        print(content[:5000])
        return
    print('unknown mode:', MODE)
    sys.exit(2)


if __name__ == '__main__':
    main()
