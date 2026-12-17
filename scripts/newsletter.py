#!/usr/bin/env python3
"""SciVigil weekly newsletter, made by script only (no AI). Facts from the site's checked write-ups, each linked to its source.

  python scripts/newsletter.py collect          add this refresh's stories to the week's pool (run_refresh calls it)
  python scripts/newsletter.py build [--date D] build the issue           -> work/newsletter/D/email.html, email.txt, issue.json
  python scripts/newsletter.py draft [--date D] build, then save it as an unsent draft in Kit (needs the Kit API key)
  python scripts/newsletter.py auto  [--date D] send if autosend is on, otherwise save a draft (the schedule uses this)
  python scripts/newsletter.py send  [--date D] build, then schedule it in Kit for Sunday 5:00 AM PT.
                                                Only runs when scripts/newsletter_autosend.txt says yes (Tommy's call).
Last line: NEWSLETTER_OK ... or NEWSLETTER_FAILED ...  (exit 0 / 1)
Kit API key: env SV_KIT_API_KEY, or the file ~/.scivigil/kit_api_key (never in the repo).
"""
import datetime, html, json, os, re, subprocess, sys, urllib.request
from zoneinfo import ZoneInfo
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import writer  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, 'data'); WORK = os.path.join(ROOT, 'work')
POOL = os.path.join(WORK, 'newsletter_pool.json')
SITE = 'https://ciber101.github.io/SciVigilance.github.io/'
YT = 'https://www.youtube.com/@ciberaifacts'
ORANGE, NAVY = '#ff6a00', '#0a1024'
SIDE_W = int(os.environ.get('SV_NL_SIDE_W', '300'))   # side picture width in px; the story column is 536 px
PAGES = {'space': 'news.html', 'ai': 'ai.html', 'robots': 'robots.html'}
SECTIONS = [('space', 'Space and science', ('science_stories.json',), ('Space', 'Physics', 'Earth', 'Biology', 'Health', 'Tech'), 3),
            ('ai', 'AI', ('ai_stories.json',), ('AI',), 2), ('robots', 'Robotics', ('robot_stories.json',), ('Robots',), 2)]


def jload(p, d=None):
    try: return json.load(open(p, encoding='utf-8'))
    except Exception: return d


def jsave(p, o):
    os.makedirs(os.path.dirname(p), exist_ok=True); json.dump(o, open(p, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)


def today_pt():
    try:
        from zoneinfo import ZoneInfo
        return datetime.datetime.now(ZoneInfo('America/Los_Angeles')).date()
    except Exception:
        return (datetime.datetime.utcnow() - datetime.timedelta(hours=8)).date()


# ------------------------------------------------------------------ pool: everything the site showed this week
def collect():
    pool = jload(POOL, {'stories': {}, 'links': {}})
    summ = jload(os.path.join(DATA, 'summaries.json'), {}) or {}
    n = 0
    for f in ('top_stories.json', 'science_stories.json', 'ai_stories.json', 'robot_stories.json'):
        for s in (jload(os.path.join(DATA, f), {}) or {}).get('stories', []):
            k = s['title']
            if k not in pool['stories']: n += 1
            pool['stories'][k] = dict(s, top=f == 'top_stories.json' or pool['stories'].get(k, {}).get('top', False))
    lat = jload(os.path.join(DATA, 'latest.json'), {}) or {}
    for sec, key in (('space', 'articles'), ('ai', 'ai'), ('robots', 'robots')):
        for a in lat.get(key, []):
            s = (summ.get(a.get('url')) or {}).get('s', '')
            if a.get('url') in pool['links'] and not pool['links'][a['url']].get('image') and str(a.get('image', '')).startswith('https://'):
                pool['links'][a['url']]['image'] = a['image']
            if a.get('url') and (a['url'] not in pool['links'] or s):
                pool['links'][a['url']] = {'title': a['title'], 'source': a.get('source', ''), 'date': a.get('date', ''),
                                           'sec': sec, 'tags': a.get('tags', []), 'summary': s, 'rank': a.get('rank', 99),
                                           'image': a.get('image') if str(a.get('image', '')).startswith('https://') else ''}
    cut = (today_pt() - datetime.timedelta(days=10)).isoformat()
    pool['stories'] = {k: v for k, v in pool['stories'].items() if v.get('date', '') >= cut}
    pool['links'] = {k: v for k, v in pool['links'].items() if v.get('date', '') >= cut}
    jsave(POOL, pool)
    return n


def from_git_history(days=8):
    """Fill the pool from the repo's own history, so the first issue isn't empty."""
    r = subprocess.run(['git', 'log', f'--since={days}.days', '--format=%H', '--', 'data/latest.json', 'data/top_stories.json'],
                       cwd=ROOT, capture_output=True, text=True)
    pool = jload(POOL, {'stories': {}, 'links': {}})
    for h in r.stdout.split()[:40]:
        for f in ('top_stories.json', 'science_stories.json', 'ai_stories.json', 'robot_stories.json'):
            o = subprocess.run(['git', 'show', f'{h}:data/{f}'], cwd=ROOT, capture_output=True, text=True, encoding='utf-8')
            try: d = json.loads(o.stdout)
            except Exception: continue
            for s in d.get('stories', []):
                pool['stories'].setdefault(s['title'], dict(s, top=f == 'top_stories.json'))
    jsave(POOL, pool)


# ------------------------------------------------------------------ build
# links that are not news: a question headline (a take), advice, a call for entries, a customer story (Dec 17 draft)
NOT_NEWS = re.compile(r"\?\s|\?$|^how to\b|\bcall for\b|\btips\b|/customer-stories/|\bopinion\b|\bwebinar\b|\bpodcast\b|\bepisode\b|\bbest of\b|\bworst\b", re.I)


# a site's own teaser can carry its view ('extraordinary survival strategy', 'the editor would like to see'):
# such sentences are left out of the link lists, and so is a sentence said twice (Dec 17 draft, ABB)
TEASER_VIEW = re.compile(r"\b(extraordinar\w*|mysterious|strange|surprising\w*|would like|might look|wheels are in motion|"
                         r"potentially|could launch|cool|fun|weird|bizarre|stunning|wild|unusual)\b", re.I)


SITE_BLURB = re.compile(r"fact-checked|never generated by AI|\bsubscribe\b|\bnewsletter\b|appeared first on|\bsponsored\b", re.I)


def clean_summary(t):
    out = []
    for x in writer.sentences(re.sub(r'\s+', ' ', t or '')):
        w = set(re.findall(r'\w+', x.lower()))
        if any(len(w & set(re.findall(r'\w+', y.lower()))) >= 0.8 * len(w) for y in out): continue   # said twice
        if not writer.fact_only(x) or TEASER_VIEW.search(x) or SITE_BLURB.search(x): continue
        if out and len(' '.join(out + [x]).split()) > 45: break   # a short note, the full story is one click away
        out.append(x)
        if len(out) == 2: break
    return ' '.join(out).strip()


def pick(pool, end):
    start = (end - datetime.timedelta(days=7)).isoformat(); end_s = end.isoformat()
    week = [s for s in pool['stories'].values() if start <= s.get('date', '') <= end_s and s.get('paragraphs')]
    chosen, used = {}, set()
    for sec, _, _, tags, n in SECTIONS:
        c = sorted([s for s in week if s.get('tag') in tags and s['title'] not in used],
                   key=lambda s: (s.get('top', False), sec == 'space' and s.get('tag') == 'Space', s.get('date', '')), reverse=True)[:n]
        chosen[sec] = c; used.update(s['title'] for s in c)
    links = {}
    # Dec 17: a featured story's own article came back in the link list under its site title ('Exomoons found orbiting ...')
    feat = {str(x.get('url', '')).rstrip('/') for c in chosen.values() for st in c for x in (st.get('sources') or []) if isinstance(x, dict)}
    for sec, *_ in SECTIONS:
        ls = [dict(l, url=u) for u, l in pool['links'].items() if l['sec'] == sec and start <= l.get('date', '') <= end_s
              and not any(_same(l['title'], t) for t in used) and u.rstrip('/') not in feat and not NOT_NEWS.search(l['title'] + ' ' + u) and not TEASER_VIEW.search(l['title'])]
        ls.sort(key=lambda l: (bool(l.get('summary')), -l.get('rank', 99), l.get('date', '')), reverse=True)
        out, srcs = [], {}
        for l in ls: l['summary'] = clean_summary(l.get('summary', ''))
        for l in ls:
            if srcs.get(l['source'], 0) >= 2: continue
            srcs[l['source']] = srcs.get(l['source'], 0) + 1; out.append(l)
            if len(out) >= 4: break
        links[sec] = out
    return chosen, links


def _same(a, b):
    wa, wb = set(re.findall(r'[a-z0-9]{4,}', a.lower())), set(re.findall(r'[a-z0-9]{4,}', b.lower()))
    return len(wa & wb) / max(1, min(len(wa), len(wb))) > 0.5


def fmt_day(d):
    return f"{d.strftime('%b')} {d.day}"


def shorts_week(end):
    start = (end - datetime.timedelta(days=7)).isoformat()
    return [s for s in (jload(os.path.join(DATA, 'shorts.json'), {}) or {}).get('shorts', []) if s.get('date', '')[:10] >= start][:6]


def clean_short_title(t): return re.sub(r'\s*#\w+', '', t).strip()


def e(s): return html.escape(s or '', quote=True)


def middle(paragraphs, img, lift=25):
    """Paragraph HTML with the side picture placed so it sits beside the middle of the story, not the top.
    The picture is about 25 words of narrow column tall from its centre to its top, so it starts that far
    before the halfway point. It goes in between sentences, never inside one."""
    parts = [writer.sentences(p) or [p] for p in paragraphs]
    total = sum(len(x.split()) for ps in parts for x in ps)
    target, seen, best = max(0, total / 2 - lift), 0, (0, 0, total)
    for i, ps in enumerate(parts):
        for j, x in enumerate(ps):
            d = abs(seen - target) - (8 if j == 0 else 0)   # a paragraph break reads better, so it wins close calls
            if d < best[2]: best = (i, j, d)
            seen += len(x.split())
    bi, bj, _ = best
    out = []
    for i, ps in enumerate(parts):
        if i == bi and bj:
            out.append(f'<p style="margin:0;">{e(" ".join(ps[:bj]))}</p>{img}<p style="margin:0 0 10px;">{e(" ".join(ps[bj:]))}</p>')
        else:
            out.append((img if i == bi else '') + f'<p style="margin:0 0 10px;">{e(" ".join(ps))}</p>')
    return ''.join(out)


def render(issue):
    """Email-safe HTML: one 600px table, inline styles, no scripts, no web fonts."""
    F = "font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;"
    out = [f'<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
           '<style>@media only screen and (max-width:480px){.sv-side{float:none!important;width:100%!important;margin:10px 0 12px!important}'
           '.sv-side img{width:100%!important;height:auto!important}.sv-pad{padding-left:18px!important;padding-right:18px!important}}</style>'
           f'<title>{e(issue["subject"])}</title></head><body style="margin:0;padding:0;background:#eef0f4;">',
           f'<div style="display:none;max-height:0;overflow:hidden;">{e(issue["preview"])}</div>',
           '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#eef0f4;"><tr><td align="center" style="padding:24px 12px;">',
           '<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="width:100%;max-width:600px;background:#ffffff;border-radius:14px;overflow:hidden;">',
           f'<tr><td style="background:{NAVY};padding:28px 32px;{F}">'
           f'<div style="font-size:22px;font-weight:800;letter-spacing:1px;color:#ffffff;">SCIVIGIL <span style="color:{ORANGE};">WEEKLY</span></div>'
           f'<div style="font-size:14px;color:#c9cfdc;margin-top:6px;">{e(issue["range"])} · Space, science, AI and robotics</div></td></tr>',
           f'<tr><td style="padding:24px 32px 4px;{F}font-size:16px;line-height:1.55;color:#1d2230;">{e(issue["intro"])}</td></tr>']
    for sec in issue['sections']:
        if not sec['stories'] and not sec['links']: continue
        page = sec.get('page') or SITE
        out.append(f'<tr><td class="sv-pad" style="padding:22px 32px 0;{F}"><a href="{e(page)}" style="text-decoration:none;display:block;">'
                   f'<div style="font-size:12px;font-weight:800;letter-spacing:2px;color:{ORANGE};text-transform:uppercase;border-bottom:2px solid {ORANGE};'
                   f'padding-bottom:6px;">{e(sec["name"])}<span style="float:right;letter-spacing:0;text-transform:none;font-weight:700;">'
                   f'See it on SciVigil &rsaquo;</span></div></a></td></tr>')
        for s in sec['stories']:
            img = ''
            if s.get('image'):
                # Small picture on the right with the text wrapping round it. align="right" on a table is what Outlook honours;
                # the float is for everything else, and the media query puts it full width on narrow phones.
                img = (f'<table role="presentation" class="sv-side" align="right" width="{SIDE_W}" cellpadding="0" cellspacing="0" '
                       f'style="float:right;width:{SIDE_W}px;margin:4px 0 10px 18px;"><tr><td>'
                       f'<a href="{e(page)}"><img src="{e(s["image"])}" width="{SIDE_W}" alt="{e(s.get("alt", ""))}" '
                       f'style="width:{SIDE_W}px;height:auto;border-radius:8px;display:block;border:0;"></a>'
                       + (f'<div style="font-size:11px;line-height:1.4;color:#8a90a0;margin-top:4px;">Image: {e(s["credit"])}</div>' if s.get('credit') else '')
                       + '</td></tr></table>')
            paras = ''.join(f'<p style="margin:0 0 10px;">{e(p)}</p>' for p in s['paragraphs'])
            if img: paras, img = middle(s['paragraphs'], img), ''
            srcs = ' · '.join(f'<a href="{e(x["url"])}" style="color:{ORANGE};text-decoration:none;">{e(x["name"])}</a>' for x in s['sources'])
            out.append(f'<tr><td class="sv-pad" style="padding:16px 32px 6px;{F}">'
                       f'<div style="font-size:20px;font-weight:800;line-height:1.3;color:#10131c;margin-bottom:10px;">{e(s["title"])}</div>'
                       f'{img}<div style="font-size:15px;line-height:1.6;color:#2a3040;">{paras}</div>'
                       f'<div style="font-size:13px;color:#5b6272;clear:both;">Sources: {srcs}</div></td></tr>')
        if sec['links']:
            items = ''.join(f'<li style="margin:0 0 8px;"><a href="{e(l["url"])}" style="color:#10131c;font-weight:700;text-decoration:none;">{e(l["title"])}</a>'
                            f' <span style="color:#8a90a0;">({e(l["source"])})</span>'
                            + (f'<br><span style="color:#4a5160;">{e(l["summary"])}</span>' if l.get('summary') else '') + '</li>' for l in sec['links'])
            out.append(f'<tr><td class="sv-pad" style="padding:10px 32px 4px;{F}font-size:14px;line-height:1.5;"><div style="font-weight:800;color:#10131c;margin-bottom:8px;">'
                       f'Also this week</div><ul style="padding-left:18px;margin:0;">{items}</ul></td></tr>')
        out.append(f'<tr><td class="sv-pad" style="padding:8px 32px 6px;{F}font-size:14px;"><a href="{e(page)}" style="display:inline-block;'
                   f'background:{NAVY};color:#ffffff;font-weight:700;text-decoration:none;padding:9px 16px;border-radius:8px;">'
                   f'More {e(sec["name"].lower() if sec["id"] != "ai" else "AI")} on SciVigil &rsaquo;</a></td></tr>')
    if issue['shorts']:
        items = ''.join(f'<li style="margin:0 0 6px;"><a href="https://www.youtube.com/shorts/{e(s["id"])}" style="color:#10131c;text-decoration:none;">'
                        f'{e(clean_short_title(s["title"]))}</a></li>' for s in issue['shorts'])
        out.append(f'<tr><td style="padding:22px 32px 4px;{F}font-size:14px;line-height:1.5;"><div style="font-size:12px;font-weight:800;letter-spacing:2px;'
                   f'color:{ORANGE};text-transform:uppercase;border-bottom:2px solid {ORANGE};padding-bottom:6px;margin-bottom:10px;">This week\'s shorts</div>'
                   f'<ul style="padding-left:18px;margin:0;">{items}</ul></td></tr>')
    out.append(f'<tr><td style="padding:26px 32px 30px;{F}font-size:13px;line-height:1.6;color:#5b6272;">'
               f'Every story links to its source. Daily updates at <a href="{SITE}" style="color:{ORANGE};">SciVigil</a>, '
               f'shorts on <a href="{YT}" style="color:{ORANGE};">YouTube</a>, and posts on X at '
               f'<a href="https://x.com/SciVigil" style="color:{ORANGE};">@SciVigil</a>.</td></tr>')
    out.append('</table></td></tr></table></body></html>')
    return '\n'.join(out)


def text_version(issue):
    t = [f'SCIVIGIL WEEKLY · {issue["range"]}', '', issue['intro'], '']
    for sec in issue['sections']:
        if not sec['stories'] and not sec['links']: continue
        t += [sec['name'].upper(), '']
        for s in sec['stories']:
            t += [s['title'], ''] + [p + '\n' for p in s['paragraphs']] + ['Sources: ' + ', '.join(f"{x['name']} {x['url']}" for x in s['sources']), '']
        for l in sec['links']: t.append(f"- {l['title']} ({l['source']}) {l['url']}")
        if sec.get('page'): t += ['', f"More on SciVigil: {sec['page']}"]
        t.append('')
    if issue['shorts']:
        t += ["THIS WEEK'S SHORTS"] + [f"- {clean_short_title(s['title'])} https://www.youtube.com/shorts/{s['id']}" for s in issue['shorts']] + ['']
    t.append(f'Daily updates: {SITE}')
    return '\n'.join(t)


def build(date):
    end = date
    if not os.path.exists(POOL) or len((jload(POOL, {}) or {}).get('stories', {})) < 5: from_git_history()
    collect()
    pool = jload(POOL)
    chosen, links = pick(pool, end)
    n = sum(len(v) for v in chosen.values())
    if n < 3: raise SystemExit(f'NEWSLETTER_FAILED only {n} stories from the past 7 days')
    secs = []
    for sec, name, *_ in SECTIONS:
        stories = []
        for s in chosen[sec]:
            im = dict(s.get('image') or {})
            if not str(im.get('url', '')).startswith('https://'):
                for x in s.get('sources', []):
                    u = (pool['links'].get(x.get('url')) or {}).get('image')
                    if u: im = {'url': u, 'credit': x.get('name', ''), 'alt': s['title']}; break
            paras = [' '.join(x for x in writer.sentences(re.sub(r'\s+[—–]\s+', ', ', p)) if writer.fact_only(x) and not writer.FIRST_PERSON.search(x)) for p in s['paragraphs']]
            paras = [p for p in paras if len(p.split()) >= 12][:3]
            if not paras: continue
            stories.append({'title': s['title'], 'paragraphs': paras, 'sources': s.get('sources', [])[:3],
                            'image': im.get('url') if str(im.get('url', '')).startswith('https://') else '', 'credit': im.get('credit', ''), 'alt': im.get('alt', '')})
        secs.append({'id': sec, 'name': name, 'stories': stories, 'page': SITE + PAGES[sec],
                     'links': links[sec]})
    n = sum(len(x['stories']) for x in secs)
    if n < 3: raise SystemExit(f'NEWSLETTER_FAILED only {n} stories left after the facts-only check')
    start = end - datetime.timedelta(days=6)
    lead = (chosen['space'] or chosen['ai'] or chosen['robots'])[0]['title']
    subj = 'SciVigil Weekly: ' + (lead if len(lead) <= 70 else lead[:67].rsplit(' ', 1)[0] + '...')
    issue = {'date': end.isoformat(), 'range': f'{fmt_day(start)} to {fmt_day(end)}, {end.year}', 'subject': subj,
             'preview': '; '.join(s['title'] for v in chosen.values() for s in v[:1])[:140],
             'intro': f'{n} stories from the week of {fmt_day(start)} to {fmt_day(end)}, each with its sources.',
             'sections': secs, 'shorts': shorts_week(end)}
    d = os.path.join(WORK, 'newsletter', end.isoformat())
    os.makedirs(d, exist_ok=True)
    open(os.path.join(d, 'email.html'), 'w', encoding='utf-8').write(render(issue))
    open(os.path.join(d, 'email.txt'), 'w', encoding='utf-8').write(text_version(issue))
    jsave(os.path.join(d, 'issue.json'), issue)
    return issue, d


# ------------------------------------------------------------------ Kit
def kit_key():
    k = os.environ.get('SV_KIT_API_KEY', '').strip()
    p = os.path.join(os.path.expanduser('~'), '.scivigil', 'kit_api_key')
    if not k and os.path.exists(p): k = open(p, encoding='utf-8').read().strip()
    if not k: raise SystemExit('NEWSLETTER_FAILED no Kit API key (set SV_KIT_API_KEY or ~/.scivigil/kit_api_key)')
    return k


def kit_broadcast(issue, d, send_at=None):
    body = {'subject': issue['subject'], 'preview_text': issue['preview'], 'description': f"SciVigil Weekly {issue['date']}",
            'content': open(os.path.join(d, 'email.html'), encoding='utf-8').read(), 'public': False, 'send_at': send_at}
    req = urllib.request.Request('https://api.kit.com/v4/broadcasts', data=json.dumps(body).encode(), method='POST',
                                 headers={'Content-Type': 'application/json', 'Accept': 'application/json', 'X-Kit-Api-Key': kit_key()})
    r = json.loads(urllib.request.urlopen(req, timeout=60).read())
    b = r.get('broadcast', r)
    jsave(os.path.join(d, 'kit.json'), {'id': b.get('id'), 'send_at': b.get('send_at'), 'created': datetime.datetime.utcnow().isoformat()})
    return b.get('id')


def autosend_on():
    """Tommy's call (Dec 17: "send it by itself"). yes = the Sunday run sends, anything else = draft only."""
    f = os.path.join(ROOT, 'scripts', 'newsletter_autosend.txt')
    return os.path.exists(f) and open(f).read().strip().lower() == 'yes'


def main(argv):
    cmd = argv[0] if argv else ''
    date = today_pt()
    if '--date' in argv: date = datetime.date.fromisoformat(argv[argv.index('--date') + 1])
    try:
        if cmd == 'collect':
            print(f'NEWSLETTER_OK collected {collect()} new stories'); return 0
        if cmd == 'auto':
            # Send only on Sunday's run; any other run (a test, Run now on a weekday) saves a draft.
            now = datetime.datetime.now(ZoneInfo('America/Los_Angeles'))
            sunday_run = date == now.date() and date.weekday() == 6
            cmd = 'send' if autosend_on() and sunday_run else 'draft'
        if cmd not in ('build', 'draft', 'send'): print(__doc__); return 2
        d0 = os.path.join(WORK, 'newsletter', date.isoformat())
        if cmd in ('draft', 'send') and os.path.exists(os.path.join(d0, 'kit.json')):
            print(f'NEWSLETTER_OK already in Kit for {date} ({d0})'); return 0
        issue, d = build(date)
        n = sum(len(s['stories']) for s in issue['sections'])
        if cmd == 'build':
            print(f'NEWSLETTER_OK built {n} stories: {d}'); return 0
        if cmd == 'send':
            if not autosend_on():
                print('NEWSLETTER_FAILED autosend is off (scripts/newsletter_autosend.txt), saved nothing to Kit'); return 1
            five = datetime.datetime.combine(date, datetime.time(5, 0), ZoneInfo('America/Los_Angeles'))
            five = max(five, datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=5))   # a late run sends soon after
            send_at = five.astimezone(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
            bid = kit_broadcast(issue, d, send_at)
            print(f'NEWSLETTER_OK scheduled in Kit for {five.astimezone(ZoneInfo("America/Los_Angeles")):%I:%M %p} PT, broadcast {bid}'); return 0
        bid = kit_broadcast(issue, d)
        print(f'NEWSLETTER_OK draft saved in Kit, broadcast {bid}, not sent'); return 0
    except SystemExit as x:
        print(str(x) if str(x).startswith('NEWSLETTER_') else f'NEWSLETTER_FAILED {x}'); return 1
    except Exception as x:
        print(f'NEWSLETTER_FAILED {type(x).__name__}: {x}'); return 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
