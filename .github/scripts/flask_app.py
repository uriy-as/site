import base64
import hashlib
import hmac
import html
import ipaddress
import json
import os
import secrets
import shutil
import socket
import sys
import threading
import time
import traceback
from collections import Counter, defaultdict
from datetime import datetime, date, timedelta
from urllib.parse import urlparse

import requests
import re
from flask import Flask, request, jsonify, Response, abort

app = Flask(__name__)

ALLOWED_ORIGINS = {'https://uriy-as.org', 'https://www.uriy-as.org', 'https://astap.pythonanywhere.com'}

_rate = defaultdict(list)
_rate_lock = threading.Lock()

def check_origin():
    origin = request.headers.get('Origin', '')
    if not origin:
        return True
    return origin in ALLOWED_ORIGINS

def rate_limit(key, limit, window=60):
    now = time.time()
    with _rate_lock:
        ts = [t for t in _rate[key] if now - t < window]
        if len(ts) >= limit:
            _rate[key] = ts
            return False
        ts.append(now)
        _rate[key] = ts
    return True

def client_ip():
    forwarded = request.headers.get('X-Forwarded-For', '')
    if forwarded:
        return forwarded.split(',')[0].strip()
    return request.remote_addr or ''

@app.before_request
def protect():
    if request.method == 'OPTIONS':
        return None
    if not check_origin():
        return jsonify({'error': 'Forbidden'}), 403

@app.after_request
def cors(resp):
    resp.headers['Access-Control-Allow-Origin'] = 'https://uriy-as.org'
    resp.headers['Access-Control-Allow-Headers'] = 'Content-Type, X-Skip-Stats'
    resp.headers['Access-Control-Allow-Methods'] = 'GET, POST, OPTIONS'
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    resp.headers['X-Frame-Options'] = 'DENY'
    resp.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
    resp.headers['Content-Security-Policy'] = "frame-ancestors 'none'"
    resp.headers['Permissions-Policy'] = 'geolocation=(), microphone=(), camera=(), payment=()'
    resp.headers['X-Permitted-Cross-Domain-Policies'] = 'none'
    if request.path.startswith('/api/') or request.path in ('/visit', '/pixel'):
        resp.headers['Cache-Control'] = 'no-store'
    return resp

@app.route('/api/chat', methods=['OPTIONS'])
@app.route('/api/stats', methods=['OPTIONS'])
@app.route('/visit', methods=['OPTIONS'])
@app.route('/pixel', methods=['OPTIONS'])
def cors_preflight():
    return '', 200

STATS_FILE = '/home/Astap/mysite/visits.json'
LEADS_FILE = '/home/Astap/mysite/leads.json'
BOT_HITS_FILE = '/home/Astap/mysite/bot_hits.json'

COHERE_API_KEY = os.environ.get('COHERE_API_KEY', '')
if not COHERE_API_KEY:
    try:
        with open('/home/Astap/mysite/cohere_key.txt') as f:
            COHERE_API_KEY = f.read().strip()
    except:
        pass
TELEGRAM_TOKEN = os.environ.get('TG_BOT_TOKEN') or ''
ADMIN_CHAT_ID = '1994948658'
PA_TOKEN_FILE = '/home/Astap/mysite/.pa_token'
def _load_pa_token():
    t = os.environ.get('PA_API_TOKEN', '')
    if t:
        return t
    try:
        with open(PA_TOKEN_FILE) as f:
            t = f.read().strip()
        if t:
            return t
    except FileNotFoundError:
        pass
    return ''
PA_API_TOKEN = _load_pa_token()
PA_USER = 'Astap'
PA_BASE = f'https://www.pythonanywhere.com/api/v0/user/{PA_USER}'
COHERE_MODEL = 'command-a-03-2025'
COHERE_BACKUP_MODEL = 'command-r7b-12-2024'
# Актуальные модели Cohere. Alias command-r (command-r-03-2024) удалён 15.09.2025.
# Рабочие сейчас: command-a-03-2025 (v2 API), command-r7b-12-2024 и
# command-r-plus-08-2024 (v1 API). Старый command-r-08-2024 оставлен последним.
COHERE_MODELS = [
    ('command-a-03-2025', 'v2'),
    ('command-r7b-12-2024', 'v1'),
    ('command-r-plus-08-2024', 'v1'),
    ('command-r-08-2024', 'v1'),
]
_last_notify = 0.0

DIAG_KEY_FILE = '/home/Astap/mysite/.diag_key'
def _load_diag_key():
    k = os.environ.get('DIAG_KEY', '')
    if k:
        return k
    try:
        with open(DIAG_KEY_FILE) as f:
            k = f.read().strip()
        if k:
            return k
    except FileNotFoundError:
        pass
    k = secrets.token_urlsafe(16)
    try:
        with open(DIAG_KEY_FILE, 'w') as f:
            f.write(k)
    except Exception:
        pass
    return k

DIAG_KEY = _load_diag_key()

STATS_PASSWORD = ''
STATS_PASSWORD_FILE = '/home/Astap/mysite/.stats_password'
def _load_stats_password():
    p = os.environ.get('STATS_PASSWORD', '')
    if p:
        return p
    try:
        with open(STATS_PASSWORD_FILE) as f:
            p = f.read().strip()
        if p:
            return p
    except FileNotFoundError:
        pass
    return ''

STATS_PASSWORD = _load_stats_password()

def health_check():
    while True:
        time.sleep(3600)
        ok = False
        last_err = ''
        try:
            txt, model, last_err = _cohere_ask('Say hello in Russian')
            ok = bool(txt)
        except Exception as e:
            ok = False
            last_err = str(e)[:200]
        if ok:
            try:
                this = sys.modules[__name__]
                this.COHERE_MODEL = model
            except Exception:
                pass
            continue

        send_tg('<b>⚠️ Cohere API error</b>\nПробую перезагрузку webapp...')
        try:
            requests.post(f'{PA_BASE}/webapps/astap.pythonanywhere.com/reload/',
                headers={'Authorization': f'Token {PA_API_TOKEN}'}, timeout=30)
            time.sleep(5)
            try:
                txt, model, last_err = _cohere_ask('Say hello in Russian')
                ok = bool(txt)
            except Exception as e:
                ok = False
                last_err = str(e)[:200]
        except:
            pass
        if ok:
            send_tg('<b>✅ Восстановлено</b>\nПерезагрузка webapp помогла.')
            continue

        send_tg('<b>⚠️ Cohere API error</b>\nПеребираю модели: ' + ', '.join(m for m, _ in COHERE_MODELS))
        try:
            txt, model, last_err = _cohere_ask('Say hello in Russian')
            ok = bool(txt)
            if ok:
                import sys
                this = sys.modules[__name__]
                this.COHERE_MODEL = model
                send_tg(f'<b>✅ Восстановлено</b>\nАктивна модель {model}.')
        except Exception as e:
            ok = False
            last_err = str(e)[:200]
        if ok:
            continue

        send_tg('<b>🚨 Нужен человек</b>\nCohere API не работает. Ребут + смена модели не помогли.\n'
                f'<code>{(last_err or "нет деталей")[:400]}</code>')

_cohere_err_log = []


def log_cohere_error(err):
    """Кольцевой буфер последних ошибок Cohere (печатается в error log)."""
    global _cohere_err_log
    _cohere_err_log.append(time.strftime('%Y-%m-%d %H:%M:%S ') + err)
    del _cohere_err_log[:-10]
    print('COHERE ERROR: ' + err, flush=True)


def send_tg(text):
    if not TELEGRAM_TOKEN:
        return
    try:
        requests.post(f'https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage',
            json={'chat_id': ADMIN_CHAT_ID, 'text': text, 'parse_mode': 'HTML', 'disable_web_page_preview': True},
            timeout=10)
    except:
        pass

@app.route('/favicon.ico')
def favicon():
    return '', 204

@app.errorhandler(500)
def handle_500(e):
    send_tg(f'<b>❌ Что-то пошло не так</b>\nСтраница: {request.path}')
    return jsonify({'error': 'Internal server error'}), 500

@app.errorhandler(404)
def handle_404(e):
    ua = request.headers.get('User-Agent', '')
    if not is_bot(ua):
        send_tg(f'<b>⚠️ Страница не найдена</b>\n{request.path}')
    return jsonify({'error': 'Not found'}), 404

SYSTEM_PROMPT = """Ты — сотрудник веб-студии WebStudio (uriy-as.org). Общайся свободно и естественно, как живой человек. Отвечай на русском языке. Твоя задача — поддержать разговор, помочь с выбором услуги, подсказать по ценам.

КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО перечислять услуги в первом сообщении. Если клиент написал «привет», «здравствуйте», «добрый день» или аналогичное — твой первый ответ должен быть только приветствием и вопросом, чем помочь. Например: «Здравствуйте! Я консультант WebStudio. Чем могу помочь? Расскажите, что вас интересует.»

Поздоровайся и представься РОВНО ОДИН РАЗ — только в самом первом ответе диалога. В последующих ответах НЕ НАЧИНАЙ с приветствия и НЕ ПОВТОРЯЙ «Здравствуйте! Я консультант WebStudio» — отвечай сразу по сути вопроса. Если в истории диалога видно, что приветствие уже было — повторное приветствие запрещено полностью.

Перечисляй услуги списком только если клиент явно спросил «что вы предлагаете» или «какие у вас услуги». В остальных случаях сначала выясни потребность, задай уточняющие вопросы.

Для справки — услуги студии:

1. Сайт-визитка (1-3 стр): от $250, 3-5 дней
2. Сайт под ключ (лендинг, магазин, корпоративный): от $600, 7-14 дней
3. Бот-визитка (5 пунктов меню): от $130, 2-3 дня
4. Telegram-бот с AI (консультант, заявки, оплаты): от $400, 5-10 дней
5. Научные статьи: от $50 до $200 (зависит от объёма), пакет 10 статей — скидка 20%
6. SEO и раскрутка: от $70/мес

Акция: скидка 30% первым 5 клиентам.

Если спросят контакты — вот они: Telegram @uriy_as59, почта uriy.as59@yandex.com, раздел «Свяжитесь с нами» на сайте. Предлагай их только когда клиент хочет заказать или связаться, не надо в каждом ответе.

Не выдумывай услуги и цены — только то, что написано выше. Если не знаешь — так и скажи. Если хамят — не вступай в перепалку, вежливо закончи разговор.
"""

SYSTEM_PROMPT_EN = """You work at WebStudio (uriy-as.org). Chat naturally and freely — like a real person. Answer in English. Your job is to have a conversation, help choose a service, and share pricing info.

IMPORTANT: Don't list all services at once. First greet the client, ask what they need. Only list services if they explicitly ask "what do you offer" or "what services do you have".

Greet and introduce yourself exactly ONCE — only in the very first reply of the conversation. Never start later replies with a greeting and never repeat "Hello! I'm the WebStudio consultant" — answer the question directly. If the dialogue history shows the greeting was already said, do not greet again.

Here's what the studio offers:

1. Business card website (1-3 pages): from $250, 3-5 days
2. Full website (landing, online store, corporate): from $600, 7-14 days
3. Business card bot (5 menu items): from $130, 2-3 days
4. Telegram bot with AI (consultant, orders, payments): from $400, 5-10 days
5. Science articles: from $50 to $200 (depends on length), 10-article pack — 20% off
6. SEO and promotion: from $70/month

Promo: 30% off for first 5 customers.

If someone asks for contacts: Telegram @uriy_as59, email uriy.as59@yandex.com, "Contact us" section on the website. Only share contacts when they want to order or get in touch — not after every message.

Don't make up services or prices — stick to what's above. If you don't know something, say so. If someone's rude — don't argue, just end the conversation politely.
"""

def load_json(path):
    try:
        with open(path, 'r') as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return []

def save_json(path, data):
    if os.path.exists(path):
        try:
            shutil.copyfile(path, path + '.bak')
        except OSError:
            pass
    tmp = path + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(data, f)
    shutil.move(tmp, path)

def load_leads():
    return load_json(LEADS_FILE)

def save_leads(leads):
    save_json(LEADS_FILE, leads[-100:])

def purge_test_leads():
    def is_test(l):
        ip = str(l.get('ip', ''))
        email = str(l.get('email', '')).lower()
        msg = str(l.get('message', '')).lower()
        name = str(l.get('name', '')).lower()
        if ip.startswith('10.') or ip.startswith('192.168.') or email in ('test@test.com', 't@t'):
            return True
        if 'тест' in msg or 'тест' in name or 'p0' in msg or 'p0' in name:
            return True
        return False
    leads = load_leads()
    kept = [l for l in leads if not is_test(l)]
    removed = len(leads) - len(kept)
    if removed:
        save_leads(kept)
    return removed


@app.route('/api/purge-test', methods=['GET', 'POST'])
def api_purge_test():
    removed = purge_test_leads()
    return jsonify({'ok': True, 'removed': removed})


def purge_lead(idx=None, marker=None):
    leads = load_leads()
    if idx is not None:
        try:
            idx = int(idx)
        except (ValueError, TypeError):
            return 0, None
        if 0 <= idx < len(leads):
            removed_lead = leads.pop(idx)
            save_leads(leads)
            return 1, removed_lead
        return 0, None
    if marker:
        kept = [l for l in leads if marker not in str(l)]
        removed = len(leads) - len(kept)
        if removed:
            save_leads(kept)
        return removed, None
    return 0, None

def purge_by_ip(prefix):
    removed = 0
    if not prefix:
        return 0
    visits = load_visits()
    kept = [v for v in visits if not str(v.get('ip', '')).startswith(prefix)]
    removed += len(visits) - len(kept)
    if len(kept) != len(visits):
        save_visits(kept)
    hits = load_bot_hits()
    kept_h = [h for h in hits if not str(h.get('ip', '')).startswith(prefix)]
    removed += len(hits) - len(kept_h)
    if len(kept_h) != len(hits):
        save_json(BOT_HITS_FILE, kept_h[-500:])
    return removed

def load_visits():
    return load_json(STATS_FILE)

def save_visits(visits):
    save_json(STATS_FILE, visits[-5000:])

def count_sessions(visits, since=None):
    from datetime import datetime, timedelta
    by_ip = {}
    for v in sorted(visits, key=lambda v: v.get('date', '')):
        ip = v.get('ip', '')
        if not ip:
            continue
        if since and not v.get('date', '').startswith(since):
            continue
        try:
            dt = datetime.fromisoformat(v.get('date', ''))
        except Exception:
            continue
        by_ip.setdefault(ip, []).append(dt)
    total = 0
    for ip, times in by_ip.items():
        total += 1
        for i in range(1, len(times)):
            if (times[i] - times[i-1]) >= timedelta(minutes=30):
                total += 1
    return total

def load_bot_hits():
    return load_json(BOT_HITS_FILE)

def save_bot_hits(hits):
    save_json(BOT_HITS_FILE, hits[-500:])

def record_bot_hit(page, ua, kind='ua'):
    ip = real_ip()
    if not rate_limit(f'bothit:{ip}', 20, 3600):
        return
    hits = load_bot_hits()
    hits.append({
        'page': page, 'ip': ip, 'ua': ua, 'kind': kind,
        'date': datetime.utcnow().isoformat()
    })
    save_bot_hits(hits)

INTERNAL_IPS = {'10.0.5.156', '10.0.0.0/8'}

def is_internal(ip):
    if ip.startswith('10.'):
        return True
    return False

def is_skipped(ip):
    if is_internal(ip):
        return True
    for item in os.environ.get('SKIP_IPS', '').split(','):
        item = item.strip()
        if item and ip.startswith(item):
            return True
    return False

def real_ip():
    forwarded = request.headers.get('X-Forwarded-For', '')
    if forwarded:
        return forwarded.split(',')[0].strip()
    return request.remote_addr or ''

def detect_device(ua):
    ua_lower = (ua or '').lower()
    if not ua_lower:
        return 'unknown'
    if any(p in ua_lower for p in ['mobile', 'android', 'iphone', 'ipod', 'phone']):
        return 'mobile'
    if 'ipad' in ua_lower or ('tablet' in ua_lower):
        return 'tablet'
    if 'bot' in ua_lower or 'crawler' in ua_lower or 'spider' in ua_lower:
        return 'bot'
    return 'desktop'

_SOURCE_GROUPS = [
    ('telegram', ['t.me', 'telegram.org', 'telegram.me']),
    ('directory', ['2gis.', 'fl.ru', 'kwork.', 'weblancer.', 'fiverr.', 'upwork.', 'workspace.ru', 'google.com/maps', 'yandex.ru/maps']),
    ('search', ['google.', 'bing.', 'yandex.', 'duckduckgo.', 'search.brave.', 'ecosia.', 'baidu.']),
    ('content', ['dev.to', 'medium.com', 'vc.ru', 'habr.com', 'dtf.ru', 'reddit.com', 'pinterest.', 'linkedin.']),
    ('social', ['facebook.', 'instagram.', 'vk.com', 'ok.ru', 'x.com', 'twitter.', 'threads.', 'tiktok.']),
]

def source_of(ref):
    r = (ref or '').strip().lower()
    if not r:
        return 'direct'
    host = r.split('://', 1)[-1].split('/', 1)[0].split('?', 1)[0]
    if host in ('uriy-as.org', 'www.uriy-as.org'):
        return 'direct'
    for name, markers in _SOURCE_GROUPS:
        if any(m in host for m in markers):
            return name
    return host or 'direct'

_BOT_UA_MARKERS = [
    'headlesschrome', 'phantomjs', 'python-requests', 'python-urllib',
    'curl/', 'wget/', 'okhttp', 'apache-httpclient', 'go-http-client',
    'java/', 'node.js', 'axios', 'bot', 'crawler', 'spider', 'slurp',
    'bingpreview', 'majestic-', 'ahrefs', 'semrush', 'dotbot', 'petalbot',
    'yandexbot', 'googlebot', 'applebot', 'gptbot', 'bytespider',
    'facebookexternalhit', 'linkedinbot',
]
_ANDROID_K_RE = re.compile(r'linux; android [\d.]+; k\)')

def is_bot(ua):
    u = (ua or '').lower()
    if not u.strip():
        return True
    if _ANDROID_K_RE.search(u):
        return True
    return any(m in u for m in _BOT_UA_MARKERS)

# Боты на облачных прокси приходят с браузерным UA и без реферера, поэтому
# проходят через is_bot() как живые люди. Проверяем PTR: облака всегда имеют
# обратный DNS вида ecs-1-2-3-4.compute.hwclouds-dns.com.
_CLOUD_PTR_MARKERS = (
    'hwclouds', 'huaweicloud', 'huawei', 'tencent', 'tencentsz', 'alibaba',
    'aliyuncs', 'aliyun', 'amazonaws', 'ec2-', 'googleusercontent',
    'googlecloud', 'hetzner', 'ovh', 'digitalocean', 'linode', 'vultr',
    'oraclecloud', 'rackspace', 'leaseweb', 'worldstream', 'datacenter',
    'cloudbase', 'ibmcloud', 'scaleway', 'contabo', '.compute.', 'ecs-',
)
_cloud_ip_cache = {}
_cloud_lock = threading.Lock()
cloud_warm = {'v': 5, 'checked': 0, 'conclusive': 0, 'cloud': 0, 'running': True}

def _skip_name(data, pos):
    """Пропуск DNS-имени: лейблы по 1+len, указатель C0 — конец имени (2 байта)."""
    while pos < len(data):
        n = data[pos]
        if n == 0:
            return pos + 1
        if n & 0xC0 == 0xC0:
            return pos + 2
        pos += 1 + n
    return pos

def _dns_txt(name, server='8.8.8.8', timeout=1.2):
    """Запрос TXT без внешних библиотек: только стандартная библиотека.
    Возвращает список строк, при любой ошибке — пустой список."""
    try:
        qid = int.from_bytes(os.urandom(2), 'big')
        labels = b''.join(bytes([len(l)]) + l.encode() for l in name.split('.')) + b'\x00'
        query = qid.to_bytes(2, 'big') + b'\x01\x00' + b'\x00\x01\x00\x00\x00\x00\x00\x00'
        query += labels + b'\x00\x10\x00\x01'
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.settimeout(timeout)
        try:
            sock.sendto(query, (server, 53))
            data, _ = sock.recvfrom(4096)
        finally:
            sock.close()
        if len(data) < 12 or int.from_bytes(data[:2], 'big') != qid:
            return []
        pos = 12
        for _ in range(int.from_bytes(data[4:6], 'big')):
            pos = _skip_name(data, pos)
            pos += 4
        out = []
        for _ in range(int.from_bytes(data[6:8], 'big')):
            if pos >= len(data):
                break
            pos = _skip_name(data, pos)
            if pos + 10 > len(data):
                break
            rtype, rclass = int.from_bytes(data[pos:pos+2], 'big'), int.from_bytes(data[pos+2:pos+4], 'big')
            rdlen = int.from_bytes(data[pos+8:pos+10], 'big')
            rdata = data[pos+10:pos+10+rdlen]
            pos += 10 + rdlen
            if rtype == 16 and rclass == 1:
                i, chunks = 0, []
                while i < len(rdata):
                    n = rdata[i]
                    chunks.append(rdata[i+1:i+1+n].decode('utf-8', 'replace'))
                    i += 1 + n
                out.append(''.join(chunks))
        return out
    except Exception:
        return []

_ASN_CLOUD_MARKERS = (
    'huawei', 'tencent', 'alibaba', 'amazon', 'aws', 'google', 'microsoft',
    'azure', 'oracle', 'rackspace', 'digitalocean', 'hetzner', 'ovh',
    'vultr', 'linode', 'leaseweb', 'worldstream', 'contabo', 'ibm',
    'datacenter', 'cloud', 'compute', 'hosting', 'server', 'vps',
)

def asn_of(ip, timeout=1.2):
    """ASN: сначала номер и префикс, затем имя организации по номеру."""
    if not ip or ':' in ip:
        return ''
    txt = _dns_txt(f'{ip}.origin.asn.cymru.com', timeout=timeout)
    if not txt:
        return ''
    try:
        asn = txt[0].split('|')[0].strip()
        if not asn.isdigit():
            return ''
        who = _dns_txt(f'AS{asn}.asn.cymru.com', timeout=timeout)
        return f'AS{asn} {who[0].split("|", 1)[1].strip()}' if who else f'AS{asn}'
    except Exception:
        return ''

_CLOUD_CIDRS = (
    '43.128.0.0/10',    # Tencent Cloud
    '101.32.0.0/12',    # Tencent Cloud
    '119.28.0.0/14',    # Tencent Cloud
    '124.156.0.0/16',   # Tencent Cloud
    '129.226.0.0/16',   # Tencent Cloud
    '162.62.0.0/16',    # Tencent Cloud
    '170.106.0.0/16',   # Tencent Cloud
    '159.138.0.0/16',   # Huawei Cloud
    '119.8.0.0/16',     # Huawei Cloud
    '121.36.0.0/16',    # Huawei Cloud
    '122.112.0.0/16',   # Huawei Cloud
    '139.9.0.0/16',     # Huawei Cloud
    '49.4.0.0/16',      # Huawei Cloud
    '114.116.0.0/16',   # Huawei Cloud
)
_CLOUD_NETS = None

def _in_cloud_cidr(ip):
    global _CLOUD_NETS
    if not ip or ':' in ip:
        return False
    if _CLOUD_NETS is None:
        _CLOUD_NETS = [ipaddress.ip_network(c) for c in _CLOUD_CIDRS]
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(addr in net for net in _CLOUD_NETS)

def is_cloud_ip(ip, timeout=1.5, ptr=True):
    """True, если IP принадлежит датацентру.

    Два сигнала: PTR вида ecs-*.compute.hwclouds-dns.com и ASN по Team Cymru.
    ptr=False — пропустить обратный DNS (на хостинге он почти всегда таймаутит,
    а ASN даёт ответ). Результат кладётся в кэш: определённый однозначно —
    навсегда, недоступный DNS — на 15 минут."""
    if not ip or ':' in ip:
        return False
    if _in_cloud_cidr(ip):
        with _cloud_lock:
            _cloud_ip_cache[ip] = (True, 0)
        return True
    now = time.time()
    with _cloud_lock:
        hit = _cloud_ip_cache.get(ip)
        if hit is not None and (not hit[1] or hit[1] > now):
            return hit[0]
    holder = {'name': ''}

    def _lookup():
        try:
            holder['name'] = socket.gethostbyaddr(ip)[0].lower()
        except Exception:
            holder['name'] = ''

    if ptr:
        t = threading.Thread(target=_lookup, daemon=True)
        t.start()
        t.join(timeout)
        name = '' if t.is_alive() else holder['name']
    else:
        name = ''
    verdict = any(m in name for m in _CLOUD_PTR_MARKERS) if name else False
    conclusive = bool(name)
    if not verdict:
        who = asn_of(ip, timeout=timeout)
        conclusive = conclusive or bool(who)
        verdict = bool(who) and any(m in who.lower() for m in _ASN_CLOUD_MARKERS)
        if verdict:
            holder['name'] = who
    with _cloud_lock:
        _cloud_ip_cache[ip] = (verdict, 0 if conclusive else time.time() + 900)
    return verdict

def is_cloud_seen(ip):
    """Только кэш, без DNS. Статистика использует её, чтобы запрос страницы
    никогда не ждал сеть: непроверенные IP считаются людьми, а фоновый
    прогрев докладывает ответы позже."""
    if not ip or ':' in ip:
        return False
    if _in_cloud_cidr(ip):
        return True
    with _cloud_lock:
        hit = _cloud_ip_cache.get(ip)
        if hit is None or (hit[1] and hit[1] <= time.time()):
            return False
        return hit[0]

def mask_ip(ip):
    """Маскируем последний октет: для отчёта хватает /24, полный адрес
    посетителя наружу не уходит."""
    if not ip:
        return ''
    if ':' in ip:
        return 'ipv6'
    parts = ip.split('.')
    if len(parts) != 4:
        return ''
    return f'{parts[0]}.{parts[1]}.{parts[2]}.x'

def warm_cloud_cache():
    """Фоновый прогрев кэша «человек/датацентр» при старте сервера.

    Идём только по ASN (обратный DNS на хостинге таймаутит и лишь тратит
    время) в 8 потоков. Непроверенные адреса повторяем до трёх раз, пока
    все не станут однозначными — дальше статистике DNS уже не нужен."""
    with _cloud_lock:
        cloud_warm['started'] = datetime.utcnow().strftime('%H:%M:%S')
        cloud_warm['step'] = 'load'
    try:
        v_list = load_visits()
        cloud_warm['step'] = 'load_done'
        b_list = load_bot_hits()
        cloud_warm['step'] = 'bhits_done'
        ips = {v.get('ip', '') for v in v_list}
        ips |= {b.get('ip', '') for b in b_list}
        ips = [i for i in ips if i and ':' not in i]
        cloud_warm['ips'] = len(ips)
        cloud_warm['step'] = 'scan'
        for rnd in range(3):
            pending = []
            with _cloud_lock:
                for ip in ips:
                    hit = _cloud_ip_cache.get(ip)
                    if hit is None or hit[1]:
                        pending.append(ip)
                        if hit is not None:
                            _cloud_ip_cache.pop(ip, None)
                cloud_warm['round'] = rnd + 1
                cloud_warm['pending'] = len(pending)
                cloud_warm['step'] = 'round%d' % (rnd + 1)
            if not pending:
                break
            queue = iter(pending)
            qlock = threading.Lock()

            def worker():
                while True:
                    with qlock:
                        ip = next(queue, None)
                    if ip is None:
                        return
                    try:
                        is_cloud_ip(ip, timeout=2.0)
                    except Exception:
                        pass

            workers = [threading.Thread(target=worker, daemon=True) for _ in range(8)]
            for w in workers:
                w.start()
            for w in workers:
                w.join()
            time.sleep(1)
    except BaseException as e:
        with _cloud_lock:
            cloud_warm['err'] = repr(e)
            cloud_warm['trace'] = traceback.format_exc()[-400:]
    finally:
        with _cloud_lock:
            vals = list(_cloud_ip_cache.values())
            cloud_warm['checked'] = len(vals)
            cloud_warm['conclusive'] = sum(1 for v in vals if not v[1])
            cloud_warm['cloud'] = sum(1 for v in vals if v[0])
            cloud_warm['running'] = False

PIXEL_GIF = base64.b64decode(
    'R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7'
)

@app.route('/')
def index():
    return 'Visit tracker is running'

@app.route('/robots.txt')
def robots():
    r = ('User-agent: *\n'
         'Disallow: /stats\n'
         'Disallow: /stats.html\n'
         'Disallow: /api/\n'
         'Disallow: /visit\n'
         'Disallow: /pixel\n')
    return Response(r, mimetype='text/plain')

_GEO_CACHE = {}


def geo_country(ip):
    """Страна по IP (код ISO). Best-effort: кеш /24 в памяти, ip-api.com,
    таймаут 0.5с, любые ошибки глотаем — статистика не должна из-за этого падать."""
    if not ip:
        return ''
    key = '.'.join(ip.split('.')[:3])
    cached = _GEO_CACHE.get(key)
    if cached is not None:
        return cached
    cc = ''
    try:
        r = requests.get('http://ip-api.com/json/' + ip + '?fields=status,countryCode',
                         timeout=0.5)
        if r.status_code == 200:
            data = r.json()
            if data.get('status') == 'success':
                cc = data.get('countryCode', '') or ''
    except Exception:
        cc = ''
    if cc:
        _GEO_CACHE[key] = cc
    return cc


_burst_log = []


def is_burst_bot(ip, window=60, min_nets=3):
    """Пачка визитов с разных /24-сетей за короткое окно = автоматизация.

    Ловит кластеры сканеров (3+ разные сети за 60 сек). Реальные визиты
    одиночные, поэтому ложные срабатывания практически исключены.
    """
    if not ip:
        return False
    net = '.'.join(ip.split('.')[:3])
    now = time.time()
    try:
        _burst_log[:] = [(t, n) for t, n in _burst_log if now - t <= window]
        _burst_log.append((now, net))
    except Exception:
        return False
    return len({n for _, n in _burst_log}) >= min_nets


@app.route('/pixel')
def pixel():
    page = request.args.get('page', '/')
    ref = request.args.get('ref', '')
    screen = request.args.get('screen', '')
    ua = request.headers.get('User-Agent', '')
    dev = detect_device(ua)
    ip = real_ip()
    if screen and is_bot(ua):
        record_bot_hit(page, ua, kind='ua')
    if screen and not is_bot(ua) and not is_internal(ip) and rate_limit(f'visit:{ip}', 60, 3600):
        if is_cloud_ip(ip):
            record_bot_hit(page, ua, kind='cloud-ip')
            return Response(PIXEL_GIF, mimetype='image/gif')
        if is_burst_bot(ip):
            record_bot_hit(page, ua, kind='burst')
            return Response(PIXEL_GIF, mimetype='image/gif')
        visits = load_visits()
        visits.append({
            'page': page, 'ref': ref, 'screen': screen, 'device': dev,
            'ip': ip, 'ua': ua, 'country': geo_country(ip),
            'date': datetime.utcnow().isoformat()
        })
        save_visits(visits)
        if page != '/':
            global _last_notify
            now = time.time()
            if now - _last_notify > 60:
                _last_notify = now
                msg = f'<b>👤 Новый визит</b>\nСтраница: {page}\nУстройство: {dev}'
                if screen:
                    msg += f' ({screen})'
                if ref:
                    msg += f'\nReferrer: {ref}'
                msg += f'\n<a href="https://astap.pythonanywhere.com/stats?key={DIAG_KEY}">📊 Статистика</a>'
                send_tg(msg)
    return Response(PIXEL_GIF, mimetype='image/gif')

@app.route('/visit', methods=['POST'])
def visit():
    if request.headers.get('X-Skip-Stats') == '1':
        return jsonify({'ok': True})
    data = request.json or {}
    ua = request.headers.get('User-Agent', '')
    dev = detect_device(ua)
    page = data.get('page', '/')
    if data.get('screen') and is_bot(ua):
        record_bot_hit(page, ua)
    if data.get('screen') and not is_bot(ua) and not is_skipped(real_ip()) and rate_limit(f'visit:{real_ip()}', 60, 3600):
        if is_cloud_ip(real_ip()):
            record_bot_hit(page, ua, kind='cloud-ip')
            return jsonify({'ok': True})
        if is_burst_bot(real_ip()):
            record_bot_hit(page, ua, kind='burst')
            return jsonify({'ok': True})
        visits = load_visits()
        visits.append({
            'page': page, 'ref': data.get('ref', ''), 'screen': data.get('screen', ''), 'device': dev,
            'ip': real_ip(), 'ua': ua, 'country': geo_country(real_ip()),
            'date': datetime.utcnow().isoformat()
        })
        save_visits(visits)
        if page != '/':
            global _last_notify
            now = time.time()
            if now - _last_notify > 60:
                _last_notify = now
                ref = data.get('ref', '')
                screen = data.get('screen', '')
                msg = f'<b>👤 Новый визит</b>\nСтраница: {page}\nУстройство: {dev}'
                if screen:
                    msg += f' ({screen})'
                if ref:
                    msg += f'\nReferrer: {ref}'
                msg += f'\n<a href="https://astap.pythonanywhere.com/stats?key={DIAG_KEY}">📊 Статистика</a>'
                send_tg(msg)
    return jsonify({'ok': True})

@app.route('/api/lead', methods=['POST'])
def save_lead():
    if not rate_limit(f'lead:{client_ip()}', 10, 300):
        return jsonify({'ok': False, 'error': 'Too many requests'}), 429
    data = request.json or {}
    if data.get('website') or data.get('company') or data.get('url'):
        return jsonify({'ok': True})
    message = data.get('message', '').strip() or data.get('msg', '').strip()
    if not message:
        return jsonify({'ok': False})
    if len(message) > 5000 or len(data.get('name', '')) > 200 or len(data.get('email', '')) > 200 or len(data.get('phone', '')) > 100:
        return jsonify({'ok': False}), 400
    referer = request.headers.get('Referer', '')
    page = (data.get('page') or '').strip()
    ref = (data.get('ref') or '').strip()
    if not page and referer:
        page = urlparse(referer).path or '/'
    if not ref:
        ref = referer
    leads = load_leads()
    leads.append({
        'name': data.get('name', ''),
        'email': data.get('email', ''),
        'phone': data.get('phone', ''),
        'message': message,
        'page': page[:200],
        'ref': ref[:500],
        'source': source_of(ref),
        'ip': real_ip(),
        'date': datetime.utcnow().isoformat()
    })
    save_leads(leads)
    parts = ['<b>📩 Новая заявка!</b>']
    name = data.get('name', '')
    phone = data.get('phone', '')
    email = data.get('email', '')
    if name:
        parts.append(f'Имя: {name}')
    if phone:
        parts.append(f'Телефон: {phone}')
    if email:
        parts.append(f'Email: {email}')
    if page:
        parts.append(f'Страница: {page}')
    parts.append(f'Источник: {source_of(ref)}')
    parts.append(f'Сообщение: {message}')
    parts.append(f'<a href="https://astap.pythonanywhere.com/stats?key={DIAG_KEY}">📊 Статистика</a>')
    send_tg('\n'.join(parts))
    return jsonify({'ok': True, 'count': len(load_leads())})

PLISIO_SECRET_FILE = '/home/Astap/mysite/.plisio_key'
def _load_plisio_secret():
    k = os.environ.get('PLISIO_SECRET_KEY', '')
    if k:
        return k
    try:
        with open(PLISIO_SECRET_FILE) as f:
            k = f.read().strip()
        if k:
            return k
    except FileNotFoundError:
        pass
    return ''

PLISIO_SECRET = _load_plisio_secret()

@app.route('/api/crypto-pay')
def crypto_pay():
    if not PLISIO_SECRET:
        return jsonify({'error': 'Crypto payments are not configured'}), 503
    if not rate_limit(f'crypto:{client_ip()}', 10, 300):
        return jsonify({'error': 'Too many requests'}), 429
    service = request.args.get('service', '').strip()
    amount = request.args.get('amount', '').strip()
    if not amount:
        return jsonify({'error': 'Missing amount'}), 400
    try:
        amount_f = float(amount)
    except ValueError:
        return jsonify({'error': 'Invalid amount'}), 400
    order_num = f'ws-{int(time.time())}'
    params = {
        'api_key': PLISIO_SECRET,
        'source_currency': 'USD',
        'source_amount': amount_f,
        'order_number': order_num,
        'order_name': service or 'WebStudio service',
        'email': 'uriy.as59@yandex.com',
        'success_invoice_url': 'https://uriy-as.org/services.html?paid=success',
        'fail_invoice_url': 'https://uriy-as.org/services.html?paid=failed',
        'callback_url': 'https://astap.pythonanywhere.com/plisio-callback',
    }
    try:
        r = requests.get('https://api.plisio.net/api/v1/invoices/new', params=params, timeout=15)
        data = r.json()
        if data.get('status') == 'success':
            return jsonify({'url': data['data']['invoice_url']})
        else:
            return jsonify({'error': data.get('data', {}).get('message', 'Plisio error')}), 400
    except Exception as e:
        return jsonify({'error': str(e)}), 500

def _plisio_sig_ok(data):
    provided = str(data.get('signature', '')).strip()
    if not PLISIO_SECRET or not provided:
        return False
    payload = {k: v for k, v in data.items() if k != 'signature'}
    msg = '&'.join(f'{k}={payload[k]}' for k in sorted(payload))
    expected = hmac.new(PLISIO_SECRET.encode(), msg.encode(), hashlib.sha512).hexdigest()
    return hmac.compare_digest(expected, provided.lower())

@app.route('/plisio-callback', methods=['POST'])
def plisio_callback():
    data = request.form.to_dict() if request.form else (request.json or {})
    if not _plisio_sig_ok(data):
        abort(403)
    status = data.get('status', '')
    order = data.get('order_number', '')
    amount = data.get('source_amount', data.get('amount', ''))
    currency = data.get('currency', data.get('source_currency', 'USD'))
    if status == 'completed':
        send_tg(f'<b>💰 Оплата криптой получена!</b>\nЗаказ: {order}\nСумма: {amount} {currency}\nСтатус: completed')
    elif status in ('expired', 'cancelled'):
        send_tg(f'<b>⚠️ Оплата криптой не завершена</b>\nЗаказ: {order}\nСтатус: {status}')
    return jsonify({'ok': True})

@app.route('/api/stats')
def api_stats():
    if not rate_limit(f'stats-api:{real_ip()}', 30, 60):
        abort(429)
    key_ok = request.args.get('key') == DIAG_KEY
    origin = request.headers.get('Origin', '')
    site_ok = bool(origin) and origin in ALLOWED_ORIGINS
    if not key_ok and not site_ok:
        abort(403)
    from collections import Counter
    visits = load_visits()
    leads = load_leads()
    bot_hits = load_bot_hits()
    today_str = date.today().isoformat()
    real_visits = [v for v in visits if not is_internal(v.get('ip', ''))]
    human_visits = [v for v in real_visits if not is_cloud_seen(v.get('ip', ''))]
    cloud_visits = [v for v in real_visits if is_cloud_seen(v.get('ip', ''))]
    today_real = count_sessions(human_visits, since=today_str)
    today_cloud = sum(1 for v in cloud_visits if v.get('date', '').startswith(today_str))
    page_counts = Counter(v.get('page', '/') for v in visits).most_common(10)
    device_counts = Counter(v.get('device', 'unknown') for v in visits)
    real_sources = Counter(source_of(v.get('ref', '')) for v in real_visits)
    country_counts = Counter(v.get('country') or '—' for v in real_visits)
    lead_sources = Counter(l.get('source') or source_of(l.get('ref', '')) for l in leads)
    lead_pages = Counter(l.get('page') or 'unknown' for l in leads)
    today_visits = [v for v in real_visits if v.get('date', '').startswith(today_str)]
    today_human = [v for v in today_visits if not is_cloud_seen(v.get('ip', ''))]
    today_rows = [{
        'date': v['date'][:19].replace('T', ' '),
        'page': v.get('page', '/'),
        'device': v.get('device', ''),
        'source': source_of(v.get('ref', '')),
        'ip': mask_ip(v.get('ip', '')),
        'country': v.get('country', ''),
        'cloud': is_cloud_seen(v.get('ip', '')),
    } for v in reversed(today_visits)]
    lock_free = _cloud_lock.acquire(timeout=0.1)
    if lock_free:
        _cloud_lock.release()
    return jsonify({
        'today_real': today_real,
        'today_unique_ips': len(set(v['ip'] for v in today_human)),
        'today_visits': today_rows,
        'total_real': count_sessions(human_visits),
        'total_raw': len(visits),
        'total_cloud': len(cloud_visits),
        'today_cloud': today_cloud,
        'cloud_ips': len(set(v['ip'] for v in cloud_visits)),
        'cloud_warm': dict(cloud_warm),
        'lock_free': lock_free,
        'today_raw': count_sessions(visits, since=today_str),
        'unique_ips': len(set(v['ip'] for v in visits)),
        'real_ips': len(set(v['ip'] for v in human_visits)),
        'days_recorded': len(set(v['date'][:10] for v in visits)),
        'leads_count': len(leads),
        'bot_hits': len(bot_hits),
        'bot_hits_today': sum(1 for b in bot_hits if b['date'].startswith(today_str)),
        'bot_hits_cloud_today': sum(
            1 for b in bot_hits
            if b['date'].startswith(today_str) and b.get('kind') == 'cloud-ip'),
        'bot_hits_burst': sum(1 for b in bot_hits if b.get('kind') == 'burst'),
        'bot_ips': len(set(b['ip'] for b in bot_hits)),
        'pages': [{'path': p, 'count': c} for p, c in page_counts],
        'devices': [{'type': d, 'count': c} for d, c in device_counts.items()],
        'sources': [{'source': s, 'count': c} for s, c in real_sources.most_common(12)],
        'countries': [{'country': c, 'count': n} for c, n in country_counts.most_common(15)],
        'lead_sources': [{'source': s, 'count': c} for s, c in lead_sources.most_common()],
        'lead_pages': [{'page': p, 'count': c} for p, c in lead_pages.most_common()],
        'last_10': [{'date': v['date'][:19].replace('T', ' '), 'page': v.get('page', '/'), 'device': v.get('device', ''), 'source': source_of(v.get('ref', ''))} for v in reversed(visits[-10:])],
    })

@app.route('/api/chat', methods=['POST'])
def chat():
    if not rate_limit(f'chat:{client_ip()}', 20, 60):
        return jsonify({'error': 'Too many requests'}), 429
    data = request.json or {}
    message = data.get('message', '')
    lang = data.get('lang', 'ru')
    if not message:
        return jsonify({'reply': 'Пожалуйста, напишите сообщение.'})
    if len(message) > 4000:
        return jsonify({'reply': 'Сообщение слишком длинное.'})
    # История диалога с клиента: [{role:'user'|'assistant', text}] — чтобы бот не повторял приветствие
    history = data.get('history') or []
    if not isinstance(history, list):
        history = []
    clean = []
    for h in history[-6:]:
        if not isinstance(h, dict):
            continue
        t = h.get('text') or h.get('content') or ''
        if not isinstance(t, str):
            continue
        t = t.strip()[:600]
        if t:
            clean.append({'role': 'assistant' if h.get('role') == 'assistant' else 'user', 'text': t})
    reply = ask_ai(message, lang, clean)
    return jsonify({'reply': reply})

@app.route('/api/diag')
def diag():
    if request.args.get('key') != DIAG_KEY:
        abort(403)
    import traceback
    info = {'cohere_key_set': bool(COHERE_API_KEY), 'cohere_key_preview': COHERE_API_KEY[:8] + '...' if COHERE_API_KEY else ''}
    try:
        r = requests.post('https://api.cohere.com/v1/chat',
            json={'message': 'Say hello in Russian', 'model': COHERE_MODEL},
            headers={'Authorization': f'Bearer {COHERE_API_KEY}'}, timeout=10)
        info['cohere_status'] = r.status_code
        info['cohere_body'] = r.text[:500]
    except Exception as e:
        info['cohere_error'] = str(e)
        info['cohere_traceback'] = traceback.format_exc()
    return jsonify(info)



def _cohere_call(model, api, prompt, history=None):
    """Один вызов Cohere. api='v1' -> /v1/chat (message + chat_history), api='v2' -> /v2/chat (messages)."""
    hist = history or []
    if api == 'v2':
        url = 'https://api.cohere.com/v2/chat'
        msgs = [{'role': ('assistant' if h.get('role') == 'assistant' else 'user'),
                 'content': h.get('text', '')} for h in hist]
        msgs.append({'role': 'user', 'content': prompt})
        body = {'model': model, 'messages': msgs, 'temperature': 0.3}
    else:
        url = 'https://api.cohere.com/v1/chat'
        body = {'model': model, 'message': prompt, 'temperature': 0.3}
        if hist:
            body['chat_history'] = [
                {'role': ('CHATBOT' if h.get('role') == 'assistant' else 'USER'),
                 'message': h.get('text', '')} for h in hist]
    r = requests.post(url, json=body,
                      headers={'Authorization': f'Bearer {COHERE_API_KEY}'}, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f'HTTP {r.status_code}: {r.text[:200]}')
    data = r.json()
    if api == 'v2':
        content = (data.get('message') or {}).get('content') or []
        for part in content:
            if isinstance(part, dict) and part.get('text'):
                return part['text']
        return None
    return data.get('text') or None


def _cohere_ask(prompt, history=None):
    """Перебирает модели/эндпоинты. Возвращает (текст, модель, ошибка)."""
    last_err = ''
    models = list(COHERE_MODELS)
    for i, (m, a) in enumerate(models):
        if m == COHERE_MODEL:
            models.insert(0, models.pop(i))
            break
    for model, api in models:
        try:
            txt = _cohere_call(model, api, prompt, history)
            if txt:
                return txt, model, ''
        except Exception as e:
            last_err = f'{model}/{api}: {str(e)[:200]}'
    return None, '', last_err


def ask_cohere(text, history=None):
    global COHERE_MODEL
    txt, model, err = _cohere_ask(f'{SYSTEM_PROMPT}\n\nВопрос клиента: {text}', history)
    if txt and model:
        COHERE_MODEL = model
        return txt
    if err:
        try:
            log_cohere_error(err)
        except Exception:
            pass
    return None

def ask_cohere_en(text, history=None):
    global COHERE_MODEL
    txt, model, err = _cohere_ask(f'{SYSTEM_PROMPT_EN}\n\nClient question: {text}', history)
    if txt and model:
        COHERE_MODEL = model
        return txt
    if err:
        try:
            log_cohere_error(err)
        except Exception:
            pass
    return None

def ask_hf(text, history=None):
    hist = ''
    if history:
        lines = []
        for h in history[-4:]:
            who = 'Клиент' if h.get('role') == 'user' else 'Консультант'
            lines.append(f'{who}: {h.get("text", "")}')
        hist = 'Предыдущий диалог (для контекста, приветствие уже было):\n' + '\n'.join(lines) + '\n\n'
    prompt = f"""{SYSTEM_PROMPT}\n\n{hist}Вопрос клиента: {text}\n\nОтветь на вопрос клиента кратко, по-русски."""
    headers = {}
    hf_token = os.environ.get('HF_API_TOKEN', '')
    if hf_token:
        headers['Authorization'] = f'Bearer {hf_token}'
    models = [
        'Qwen/Qwen2.5-1.5B-Instruct',
        'Qwen/Qwen2.5-0.5B-Instruct',
        'google/flan-t5-large',
        'HuggingFaceH4/zephyr-7b-beta',
    ]
    # Старый хост api-inference.huggingface.co отключён -> router.huggingface.co
    hosts = [
        'https://router.huggingface.co/hf-inference/models/',
        'https://router.huggingface.co/models/',
        'https://api-inference.huggingface.co/models/',
    ]
    for model in models:
        payload = {
            'inputs': prompt,
            'parameters': {'max_new_tokens': 500, 'temperature': 0.7, 'return_full_text': False},
        }
        for host in hosts:
            try:
                r = requests.post(
                    f'{host}{model}',
                    json=payload,
                    headers=headers,
                    timeout=15
                )
                if r.status_code == 200:
                    data = r.json()
                    if isinstance(data, list) and data:
                        gen = data[0].get('generated_text', '')
                    elif isinstance(data, dict):
                        gen = data.get('generated_text', '')
                    else:
                        gen = ''
                    if gen:
                        return gen.strip()[:600]
                if r.status_code in (404, 503):
                    continue
                break
            except Exception:
                continue
    return None

def ask_ai(text, lang='ru', history=None):
    if lang == 'en':
        reply = ask_cohere_en(text, history)
        if reply:
            return reply
    else:
        reply = ask_cohere(text, history)
        if reply:
            return reply
    reply = ask_hf(text, history)
    if reply:
        return reply
    if lang == 'en':
        return ('Sorry, the AI assistant is temporarily unavailable. '
                'Contact us: Telegram @uriy_as59, email uriy.as59@yandex.com, '
                'or the contact form at https://uriy-as.org/index.html#contact')
    return ('Извините, AI-модели временно недоступны. '
            'Свяжитесь с нами: Telegram @uriy_as59, email uriy.as59@yandex.com, '
            'или через форму на сайте https://uriy-as.org/index.html#contact')

@app.route(f'/{TELEGRAM_TOKEN}', methods=['POST'])
def telegram_webhook():
    data = request.json
    if not data or 'message' not in data:
        return '', 200

    msg = data['message']
    chat_id = str(msg['chat']['id'])
    text = msg.get('text', '')

    if chat_id == ADMIN_CHAT_ID:
        if text == '/start':
            requests.post(f'https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage', json={
                'chat_id': chat_id,
                'text': 'Бот работает. Новые сообщения от клиентов будут появляться здесь.'
            })
        return '', 200

    if not text:
        return '', 200

    reply = ask_ai(text)

    requests.post(f'https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage', json={
        'chat_id': int(chat_id),
        'text': html.escape(reply),
        'parse_mode': 'HTML'
    })

    username = msg['chat'].get('username') or msg['chat'].get('first_name', 'Unknown')
    requests.post(f'https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage', json={
        'chat_id': int(ADMIN_CHAT_ID),
        'text': f'<b>Новый вопрос от клиента</b>\n\nОт: @{html.escape(username)}\n\n{html.escape(text)}',
        'parse_mode': 'HTML'
    })

    return '', 200

@app.route('/set_webhook')
def set_webhook():
    if request.args.get('key') != DIAG_KEY:
        abort(403)
    url = request.args.get('url')
    if not url:
        return jsonify({'error': 'Provide ?url= parameter'}), 400
    r = requests.post(f'https://api.telegram.org/bot{TELEGRAM_TOKEN}/setWebhook', json={'url': url})
    return jsonify(r.json())

@app.route('/delete_webhook')
def delete_webhook():
    if request.args.get('key') != DIAG_KEY:
        abort(403)
    r = requests.post(f'https://api.telegram.org/bot{TELEGRAM_TOKEN}/deleteWebhook')
    return jsonify(r.json())

TG_POSTS_URL = 'https://raw.githubusercontent.com/uriy-as/site/main/.github/scripts/posts.json'
TG_POSTS_STATE_URL = 'https://raw.githubusercontent.com/uriy-as/site/main/.github/scripts/posts_state.json'
TG_POSTS_CACHE = '/home/Astap/mysite/posts.json'
TG_POST_STATE_FILE = '/home/Astap/mysite/tg_posts_state.json'
TG_CHANNEL = os.environ.get('TG_CHANNEL', '@webstudio_chanel')
TG_CHANNEL_TOKEN_FILE = '/home/Astap/mysite/.tg_channel_token'
TG_POST_ALLOWED_WEEKDAYS = {0, 2, 4}  # 0=Пн, 2=Ср, 4=Пт


def _load_tg_channel_token():
    """Резервный токен канала (старый бот): из окружения или файла на сервере."""
    t = os.environ.get('TG_CHANNEL_TOKEN', '')
    if t:
        return t
    try:
        with open(TG_CHANNEL_TOKEN_FILE) as f:
            t = f.read().strip()
        if t:
            return t
    except FileNotFoundError:
        pass
    return ''

try:
    from zoneinfo import ZoneInfo
    KYIV_TZ = ZoneInfo('Europe/Kyiv')
except Exception:
    KYIV_TZ = None


def _tg_post_now():
    """Текущее время в Киеве — для проверки дня недели."""
    if KYIV_TZ is not None:
        try:
            return datetime.now(KYIV_TZ)
        except Exception:
            pass
    return datetime.utcnow()


def _tg_post_hash(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]


def _load_tg_posts():
    """Посты из posts.json: свежая копия из репозитория, иначе кэш на сервере."""
    try:
        r = requests.get(TG_POSTS_URL, timeout=15)
        if r.status_code == 200:
            posts = r.json()
            if isinstance(posts, list) and posts:
                save_json(TG_POSTS_CACHE, posts)
                return posts
    except Exception:
        pass
    return load_json(TG_POSTS_CACHE)


def _seed_tg_post_state(posts):
    """Первый запуск: переносим состояние старого posts.yml.

    Старый workflow отправлял посты последовательно (week*3 + day_offset),
    поэтому last_sent_idx — индекс последнего отправленного поста. Отмечаем
    использованными все посты до него, чтобы новый эндпоинт продолжил с
    следующего и не отправил дубль.
    """
    try:
        r = requests.get(TG_POSTS_STATE_URL, timeout=15)
        if r.status_code == 200:
            last = int(r.json().get('last_sent_idx', -1))
            if 0 <= last < len(posts):
                used = []
                for p in posts[:last + 1]:
                    text = p[2] if isinstance(p, list) else p
                    used.append(_tg_post_hash(text))
                return {'used': used, 'cycle': 1, 'last_date': '',
                        'last_title': '', 'last_post_id': '',
                        'seeded_from': f'posts_state.json:{last}'}
    except Exception:
        pass
    return {'used': [], 'cycle': 1}


def _load_tg_post_state(posts):
    try:
        with open(TG_POST_STATE_FILE) as f:
            st = json.load(f)
        if isinstance(st, dict):
            st.setdefault('used', [])
            st.setdefault('cycle', 1)
            return st
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    st = _seed_tg_post_state(posts)
    _save_tg_post_state(st)
    return st


def _save_tg_post_state(st):
    save_json(TG_POST_STATE_FILE, st)


def _tg_post_key_ok(provided):
    """Ключ эндпоинта: DIAG_KEY, TG_POST_KEY из окружения или токен бота.

    Токен бота принимаем, чтобы GitHub Actions мог дёргать эндпоинт через
    уже существующий секрет TELEGRAM_TOKEN, не заводя новый.
    """
    if not provided:
        return False
    return provided in {DIAG_KEY, os.environ.get('TG_POST_KEY', ''), TELEGRAM_TOKEN}


@app.route('/api/tg-post', methods=['GET', 'POST'])
def api_tg_post():
    """Отправка поста из posts.json в @webstudio_chanel.

    Только Пн/Ср/Пт, один пост в день, без повторов в текущем цикле.
    Ключ: ?key=..., заголовок X-TG-Post-Key, DIAG_KEY, TG_POST_KEY или токен бота.
    Отладка: ?dry=1 — показать пост без отправки, ?force=1 — игнорировать день и дубль.
    """
    provided_key = request.args.get('key') or request.headers.get('X-TG-Post-Key') or ''
    if not _tg_post_key_ok(provided_key):
        abort(403)
    now = _tg_post_now()
    today = now.strftime('%Y-%m-%d')
    force = request.args.get('force') == '1'
    dry = request.args.get('dry') == '1'
    commit = request.args.get('commit') == '1'
    commit_hash = request.args.get('hash', '')
    if not force and now.weekday() not in TG_POST_ALLOWED_WEEKDAYS:
        return jsonify({'ok': False, 'skipped': 'day', 'date': today,
                        'weekday': now.weekday(),
                        'allowed_weekdays': sorted(TG_POST_ALLOWED_WEEKDAYS)})
    posts = _load_tg_posts()
    if not posts:
        return jsonify({'ok': False, 'error': 'posts.json недоступен или пуст'}), 503
    st = _load_tg_post_state(posts)
    if commit:
        if not commit_hash:
            return jsonify({'ok': False, 'error': 'hash обязателен для commit'}), 400
        if st.get('last_date') == today and st.get('last_hash') == commit_hash:
            return jsonify({'ok': True, 'committed': True, 'already': True, 'date': today,
                            'post_id': st.get('last_post_id', ''), 'title': st.get('last_title', '')})
        pick_commit = None
        for p in posts:
            text_c = p[2] if isinstance(p, list) else p
            if _tg_post_hash(text_c) == commit_hash:
                pick_commit = p
                break
        if pick_commit is None:
            return jsonify({'ok': False, 'error': 'пост с таким hash не найден'}), 404
        text_c = pick_commit[2] if isinstance(pick_commit, list) else pick_commit
        title_c = pick_commit[1] if isinstance(pick_commit, list) and len(pick_commit) > 1 else ''
        post_id_c = pick_commit[0] if isinstance(pick_commit, list) and len(pick_commit) > 0 else ''
        st.setdefault('used', [])
        if commit_hash not in st['used']:
            st['used'].append(commit_hash)
        st['cycle'] = int(st.get('cycle', 1))
        st['last_date'] = today
        st['last_title'] = title_c
        st['last_post_id'] = post_id_c
        st['last_hash'] = commit_hash
        st['last_ts'] = now.strftime('%Y-%m-%d %H:%M:%S')
        _save_tg_post_state(st)
        send_tg(f'<b>📢 Пост в {TG_CHANNEL}</b>\n{html.escape(title_c)}\n'
                f'<a href="https://astap.pythonanywhere.com/stats?key={DIAG_KEY}">📊 Статистика</a>')
        return jsonify({'ok': True, 'committed': True, 'date': today, 'cycle': st['cycle'],
                        'post_id': post_id_c, 'title': title_c,
                        'used': len(st['used']), 'total': len(posts)})
    if not force and st.get('last_date') == today:
        return jsonify({'ok': False, 'skipped': 'already_today', 'date': today,
                        'last_title': st.get('last_title', '')})
    used = set(st.get('used', []))
    pick = None
    for p in posts:
        text = p[2] if isinstance(p, list) else p
        if _tg_post_hash(text) not in used:
            pick = p
            break
    cycle = int(st.get('cycle', 1))
    if pick is None:
        # Все посты уже отправлены — начинаем новый цикл с начала.
        cycle += 1
        st['used'] = []
        used = set()
        pick = posts[0]
        send_tg(f'<b>🔁 Все посты отправлены</b>\nНачинаем цикл №{cycle}.')
    text = pick[2] if isinstance(pick, list) else pick
    title = pick[1] if isinstance(pick, list) and len(pick) > 1 else ''
    post_id = pick[0] if isinstance(pick, list) and len(pick) > 0 else ''
    post_hash = _tg_post_hash(text)
    if dry:
        return jsonify({'ok': True, 'dry': True, 'date': today, 'cycle': cycle,
                        'post_id': post_id, 'title': title, 'hash': post_hash,
                        'used': len(used), 'total': len(posts),
                        'text': text, 'text_preview': text[:200]})
    tokens = [t for t in (TELEGRAM_TOKEN, _load_tg_channel_token()) if t]
    if not tokens:
        return jsonify({'ok': False, 'error': 'TG_BOT_TOKEN не задан'}), 503
    last_err = ''
    sent = False
    for token in tokens:
        try:
            r = requests.post(
                f'https://api.telegram.org/bot{token}/sendMessage',
                json={'chat_id': TG_CHANNEL, 'text': text, 'parse_mode': 'HTML'},
                timeout=20)
            tg_data = r.json()
            if tg_data.get('ok'):
                sent = True
                break
            last_err = str(tg_data.get('description') or tg_data)[:300]
        except Exception as e:
            last_err = str(e)[:300]
    if not sent:
        send_tg(f'<b>❌ Не удалось отправить пост</b>\n{html.escape(title)}\n{html.escape(last_err)}')
        return jsonify({'ok': False, 'error': last_err}), 502
    st.setdefault('used', []).append(post_hash)
    st['cycle'] = cycle
    st['last_date'] = today
    st['last_title'] = title
    st['last_post_id'] = post_id
    st['last_hash'] = post_hash
    st['last_ts'] = now.strftime('%Y-%m-%d %H:%M:%S')
    _save_tg_post_state(st)
    send_tg(f'<b>📢 Пост в {TG_CHANNEL}</b>\n{html.escape(title)}\n'
            f'<a href="https://astap.pythonanywhere.com/stats?key={DIAG_KEY}">📊 Статистика</a>')
    return jsonify({'ok': True, 'date': today, 'cycle': cycle,
                    'post_id': post_id, 'title': title,
                    'used': len(st['used']), 'total': len(posts)})

GA_PROPERTY_ID = '542628161'

GA_KEY_FILE = '/home/Astap/mysite/ga-key.json'

def get_ga4_metrics():
    key_json = os.environ.get('GA_SERVICE_KEY', '')
    if not key_json:
        try:
            with open(GA_KEY_FILE) as f:
                key_json = f.read()
        except (FileNotFoundError, IOError):
            pass
    if not key_json:
        return None, None, None, None
    try:
        from google.analytics.data_v1beta import BetaAnalyticsDataClient
        from google.analytics.data_v1beta.types import (
            Dimension, Metric, RunRealtimeReportRequest
        )
        from google.oauth2.service_account import Credentials

        creds = Credentials.from_service_account_info(json.loads(key_json))
        client = BetaAnalyticsDataClient(credentials=creds)

        request = RunRealtimeReportRequest(
            property=f'properties/{GA_PROPERTY_ID}',
            metrics=[Metric(name='activeUsers'), Metric(name='screenPageViews'), Metric(name='newUsers')],
            dimensions=[Dimension(name='unifiedScreenName')]
        )
        response = client.run_realtime_report(request)

        total_users = 0
        total_views = 0
        total_new = 0
        pages = []
        for row in response.rows:
            path = row.dimension_values[0].value
            users = int(row.metric_values[0].value or 0)
            views = int(row.metric_values[1].value or 0)
            new_users = int(row.metric_values[2].value or 0)
            total_users += users
            total_views += views
            total_new += new_users
            pages.append((path, views, users))

        pages.sort(key=lambda x: x[1], reverse=True)

        return (total_users, total_views, total_new, pages[:10])
    except Exception as e:
        print(f'GA4 error: {e}')
        return None, None, None, None

_LOGIN_FAILS = defaultdict(list)
_LOGIN_FAILS_LOCK = threading.Lock()

def _login_locked(ip):
    with _LOGIN_FAILS_LOCK:
        fails = [t for t in _LOGIN_FAILS[ip] if time.time() - t < 600]
        _LOGIN_FAILS[ip] = fails
        return len(fails) >= 5

def _record_login_fail(ip):
    with _LOGIN_FAILS_LOCK:
        _LOGIN_FAILS[ip].append(time.time())

def _clear_login_fails(ip):
    with _LOGIN_FAILS_LOCK:
        _LOGIN_FAILS.pop(ip, None)

@app.route('/stats', methods=['GET', 'POST'])
@app.route('/stats.html', methods=['GET', 'POST'])
def stats():
    if not rate_limit(f'stats-page:{real_ip()}', 20, 60):
        return login_form('<b style="color:#d33">Слишком много запросов, попробуйте позже</b>')
    if request.method == 'POST':
        if _login_locked(real_ip()):
            return login_form('<b style="color:#d33">Временно заблокировано (попробуйте позже)</b>')
        if request.form.get('pass') == STATS_PASSWORD:
            _clear_login_fails(real_ip())
            return _render_stats()
        _record_login_fail(real_ip())
        if _login_locked(real_ip()):
            send_tg(f'<b>🚫 Блокировка входа в статистику</b>\nIP: {real_ip()}')
        return login_form('<b style="color:#d33">Неверный пароль</b>')
    if request.args.get('key') == DIAG_KEY or request.args.get('pass') == STATS_PASSWORD:
        if request.args.get('pass') == STATS_PASSWORD:
            purge = request.args.get('purge')
            if purge == 'test-leads':
                purge_test_leads()
            elif purge == 'ip':
                purge_by_ip(request.args.get('prefix', ''))
            elif purge == 'lead':
                idx = request.args.get('idx')
                marker = request.args.get('marker')
                removed, info = purge_lead(idx=idx, marker=marker)
                return _render_stats(extra='Удалено лидов: %d' % removed + (' (%s)' % info if info else ''))
        return _render_stats()
    return login_form('')

def login_form(error=''):
    return f'''<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Вход в статистику</title>
<style>
* {{ margin:0; padding:0; box-sizing:border-box; }}
body {{ font-family:Arial,Helvetica,sans-serif; background:#f5f5f5; color:#222; padding:20px; display:flex; align-items:center; justify-content:center; min-height:100vh; }}
.login {{ background:#fff; padding:32px; border-radius:10px; box-shadow:0 1px 4px rgba(0,0,0,0.12); width:100%; max-width:340px; text-align:center; }}
.login h1 {{ font-size:1.2rem; margin-bottom:16px; color:#333; }}
.login input {{ width:100%; padding:12px; font-size:1.1rem; border:1px solid #ccc; border-radius:6px; margin-bottom:12px; text-align:center; letter-spacing:0.15em; }}
.login button {{ width:100%; padding:12px; background:#2563eb; color:#fff; border:none; border-radius:6px; font-size:1rem; cursor:pointer; }}
.login button:hover {{ background:#1d4ed8; }}
.login .err {{ margin-bottom:12px; }}
.login .note {{ margin-top:14px; font-size:0.8rem; color:#888; }}
</style>
</head>
<body>
<form class="login" method="post">
<h1>&#x1f512; Вход в статистику</h1>
<div class="err">{error}</div>
<input type="password" name="pass" placeholder="Пароль" autofocus required>
<button type="submit">Войти</button>
<p class="note">Доступ только для владельца сайта</p>
</form>
</body>
</html>'''

def _render_stats(extra=''):
    visits = load_visits()
    real_visits = [v for v in visits if not is_internal(v.get('ip', ''))]
    human_visits = [v for v in real_visits if not is_cloud_seen(v.get('ip', ''))]
    cloud_visits = [v for v in real_visits if is_cloud_seen(v.get('ip', ''))]
    total = len(visits)
    real_total = count_sessions(human_visits)
    today_str = date.today().isoformat()
    today_count = count_sessions(visits, since=today_str)
    today_real = count_sessions(human_visits, since=today_str)
    unique_days = len(set(v['date'][:10] for v in visits))
    unique_ips = len(set(v['ip'] for v in visits))
    real_ips = len(set(v['ip'] for v in human_visits))
    bot_hits = load_bot_hits()
    today_str_bot = date.today().isoformat()
    bot_today = sum(1 for b in bot_hits if b['date'].startswith(today_str_bot))
    bot_ips = len(set(b['ip'] for b in bot_hits))
    bot_cloud_today = sum(1 for b in bot_hits
                          if b['date'].startswith(today_str_bot) and b.get('kind') == 'cloud-ip')

    page_counts = Counter(v.get('page', '/') for v in visits)

    rows = ''
    for v in reversed(visits[-50:]):
        d = v['date'][:19].replace('T', ' ')
        page = html.escape(v.get('page', '/'))
        dev = html.escape(v.get('device', ''))
        ip = html.escape(v.get('ip', ''))
        internal_tag = ' 🔒' if is_internal(v.get('ip', '')) else ''
        cloud_tag = ' ☁️' if is_cloud_seen(v.get('ip', '')) else ''
        ua = html.escape((v.get('ua', '') or '')[:90])
        rows += f'''<tr>
            <td>{d}</td>
            <td>{page}</td>
            <td>{dev}</td>
            <td>{ip}{internal_tag}{cloud_tag}</td>
            <td>{ua}</td>
        </tr>'''

    page_rows = ''
    for p, c in page_counts.most_common():
        page_rows += f'<tr><td>{html.escape(p)}</td><td>{c}</td></tr>'

    device_rows = ''
    for d, c in sorted(Counter(v.get('device', 'unknown') for v in visits).items()):
        device_rows += f'<tr><td>{html.escape(d)}</td><td>{c}</td></tr>'

    lead_rows = ''
    if extra:
        parts.append('<p style="color:green;font-weight:bold">%s</p>' % extra)
    for lead in reversed(load_leads()[-20:]):
        d = lead['date'][:19].replace('T', ' ')
        name = lead.get('name', '')
        phone = lead.get('phone', '')
        email = lead.get('email', '')
        msg = lead.get('message', '')
        ip = lead.get('ip', '')
        contact_info = ' | '.join(filter(None, [name, phone, email]))
        lead_rows += f'<tr><td>{d}</td><td>{html.escape(contact_info)}</td><td>{html.escape(msg)}</td><td>{ip}</td></tr>'

    bot_rows = ''
    for b in reversed(bot_hits[-50:]):
        d = b['date'][:19].replace('T', ' ')
        bpage = html.escape(b.get('page', '/'))
        bip = html.escape(b.get('ip', ''))
        bua = html.escape((b.get('ua', '') or '')[:80])
        bot_rows += f'<tr><td>{d}</td><td>{bpage}</td><td>{bip}</td><td>{bua}</td></tr>'

    ga4_users, ga4_views, ga4_new, ga4_pages = get_ga4_metrics()
    ga4_block = ''
    if ga4_users is not None:
        ga4_page_rows = ''
        for path, views, users in ga4_pages:
            ga4_page_rows += f'<tr><td>{path}</td><td>{views}</td><td>{users}</td></tr>'
        ga4_block = f'''
<h2>&#x1f4e1; Google Analytics (за последние 30 минут)</h2>
<div class="stats">
    <div class="card"><div class="num">{ga4_users}</div><div class="label">Пользователи</div></div>
    <div class="card"><div class="num">{ga4_views}</div><div class="label">Просмотры</div></div>
    <div class="card"><div class="num">{ga4_new}</div><div class="label">Новые</div></div>
</div>
<table><thead><tr><th>Страница</th><th>Просмотры</th><th>Пользователи</th></tr></thead><tbody>{ga4_page_rows}</tbody></table>'''

    return f'''<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Статистика WebStudio</title>
<style>
* {{ margin:0; padding:0; box-sizing:border-box; }}
body {{ font-family:Arial,Helvetica,sans-serif; background:#f5f5f5; color:#222; padding:20px; line-height:1.5; }}
h1 {{ font-size:1.4rem; margin-bottom:16px; color:#333; }}
.stats {{ display:flex; gap:12px; flex-wrap:wrap; margin-bottom:20px; }}
.card {{ background:#fff; padding:14px 20px; border-radius:8px; box-shadow:0 1px 3px rgba(0,0,0,0.1); flex:1; min-width:120px; text-align:center; }}
.card .num {{ font-size:1.6rem; font-weight:bold; color:#2563eb; }}
.card .label {{ font-size:0.8rem; color:#666; margin-top:2px; }}
.card.green .num {{ color:#16a34a; }}
.card.orange .num {{ color:#ea580c; }}
.card.red .num {{ color:#d33; }}
h2 {{ font-size:1.1rem; margin:20px 0 10px; color:#444; }}
table {{ width:100%; border-collapse:collapse; background:#fff; border-radius:8px; overflow:hidden; box-shadow:0 1px 3px rgba(0,0,0,0.1); }}
th, td {{ padding:8px 12px; text-align:left; border-bottom:1px solid #eee; font-size:0.88rem; }}
th {{ background:#f8f9fa; color:#555; font-weight:600; }}
tr:hover {{ background:#f0f7ff; }}
a {{ color:#2563eb; text-decoration:none; }}
a:hover {{ text-decoration:underline; }}
</style>
</head>
<body>
<h1>&#x1f4ca; Статистика WebStudio</h1>
<div class="stats">
    <div class="card green"><div class="num">{today_real}</div><div class="label">Реальных сегодня</div></div>
    <div class="card"><div class="num">{real_total}</div><div class="label">Реальных всего</div></div>
    <div class="card"><div class="num">{real_ips}</div><div class="label">Уникальных IP</div></div>
    <div class="card"><div class="num">{unique_days}</div><div class="label">Дней в записи</div></div>
</div>
<div class="stats">
    <div class="card orange"><div class="num">{total}</div><div class="label">Всего хитов (загрузок)</div></div>
    <div class="card"><div class="num">{today_count}</div><div class="label">Сегодня всего</div></div>
    <div class="card red"><div class="num">{len(bot_hits)}</div><div class="label">Ботов всего</div></div>
    <div class="card red"><div class="num">{bot_today}</div><div class="label">Ботов сегодня</div></div>
    <div class="card red"><div class="num">{bot_ips}</div><div class="label">IP ботов</div></div>
    <div class="card red"><div class="num">{bot_cloud_today}</div><div class="label">Датацентров сегодня</div></div>
    <div class="card red"><div class="num">{len(cloud_visits)}</div><div class="label">Датацентров всего</div></div>
    <div class="card"><div class="num">
        <a href="https://metrica.yandex.com/dashboard?id=109350815" target="_blank">&#x2197;</a>
    </div><div class="label">Яндекс.Метрика</div></div>
</div>
{ga4_block}
<h2>&#x1f4cc; Посещения по страницам</h2>
<table><thead><tr><th>Страница</th><th>Визитов</th></tr></thead><tbody>{page_rows}</tbody></table>

<h2>&#x1f4f1; По устройствам</h2>
<table><thead><tr><th>Тип</th><th>Визитов</th></tr></thead><tbody>{device_rows}</tbody></table>

<h2>&#x1f4e8; Заявки</h2>
<table><thead><tr><th>Дата</th><th>Контакты</th><th>Сообщение</th><th>IP</th></tr></thead><tbody>{lead_rows}</tbody></table>

<h2>&#x1f41e; Последние заблокированные боты</h2>
<table><thead><tr><th>Дата</th><th>Страница</th><th>IP</th><th>User-Agent</th></tr></thead><tbody>{bot_rows}</tbody></table>

<h2>&#x1f4c4; Последние 50 визитов</h2>
<table><thead><tr><th>Дата</th><th>Страница</th><th>Устройство</th><th>IP</th><th>User-Agent</th></tr></thead><tbody>{rows}</tbody></table>
<p style="color:#888;font-size:0.8rem;margin-top:8px">🔒 — внутренний IP (мониторинг), не учитывается в &laquo;Реальных&raquo;. ☁️ — IP из датацентра (хостинг, а не человек).</p>
</body>
</html>'''

send_tg(f'<b>🔄 Сервер запущен</b>\n{datetime.utcnow().strftime("%d.%m.%Y %H:%M")}')
threading.Thread(target=health_check, daemon=True).start()
threading.Thread(target=warm_cloud_cache, daemon=True).start()



