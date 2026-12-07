"""Карусели в Instagram @shoot.kin (с 07.12.2026): кейсы реальных проектов Артема в упаковке Moodslate.

Очередь queue-ig/<номер>-<id>/post.json:
  {"caption": "...", "from": "queue-moodslate/002-cinque", "images": ["01.jpg", ...]}
  {"caption": "...", "from": "queue-moodslate/002-cinque", "media": ["01.mp4", "02.jpg", ...]}
Картинки лежат в папке другой очереди (поле from) и уходят в Instagram по raw-ссылкам этого репозитория.
Поле media (с 07.12.2026, полные разборы кейсов): кадры и видео по порядку. У каждого NN.mp4 рядом обложка
NN-poster.jpg: если Instagram не примет ролик, в карусель уйдёт она.

Ключ: секрет IG_ACCESS_TOKEN (Instagram API с входом через Instagram, права instagram_business_basic и
instagram_business_content_publish). Живёт 60 дней; publish_ig.py --refresh продлевает его (печатает новый, кладёт
его в секрет Артем). Без ключа робот пишет «нет ключа» и выходит без ошибки.

Instagram пост через API не удаляет, поэтому повтор опасен. Порядок: контейнер карусели создан → его id
записан в state как pending → публикация → state done. Если прошлый запуск оборвался на pending, робот сперва
смотрит статус контейнера: PUBLISHED значит пост уже вышел, второй раз не публикуем.

  python3 publish_ig.py --dry                 # что ушло бы следующим
  python3 publish_ig.py --dry --id 001-cinque  # конкретный пост
  python3 publish_ig.py                        # публикация (в GitHub Actions)
  python3 publish_ig.py --whoami               # чей ключ: должен быть @shoot.kin
"""
import calendar, json, os, sys, time, pathlib, urllib.request, urllib.parse, urllib.error

VERSION = os.environ.get('IG_API_VERSION', 'v26.0')   # последняя в списке версий Meta на 07.12.2026
BASE = f'https://graph.instagram.com/{VERSION}'
HERE = pathlib.Path(__file__).parent
RAW = os.environ.get('RAW_BASE', 'https://raw.githubusercontent.com/shutckin/slowframes-threads/main')
TOKEN = os.environ.get('IG_ACCESS_TOKEN', '')
DRY = '--dry' in sys.argv
FORCE = '--force' in sys.argv or '--id' in sys.argv
QDIR = HERE/'queue-ig'
STATE = HERE/'state/published-ig.json'
DAYS = float(os.environ.get('IG_INTERVAL_DAYS') or 3)   # раз в три дня; меняется здесь
SLACK_DAYS = 0.25
MAX_CAPTION = 2200      # лимит подписи Instagram
MAX_TAGS = 30           # лимит хэштегов
MAX_CAROUSEL = 10       # в карусели Instagram от 2 до 10 кадров
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_VIDEO_BYTES = 90 * 1024 * 1024    # GitHub не хранит файлы больше 100 МБ
ACCOUNT = os.environ.get('IG_ACCOUNT', 'shoot.kin')   # ключ от чужого аккаунта (например, eastridecc) не публикует

def arg(name, default=None):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default

def call(path, params, method='GET', base=BASE):
    params = {**params, 'access_token': TOKEN}
    data = urllib.parse.urlencode(params).encode()
    url = f'{base}{path}'
    req = urllib.request.Request(f'{url}?{data.decode()}' if method == 'GET' else url,
                                 data=None if method == 'GET' else data, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as r: j = json.load(r)
    except urllib.error.HTTPError as e:
        raise SystemExit(f'instagram {path}: {e.code} {e.read().decode()[:300]}')
    if 'error' in j: raise SystemExit(f"instagram {path}: {j['error'].get('message')}")
    return j

def load():
    return json.loads(STATE.read_text()) if STATE.exists() else {}

def save(done):
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(done, ensure_ascii=False, indent=1))

def stamp():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())

def days_since_last(done):
    times = [v['at'] for v in done.values() if v.get('at') and v.get('status') == 'done']
    if not times: return None
    return (time.time() - calendar.timegm(time.strptime(max(times), '%Y-%m-%dT%H:%M:%SZ'))) / 86400

def pick(done):
    if '--id' in sys.argv: return arg('--id')
    names = sorted(p.name for p in (QDIR.iterdir() if QDIR.exists() else []) if (p/'post.json').exists())
    return next((d for d in names if done.get(d, {}).get('status') != 'done'), None)

def check(pid, post):
    """Подпись и картинки подходят Instagram; картинки лежат внутри репозитория."""
    caption = post.get('caption') or ''
    if not caption.strip(): raise SystemExit(f'{pid}: пустая подпись (поле caption)')
    if len(caption) > MAX_CAPTION: raise SystemExit(f'{pid}: подпись {len(caption)} знаков, лимит {MAX_CAPTION}')
    tags = sum(1 for w in caption.split() if w.startswith('#'))
    if tags > MAX_TAGS: raise SystemExit(f'{pid}: хэштегов {tags}, лимит {MAX_TAGS}')
    src = str(post.get('from') or '')
    folder = (HERE/src).resolve()
    if not src or HERE.resolve() not in folder.parents: raise SystemExit(f'{pid}: поле from должно вести в папку репозитория')
    if post.get('images') and post.get('media'): raise SystemExit(f'{pid}: images и media вместе не ставят')
    items = post.get('media') or post.get('images') or []
    if not 2 <= len(items) <= MAX_CAROUSEL: raise SystemExit(f'{pid}: в карусели Instagram 2-10 кадров, а их {len(items)}')
    for name in items:
        if is_video(name):
            check_file(pid, folder, src, name, ('.mp4', '.mov'), MAX_VIDEO_BYTES)
            name = poster_of(name)
        check_file(pid, folder, src, name, ('.jpg', '.jpeg'), MAX_IMAGE_BYTES)
    return caption, [f'{RAW}/{src}/{n}' for n in items]

def check_file(pid, folder, src, name, types, limit):
    f = folder/name
    if '/' in name or not f.is_file(): raise SystemExit(f'{pid}: нет файла {src}/{name}')
    if f.suffix.lower() not in types: raise SystemExit(f'{pid}: {name}: Instagram берёт здесь только {", ".join(types)}')
    if f.stat().st_size > limit: raise SystemExit(f'{pid}: {name} больше {limit // 2**20} МБ')

def is_video(name):
    return name.lower().endswith(('.mp4', '.mov'))

def poster_of(url):
    return url.rsplit('.', 1)[0] + '-poster.jpg'

def carousel_items(ig, urls):
    """Элементы карусели: сначала создаём все, потом ждём каждый (видео Instagram готовит дольше).
    Видео, которое Instagram не принял, заменяется обложкой NN-poster.jpg, и пост всё равно выходит."""
    def item(u):
        p = {'media_type': 'VIDEO', 'video_url': u} if is_video(u) else {'image_url': u}
        return call(f'/{ig}/media', {**p, 'is_carousel_item': 'true'}, 'POST')['id']
    def poster(u, why):
        print(f'видео {u.rsplit("/", 1)[-1]} Instagram не принял ({why}), вместо него обложка')
        c = item(poster_of(u)); wait_ready(c); return c
    made = []
    for u in urls:
        try: made.append((u, item(u), ''))
        except SystemExit as e:
            if not is_video(u): raise
            made.append((u, None, str(e)))
    children = []
    for u, cid, err in made:
        if cid is None: children.append(poster(u, err)); continue
        try:
            wait_ready(cid); children.append(cid)
        except SystemExit as e:
            if not is_video(u): raise
            children.append(poster(u, e))
    return children

def wait_ready(cid):
    """Instagram готовит контейнер асинхронно: ждём FINISHED."""
    for delay in (5, 10, 15, 30, 60, 60, 60, 60):
        time.sleep(delay)
        code = call(f'/{cid}', {'fields': 'status_code'}).get('status_code')
        if code == 'FINISHED': return
        if code in ('ERROR', 'EXPIRED'): raise SystemExit(f'контейнер {cid}: {code}')
    raise SystemExit(f'контейнер {cid} не готов за 5 минут')

def finish_pending(ig, pid, rec, done):
    """Прошлый запуск оборвался после создания контейнера: решаем по его статусу, не публикуя вслепую."""
    code = call(f"/{rec['container']}", {'fields': 'status_code'}).get('status_code')
    if code == 'PUBLISHED':
        done[pid] = {**rec, 'status': 'done', 'at': rec.get('at') or stamp(), 'note': 'вышел в прошлый запуск'}
        save(done); print(f'{pid}: уже опубликован в прошлый запуск, повтор не нужен'); return True
    if code == 'FINISHED':
        return publish(ig, pid, rec['container'], done)
    print(f"{pid}: старый контейнер {rec['container']} в статусе {code}, собираю заново")
    return False

def already_posted(ig, pid, caption, done):
    """Сверка с самой лентой, а не с state: если пуш state сорвался (как 23.09.2026 в Threads),
    пост с такой же первой строкой подписи среди последних уже есть, и второй раз он не выйдет."""
    head = caption.strip().splitlines()[0].strip()
    for m in call(f'/{ig}/media', {'fields': 'caption,permalink,timestamp', 'limit': 25}).get('data', []):
        if (m.get('caption') or '').strip().startswith(head):
            done[pid] = {'status': 'done', 'media': m.get('id'), 'permalink': m.get('permalink', ''),
                         'at': stamp(), 'note': 'найден в ленте, повтор не нужен'}
            save(done); print(f"{pid}: уже есть в ленте ({m.get('permalink', '')}), повтор не нужен")
            return True
    return False

def publish(ig, pid, cid, done):
    media = call(f'/{ig}/media_publish', {'creation_id': cid}, 'POST')['id']
    link = call(f'/{media}', {'fields': 'permalink'}).get('permalink', '')
    done[pid] = {'status': 'done', 'container': cid, 'media': media, 'permalink': link, 'at': stamp()}
    save(done); print('опубликовано:', link)
    return True

def refresh():
    """Продлить ключ ещё на 60 дней (раньше чем через сутки после выдачи Instagram не продлевает).
    Только на своём Маке: в Actions новый ключ попал бы в публичный лог. Ключ не печатается, а ложится в файл."""
    if os.environ.get('GITHUB_ACTIONS'): raise SystemExit('--refresh только на своём компьютере, не в GitHub Actions')
    j = call('/refresh_access_token', {'grant_type': 'ig_refresh_token'}, base='https://graph.instagram.com')
    out = pathlib.Path.home()/'.config/slowframes-threads/ig-token'
    out.parent.mkdir(parents=True, exist_ok=True)
    out.touch(mode=0o600); out.chmod(0o600); out.write_text(j['access_token'])
    print(f"новый ключ на {int(j.get('expires_in', 0)) // 86400} дн. лежит в {out}\n"
          f"в секрет: gh secret set IG_ACCESS_TOKEN -R shutckin/slowframes-threads < {out}")

def whoami():
    """Проверка ключа: чей аккаунт и какого он типа (нужен профессиональный)."""
    j = call('/me', {'fields': 'username,account_type,media_count'})
    print(f"ключ от @{j.get('username')}, тип {j.get('account_type')}, постов {j.get('media_count')}")

def main():
    if '--refresh' in sys.argv: return refresh()
    if '--whoami' in sys.argv: return whoami()
    done = load()
    if (QDIR/'PAUSED').exists() and '--id' not in sys.argv and not DRY: print('очередь instagram на паузе'); return
    pid = pick(done)
    if not pid: print('очередь instagram пуста'); return
    gap = days_since_last(done)
    if gap is not None and gap < DAYS - SLACK_DAYS and not FORCE:
        print(f'instagram: рано, с прошлой публикации {gap:.1f} дн., интервал {DAYS:g}; следующий {pid}'); return
    post = json.loads((QDIR/pid/'post.json').read_text())
    caption, urls = check(pid, post)
    print(f'instagram / {pid}: карусель из {len(urls)}\n{caption}\n---')
    if DRY:
        for u in urls: print(' ', u)
        print(f'знаков {len(caption)} из {MAX_CAPTION}')
        if TOKEN: whoami()   # холостой прогон с ключом заодно показывает, чей он
        return
    if not TOKEN: print('instagram: нет ключа IG_ACCESS_TOKEN, пропускаю'); return
    me = call('/me', {'fields': 'user_id,username'})
    who, ig = me.get('username'), me.get('user_id')
    if not ig: raise SystemExit('instagram: /me не вернул user_id')
    if who != ACCOUNT: raise SystemExit(f'instagram: ключ от @{who}, а публикуем только в @{ACCOUNT}')
    rec = done.get(pid, {})
    if already_posted(ig, pid, caption, done): return
    if rec.get('status') == 'pending' and finish_pending(ig, pid, rec, done): return
    children = carousel_items(ig, urls)
    cid = call(f'/{ig}/media', {'media_type': 'CAROUSEL', 'children': ','.join(children), 'caption': caption}, 'POST')['id']
    wait_ready(cid)
    # Отметка до публикации: если ответ на публикацию потеряется, следующий запуск не выложит пост второй раз
    done[pid] = {'status': 'pending', 'container': cid, 'at': stamp()}
    save(done)
    publish(ig, pid, cid, done)

if __name__ == '__main__':
    main()
