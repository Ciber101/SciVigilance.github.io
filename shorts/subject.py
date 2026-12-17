"""What one narration line is about, and whether a picture or clip shows exactly that. Script only, no AI.

Tommy, Dec 16: every line has to show a picture or clip of what that line itself says ("for lagrange point of
roman it showed galaxies"). A line's subject, first that applies:
  other  a named thing in the line that isn't the story's main subject (James Webb Space Telescope, Hubble)
  thing  a thing you can see that the line names (nebulas, galaxy clusters, supernovas, a black hole, a volcano)
  place  a Lagrange point the line names (L2), or 'the location' / 'the orbit' in a story about one
  main   the story's main subject, when the line names it (Roman)
Sayers are never the subject: NASA in "NASA says", Space.com in "Space.com reported".
A picture shows the subject when its title names it (Webb or JWST for the James Webb Space Telescope).
"""
import difflib, re

SAY_AFTER = re.compile(r"^[\s'’s]*(?:officials?|managers?|scientists?|researchers?|engineers?|teams?|leaders?|staff|spokes\w+)?\s*"
                       r"(?:also\s+)?(?:says?|said|reported|reports|wrote|writes|announced|announces|stated|states|told|tells|"
                       r"noted|notes|added|adds|explained|explains|confirmed|confirms|shared|shares|posted|published)\b", re.I)
SAY_BEFORE = re.compile(r"\b(?:according to|reported by|told by|per)\s+(?:the\s+)?$", re.I)
OUTLET = re.compile(r'\.(?:com|org|net|gov|edu|io)\b|\b(?:Reuters|Associated Press|AP|BBC|CNN|ScienceDaily|Phys\.org|'
                    r'Universe Today|SpaceNews|Ars Technica|The Verge|TechCrunch|Wired|Nature|Science)\b', re.I)
OBJ_END = re.compile(r"\s+(?:Space Telescope|Telescope|Observatory|Spacecraft|Rover|Lander|Probe|Mission|Satellite|Rocket|"
                     r"Capsule|Space Station|Station|Robot|Humanoid)$", re.I)
PLACE = re.compile(r"\bLagrange\s+points?\s*(?:L)?([1-5])\b|\bL([1-5])\b(?!\.\d)|\b(Lagrange\s+points?)\b", re.I)
PLACE_WORDS = re.compile(r'\b(location|orbit|position|spot|vantage point)\b', re.I)
COMMON_NAMES = {'earth', 'sun', 'moon', 'space', 'milky way'}
GENERIC = set('nasa esa space agency agencies mission program programme the of and a an manager managers official officials '
              'scientist scientists engineer engineers researcher researchers team teams staff leader leaders'.split())
ALIAS = {'webb': [('jwst',)], 'jwst': [('webb',)], 'hubble': [('hst',)], 'hst': [('hubble',)],
         'iss': [('international', 'space', 'station')], 'roman': [('wfirst',)]}
# things you can see, longest first (each a phrase of word stems)
SCI = ['full moon', 'supermoon', 'lunar eclipse', 'solar eclipse', 'meteor shower', 'dark matter', 'dark energy', 'galaxy cluster', 'black hole', 'neutron star', 'solar flare', 'solar wind',
       'gravitational wave', 'star cluster', 'deep field', 'ice shelf', 'sea ice', 'coral reef', 'data center', 'robot arm',
       'robotic arm', 'nebula', 'galaxy', 'supernova', 'exoplanet', 'quasar', 'pulsar', 'comet', 'asteroid', 'meteor',
       'aurora', 'eclipse', 'crater', 'volcano', 'glacier', 'iceberg', 'hurricane', 'earthquake', 'tsunami', 'wildfire',
       'fossil', 'dinosaur', 'whale', 'zircon', 'crystal', 'humanoid', 'drone', 'datacenter', 'chip', 'processor', 'reactor',
       'laser', 'microscope', 'rover', 'lander', 'rocket', 'booster', 'capsule', 'spacesuit', 'astronaut', 'satellite']
# a picture of a stage of a thing's life (launch, testing) only fits a line about that stage
STAGE = re.compile(r'\b(launch\w*|pre-?launch\w*|lift ?off|liftoff|ready for launch|assembl\w*|integrat\w*|test\w*|clean ?room|construct\w*|'
                   r'shipping|shipped|arriv\w*|fairing|encapsulat\w*|mock ?up|model|stacking|stacked|rollout|roll out|install\w*|lift to|'
                   r'work stand|bonding|abrad\w*|inspect\w*|processing|milestones?|hoist\w*|propulsion milestones?)\b', re.I)


def stem(w):
    w = re.sub(r"['’]s$", '', w.lower())
    if len(w) > 5 and w.endswith('ae'): return w[:-1]          # nebulae, supernovae
    if len(w) > 4 and w.endswith('ies'): return w[:-3] + 'y'   # galaxies
    if len(w) > 4 and w.endswith('s') and not w.endswith(('ss', 'us', 'is')): return w[:-1]
    return w


def tok(s): return [stem(w) for w in re.findall(r"[A-Za-z0-9]+(?:['’][sS])?", s or '')]


SCI_T = [tuple(tok(p)) for p in SCI]


def ent_key(e):
    """How a picture title names this thing: 'James Webb Space Telescope' -> webb (or jwst), 'Hubble' -> hubble."""
    e = re.sub(r"['’]s$", '', e.strip())
    m = OBJ_END.search(e)
    if m and e[:m.start()].strip():
        last = tok(e[:m.start()])[-1]
        return [(last,)] + ALIAS.get(last, [])
    t = tuple(w for w in tok(e) if w not in GENERIC)
    if not t: return []
    return [t] + (ALIAS.get(t[0], []) if len(t) == 1 else [])


def is_sayer(e, line):
    if OUTLET.search(e): return True
    for m in re.finditer(re.escape(e), line):
        if SAY_AFTER.match(line[m.end():]) or SAY_BEFORE.search(line[:m.start()]): return True
    return False


def main_keys(title, entities):
    """The story's main subject, as title keys: the first named thing in the story title that isn't a sayer."""
    for e in entities(title):
        if is_sayer(e, title) or e.lower() in COMMON_NAMES or PLACE.search(e) or e.lower().startswith('lagrange'): continue
        k = ent_key(e)
        if k: return k
    return []


def has(phrases, text):
    """The phrase (tuple of stems) of `phrases` that `text` names, or None."""
    tt = tok(text); ts = set(tt)
    for ph in phrases:
        if len(ph) == 1 and ph[0] in ts: return ph
        if len(ph) > 1 and any(tuple(tt[i:i + len(ph)]) == ph for i in range(len(tt) - len(ph) + 1)): return ph
    return None


def subject(line, entities, main, story_place=False):
    """{'kind', 'about' (words for a person), 'need' (phrases a picture title must name), 'also'}."""
    pl = PLACE.search(line)
    others, mains = [], []
    for e in entities(line):
        if is_sayer(e, line) or e.lower() in COMMON_NAMES or PLACE.search(e) or e.lower().startswith('lagrange'): continue
        ks = ent_key(e)
        if not ks: continue
        (mains if any(k in main for k in ks) else others).append((e, ks))
    tt = tok(line)
    things = [(SCI[i], ph) for i, ph in enumerate(SCI_T) if any(tuple(tt[j:j + len(ph)]) == ph for j in range(len(tt) - len(ph) + 1))]
    things = [t for t in things if not any(t[0] != o[0] and t[0] in o[0] for o in things)]  # galaxy cluster, not also galaxy
    also = [k for _, ks in mains for k in ks]
    if others:
        return {'kind': 'other', 'about': ', '.join(e for e, _ in others), 'need': [k for _, ks in others for k in ks], 'also': also}
    if things:
        return {'kind': 'thing', 'about': ', '.join(t for t, _ in things), 'need': [p for _, p in things], 'also': also}
    if pl or (story_place and not mains and PLACE_WORDS.search(line)):
        n = (pl.group(1) or pl.group(2)) if pl else story_place if isinstance(story_place, str) else None
        need = [('lagrange',)] + ([('l' + n,)] if n else [])
        return {'kind': 'place', 'about': f'Lagrange point {n}' if n else 'the Lagrange point', 'need': need, 'point': n, 'also': also}
    if mains:
        return {'kind': 'main', 'about': ', '.join(e for e, _ in mains), 'need': also, 'also': []}
    if main and KIND_WORD.search(line):
        return {'kind': 'main', 'about': 'the story\'s ' + KIND_WORD.search(line).group(1).lower(), 'need': list(main), 'also': []}
    return {'kind': 'none', 'about': '', 'need': [], 'also': []}


def shows(sub, title, line=''):
    """True when a picture with this title shows what the line is about (and not another stage or another L point)."""
    if not sub['need'] or not has(sub['need'], title): return False
    if STAGE.search(title) and not STAGE.search(line) and sub['kind'] != 'place': return False  # launch pictures for launch lines
    if sub['kind'] in ('main', 'other'):
        if SEEN.search(title) and not SEEN.search(line): return False   # 'Starburst captured by Hubble' is the starburst
        tt = tok(title)
        for ph in SCI_T:   # 'Nebula (taken by Roman)' shows the nebula, not the telescope
            if any(tuple(tt[i:i + len(ph)]) == ph for i in range(len(tt) - len(ph) + 1)) and not has([ph], line): return False
    if sub['kind'] == 'place' and sub.get('point'):
        ls = set(re.findall(r'\bl([1-5])\b', title.lower()))
        if ls and sub['point'] not in ls: return False                  # an L4 Trojan graphic is not L2
    return True


def foreign(title, sub, entities, main):
    """How many other named things a title names besides the line's own (Webb in an L2 picture for a Roman line)."""
    mine = {w for k in list(sub['need']) + list(sub.get('also', [])) + list(main) for w in k}
    n = 0
    for e in entities(title):
        if e.lower() in COMMON_NAMES or OUTLET.search(e): continue
        ws = [w for w in tok(e) if w not in GENERIC and w not in PLAIN and not re.fullmatch(r'l[1-5]|\d+', w)]
        if ws and not set(ws) & mine: n += 1
    return n


BODIES = re.compile(r'\b(Mercury|Venus|Mars|Martian|Jupiter|Jovian|Saturn|Uranus|Neptune|Pluto|Charon|Phobos|Deimos|Titan|Europa|'
                    r'Enceladus|Io|Ganymede|Callisto|Triton|Ceres|Vesta|Bennu|Ryugu|Eros|Itokawa|Apophis|Psyche|Arrokoth|'
                    r'Didymos|Dimorphos|Halley|Andromeda)\b')


def other_body(title, story_text, desc=''):
    """A planet, moon or asteroid a picture's title names that the story never does ('Deimos Over Mars' for a Didymos
    story, Dec 17), or None. Such a picture shows something else, however well the rest of its title fits."""
    # Dec 17 (v25): 'Gullies of Matara Crater' and 'Victoria crater from HiRise' (both Mars) showed on a Moon landing
    # story. Their titles don't say Mars; the first sentence of their description does ('Gullies on Martian sand dunes').
    d1 = re.split(r'(?<=[.!?])\s+', (desc or '').strip())[0] if desc else ''
    d1 = re.sub(r'\b(?:(?:Moon|Earth|Moon and|Earth and) )?to Mars\b|\bMoon to Mars\b', ' ', d1)   # 'Moon to Mars' plans name no picture of Mars
    for b in BODIES.findall(d1):
        if not re.search(r'\b' + {'Martian': '(?:Mars|Marti)', 'Jovian': '(?:Jupit|Jovia)'}.get(b, b[:5]), story_text or ''): return b
    for b in BODIES.findall(title or ''):
        if not re.search(r'\b' + b[:5], story_text or ''): return b
    for b in SURFACE.findall(title or ''):   # Dec 17 (v14): 'Black Holes in Caloris' (pits on Mercury) for a black hole story
        if not re.search(r'\b' + re.escape(b[:5]), story_text or '', re.I): return b
    for b in AWAY.findall(title or ''):   # Dec 17 (v18): a squid venom story got 'SpaceX CRS-22 Squid Experiment' and
        st = re.sub(r'(ies|y|s)$', '', b.lower()) if len(b) > 4 else b.lower()   # night photos of squid boats' city lights
        if not re.search(r'\b' + re.escape(st), story_text or '', re.I): return b
    return None


AWAY = re.compile(r'\b(city|cities|city lights|night lights|fishing boats?|SpaceX|CRS-\d+|space station|ISS|Expedition \d+|'
                  r'astronauts?|coast(?:line)?)\b', re.I)


SURFACE = re.compile(r'\b(Caloris|MESSENGER|BepiColombo|Jezero|Gale crater|Olympus Mons|Valles Marineris|craters?|lunar|regolith|'
                     r'rovers?|lander|dunes?|canyons?|volcano\w*)\b', re.I)


PLAIN = set('sun earth moon lagrange point points system orbit orbits diagram animation illustration artist concept '
            'view image visualization map'.split())


# a title about what a telescope saw, not the telescope: 'captured by Hubble', 'Webb data reveals', 'NGC 4449', 'Saturn'
SEEN = re.compile(r'\b(captured|taken|imaged|observed|seen|photographed|spotted) by\b|\bview from\b|\b(?:reveals?|finds?|data|'
                  r'observations?|discover\w*|image of|images of)\b|\b(NGC|UGC|IC|Arp|Abell|Messier|M\d{1,3}|Saturn|Jupiter|Mars|Venus|'
                  r'Mercury|Neptune|Uranus|Pluto|Titan|Europa|Enceladus|Io)\b', re.I)
# a line that names its subject only as 'the telescope' or 'the spacecraft' is about the story's main subject
KIND_WORD = re.compile(r'\b(telescope|observatory|spacecraft|probe|rover|lander|satellite|rocket|robot|humanoid|capsule|station|vehicle)\b', re.I)


def story_place(text):
    """'2' when the story is about Lagrange point 2 (the point it names most), True for a Lagrange point, else False."""
    ns = [m.group(1) or m.group(2) for m in PLACE.finditer(text or '') if m.group(1) or m.group(2)]
    if ns: return max(set(ns), key=ns.count)
    return bool(PLACE.search(text or ''))


def overlap(line, sentence):
    """The longest run of words the line shares with an article sentence, as it is written in the sentence."""
    sw = re.findall(r"\S+", sentence)
    norm = lambda w: re.sub(r"[^a-z0-9]", '', w.lower())
    a, b = [norm(w) for w in re.findall(r"\S+", line)], [norm(w) for w in sw]
    m = difflib.SequenceMatcher(None, a, b, autojunk=False).find_longest_match(0, len(a), 0, len(b))
    return m.size, ' '.join(sw[m.b:m.b + m.size]).strip(' ,;:')
