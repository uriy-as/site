#!/usr/bin/env python3
"""Менеджер cron-задач на PythonAnywhere для автопостинга в Telegram.

Режимы:
  check — прочитать ключ с сервера и проверить /api/tg-post (без отправки постов)
  dump  — показать существующие cron-задачи и форму добавления (имена полей)
  add   — создать cron-задачу: Пн/Ср/Пт 06:00 UTC, вызов /api/tg-post

Секреты (PA_PASSWORD, ключ DIAG) в лог не печатаются — только маска.
"""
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


def main():
    login()
    if MODE == 'check':
        key = get_key()
        ok = check_tg(key)
        print('RESULT:', 'OK' if ok else 'FAILED')
        sys.exit(0 if ok else 1)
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
    print('unknown mode:', MODE)
    sys.exit(2)


if __name__ == '__main__':
    main()
