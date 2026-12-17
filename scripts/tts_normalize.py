#!/usr/bin/env python3
"""Turn written text into text a TTS voice can't misread.

Every SciVigil voice script (site read-aloud, shorts, long forms) goes through this before the voice.
It spells out numbers, money, percents, dates, times, units, scientific notation, versions, symbols
and abbreviations, reads acronyms as letters or as words, and applies the pronunciation list
(scripts/pronounce.json).
Anything it can't resolve is returned as a flag so it can be added to the list.

  python scripts/tts_normalize.py "text"             -> prints the spoken text and any flags
  python scripts/tts_normalize.py --script DIR|FILE  -> normalizes "lines" in script.json in place
                                                        (originals kept in "lines_raw"), writes tts_flags.json
  python scripts/tts_normalize.py --test             -> quick self check
"""
import json, os, re, sys, unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
DICT_PATHS = [os.path.join(HERE, 'pronounce.json')]  # SciVigil's own list only (the old Qwen list is not used, Tommy Dec 15)

# ---------------------------------------------------------------- numbers to words
ONES = ('zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen '
        'sixteen seventeen eighteen nineteen').split()
TENS = 'zero ten twenty thirty forty fifty sixty seventy eighty ninety'.split()
SCALES = [(10**15, 'quadrillion'), (10**12, 'trillion'), (10**9, 'billion'), (10**6, 'million'), (1000, 'thousand')]


def card(n):
    n = int(n)
    if n < 0: return 'minus ' + card(-n)
    if n < 20: return ONES[n]
    if n < 100: return TENS[n // 10] + ('-' + ONES[n % 10] if n % 10 else '')
    if n < 1000: return ONES[n // 100] + ' hundred' + (' ' + card(n % 100) if n % 100 else '')
    for v, w in SCALES:
        if n >= v:
            return card(n // v) + ' ' + w + (' ' + card(n % v) if n % v else '')
    return ' '.join(ONES[int(c)] for c in str(n))


ORD_EX = {'one': 'first', 'two': 'second', 'three': 'third', 'five': 'fifth', 'eight': 'eighth',
          'nine': 'ninth', 'twelve': 'twelfth'}


def ordinal(n):
    w = card(n)
    m = re.match(r'^(.*?)([a-z]+)$', w); head, last = m.groups()
    if last in ORD_EX: last = ORD_EX[last]
    elif last.endswith('y'): last = last[:-1] + 'ieth'
    else: last += 'th'
    return head + last


def year(n):
    n = int(n)
    if 2000 <= n <= 2009: return card(n)
    if n % 100 == 0 and n % 1000: return card(n // 100) + ' hundred'
    if 1100 <= n <= 2099:
        hi, lo = divmod(n, 100)
        return card(hi) + ' ' + ('oh ' + ONES[lo] if lo < 10 else card(lo))
    return card(n)


def _plain(w):
    """An everyday English word (in the CMU dictionary), when the lexicon is at hand."""
    try:
        import lexicon
        return lexicon.in_cmu(w)
    except Exception:
        return w in ('egg', 'eggs', 'cat', 'dog', 'star', 'sun')


def digits(s): return ' '.join(ONES[int(c)] for c in s if c.isdigit())


def num(s):
    """'1,234.5' -> words; leading zeros read digit by digit."""
    s = s.replace(',', '')
    neg = s.startswith('-'); s = s.lstrip('-')
    if '.' in s:
        a, b = s.split('.', 1)
        # Dec 17 (v26): '44.5 against 45.0' — Whisper wrote 'point zero' as nothing in 8 takes of 2 lines. A score
        # like 45.0 is said 'forty-five' (same value); a short one (Web 2.0, 1.0) keeps its 'point zero'.
        w = card(a) if len(a) >= 2 and b and set(b) == {'0'} else (card(a) if a else 'zero') + ' point ' + digits(b)
    elif len(s) > 1 and s.startswith('0'):
        w = digits(s)
    else:
        w = card(s)
    return ('minus ' if neg else '') + w


def is_one(s): return s.replace(',', '') in ('1', '1.0')

# ---------------------------------------------------------------- tables
MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September',
          'October', 'November', 'December']
MON_ABBR = {'Jan': 'January', 'Feb': 'February', 'Mar': 'March', 'Apr': 'April', 'Jun': 'June',
            'Jul': 'July', 'Aug': 'August', 'Sep': 'September', 'Sept': 'September', 'Oct': 'October',
            'Nov': 'November', 'Dec': 'December'}
MON_RE = '(' + '|'.join(MONTHS) + ')'

ABBREV = [  # (regex, spoken)  applied early, case-sensitive
    (r'\be\.g\.', 'for example'), (r'\bi\.e\.', 'that is'), (r'\betc\.', 'et cetera'),
    (r'\bet al\.', 'and colleagues'), (r'\bvs?\.', 'versus'), (r'\bapprox\.', 'approximately'),
    (r'\bDr\.(?=\s+[A-Z])', 'Doctor'), (r'\bProf\.(?=\s+[A-Z])', 'Professor'), (r'\bMt\.(?=\s+[A-Z])', 'Mount'),
    (r'\bSt\.(?=\s+[A-Z][a-z])', 'Saint'), (r'\bSr\.', 'Senior'), (r'\bJr\.', 'Junior'),
    (r'\bNo\.(?=\s*\d)', 'number'), (r'\bFig\.(?=\s*\d)', 'figure'), (r'\bInc\.', 'Incorporated'),
    (r'\bLtd\.', 'Limited'), (r'\bCorp\.', 'Corporation'), (r'\bGov\.(?=\s+[A-Z])', 'Governor'),
    (r'\bSen\.(?=\s+[A-Z])', 'Senator'), (r'\bRep\.(?=\s+[A-Z])', 'Representative'),
    (r'\bU\.S\.A\.', 'U S A'), (r'\bU\.S\.', 'U S'), (r'\bU\.K\.', 'U K'), (r'\bU\.N\.', 'U N'),
    (r'\bE\.U\.', 'E U'), (r'\bA\.I\.', 'A I'), (r'\bPh\.D\.?', 'P H D'), (r'\bvol\.(?=\s*\d)', 'volume'),
    (r'\bp\.(?=\s*\d)', 'page'), (r'\bpp\.(?=\s*\d)', 'pages'), (r'\bmin\.', 'minutes'), (r'\bhr\.', 'hours'),
    (r'\bavg\.', 'average'), (r'\best\.', 'estimated'), (r'\bdept\.', 'department'),
]

# unit -> (singular, plural). Matched only right after a number. Case-sensitive keys.
UNITS = {
    'km/h': ('kilometer per hour', 'kilometers per hour'), 'kph': ('kilometer per hour', 'kilometers per hour'),
    'km/s': ('kilometer per second', 'kilometers per second'), 'm/s': ('meter per second', 'meters per second'),
    'mph': ('mile per hour', 'miles per hour'), 'mpg': ('mile per gallon', 'miles per gallon'),
    'km': ('kilometer', 'kilometers'), 'm': ('meter', 'meters'), 'cm': ('centimeter', 'centimeters'),
    'mm': ('millimeter', 'millimeters'), 'µm': ('micrometer', 'micrometers'), 'um': ('micrometer', 'micrometers'),
    'nm': ('nanometer', 'nanometers'), 'pm': ('picometer', 'picometers'), 'mi': ('mile', 'miles'),
    'ft': ('foot', 'feet'), 'in': None, 'yd': ('yard', 'yards'), 'AU': ('astronomical unit', 'astronomical units'),
    'ly': ('light-year', 'light-years'), 'pc': ('parsec', 'parsecs'), 'kpc': ('kiloparsec', 'kiloparsecs'),
    'Mpc': ('megaparsec', 'megaparsecs'),
    'kg': ('kilogram', 'kilograms'), 'g': ('gram', 'grams'), 'mg': ('milligram', 'milligrams'),
    'µg': ('microgram', 'micrograms'), 't': ('tonne', 'tonnes'), 'lb': ('pound', 'pounds'), 'lbs': ('pound', 'pounds'),
    'oz': ('ounce', 'ounces'),
    's': ('second', 'seconds'), 'sec': ('second', 'seconds'), 'ms': ('millisecond', 'milliseconds'),
    'µs': ('microsecond', 'microseconds'), 'ns': ('nanosecond', 'nanoseconds'), 'min': ('minute', 'minutes'),
    'h': ('hour', 'hours'), 'hr': ('hour', 'hours'), 'hrs': ('hour', 'hours'), 'yr': ('year', 'years'),
    'yrs': ('year', 'years'),
    'Hz': ('hertz', 'hertz'), 'kHz': ('kilohertz', 'kilohertz'), 'MHz': ('megahertz', 'megahertz'),
    'GHz': ('gigahertz', 'gigahertz'), 'THz': ('terahertz', 'terahertz'),
    'W': ('watt', 'watts'), 'kW': ('kilowatt', 'kilowatts'), 'MW': ('megawatt', 'megawatts'),
    'GW': ('gigawatt', 'gigawatts'), 'TW': ('terawatt', 'terawatts'), 'Wh': ('watt-hour', 'watt-hours'),
    'kWh': ('kilowatt-hour', 'kilowatt-hours'), 'MWh': ('megawatt-hour', 'megawatt-hours'),
    'GWh': ('gigawatt-hour', 'gigawatt-hours'), 'TWh': ('terawatt-hour', 'terawatt-hours'),
    'mAh': ('milliamp-hour', 'milliamp-hours'), 'V': ('volt', 'volts'), 'kV': ('kilovolt', 'kilovolts'),
    'A': None, 'mA': ('milliamp', 'milliamps'), 'J': ('joule', 'joules'), 'kJ': ('kilojoule', 'kilojoules'),
    'MJ': ('megajoule', 'megajoules'), 'eV': ('electron volt', 'electron volts'),
    'keV': ('kilo electron volt', 'kilo electron volts'), 'MeV': ('mega electron volt', 'mega electron volts'),
    'GeV': ('giga electron volt', 'giga electron volts'), 'TeV': ('tera electron volt', 'tera electron volts'),
    'N': ('newton', 'newtons'), 'kN': ('kilonewton', 'kilonewtons'), 'Pa': ('pascal', 'pascals'),
    'kPa': ('kilopascal', 'kilopascals'), 'psi': ('P S I', 'P S I'), 'T': None,
    '°C': ('degree Celsius', 'degrees Celsius'), '°F': ('degree Fahrenheit', 'degrees Fahrenheit'),
    '°': ('degree', 'degrees'), 'mK': ('millikelvin', 'millikelvin'),
    'B': None, 'KB': ('kilobyte', 'kilobytes'), 'MB': ('megabyte', 'megabytes'), 'GB': ('gigabyte', 'gigabytes'),
    'TB': ('terabyte', 'terabytes'), 'PB': ('petabyte', 'petabytes'), 'Mbps': ('megabit per second', 'megabits per second'),
    'Gbps': ('gigabit per second', 'gigabits per second'), 'Tbps': ('terabit per second', 'terabits per second'),
    'TFLOPS': ('teraflop', 'teraflops'), 'PFLOPS': ('petaflop', 'petaflops'), 'EFLOPS': ('exaflop', 'exaflops'),
    'FLOPS': ('flop', 'flops'), 'fps': ('frame per second', 'frames per second'), 'dB': ('decibel', 'decibels'),
    'L': ('liter', 'liters'), 'mL': ('milliliter', 'milliliters'), 'ml': ('milliliter', 'milliliters'),
    'ha': ('hectare', 'hectares'), 'cal': ('calorie', 'calories'), 'kcal': ('kilocalorie', 'kilocalories'),
    'x': ('times', 'times'), '×': ('times', 'times'), 'mol': ('mole', 'moles'), 'ppm': ('part per million', 'parts per million'),
    'ppb': ('part per billion', 'parts per billion'), 'qubits': ('qubit', 'qubits'),
}
UNITS = {k: v for k, v in UNITS.items() if v}
UNIT_RE = '|'.join(re.escape(u) for u in sorted(UNITS, key=len, reverse=True))
SQ = {'2': 'square ', '3': 'cubic '}

MAG = {'K': 'thousand', 'k': 'thousand', 'M': 'million', 'm': 'million', 'mn': 'million', 'B': 'billion',
       'b': 'billion', 'bn': 'billion', 'T': 'trillion', 'tn': 'trillion', 'thousand': 'thousand',
       'million': 'million', 'billion': 'billion', 'trillion': 'trillion'}
CUR = {'$': ('dollar', 'dollars', 'cent', 'cents'), 'US$': ('dollar', 'dollars', 'cent', 'cents'),
       '€': ('euro', 'euros', 'cent', 'cents'), '£': ('pound', 'pounds', 'penny', 'pence'),
       '¥': ('yen', 'yen', '', ''), '₹': ('rupee', 'rupees', '', '')}

ROMAN = {'II': 2, 'III': 3, 'IV': 4, 'VI': 6, 'VII': 7, 'VIII': 8, 'IX': 9, 'XI': 11, 'XII': 12}
SUPER = str.maketrans('⁰¹²³⁴⁵⁶⁷⁸⁹⁻', '0123456789-')
FRAC = {2: ('half', 'halves'), 3: ('third', 'thirds'), 4: ('quarter', 'quarters')}
VOWELS = set('AEIOUY')
GREEK = dict(zip('αβγδεζηθικλμνξοπρστυφχψω', 'alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi '
                 'omicron pi rho sigma tau upsilon phi chi psi omega'.split()))


# ---------------------------------------------------------------- pronunciation list
_DICT = None


def load_dict():
    global _DICT
    if _DICT is not None: return _DICT
    say, spell, word = {}, set(), set()
    for p in DICT_PATHS:
        if not os.path.exists(p): continue
        try: d = json.load(open(p, encoding='utf-8'))
        except Exception as e:
            sys.stderr.write(f'tts_normalize: could not read {p}: {e}\n'); continue
        say.update({k: v for k, v in d.get('say', {}).items()
                    if not k.startswith('_') and (p == DICT_PATHS[0] or not (re.search(r'\d', k) or re.search(r'[.,;:!?]$', k)))})
        spell |= set(d.get('spell', [])); word |= set(d.get('word', []))
    keys = sorted(say, key=len, reverse=True)
    rx = re.compile(r'(?<![\w-])(' + '|'.join(re.escape(k) for k in keys) + r")(?=(?:'s|s)?(?![\w]|-(?!\d)))") if keys else None
    alt, check, find, checked = {}, {}, {}, {}
    for p in DICT_PATHS:
        if os.path.exists(p):
            try: d = json.load(open(p, encoding='utf-8')); alt.update(d.get('alt', {})); check.update(d.get('check', {})); find.update(d.get('find', {})); checked.update(d.get('checked', {}))
            except Exception: pass
    _DICT = {'say': say, 'spell': spell, 'word': word, 'rx': rx,
             'alt': {k: v for k, v in alt.items() if not k.startswith('_')}, 'check': {k: v for k, v in check.items() if not k.startswith('_')},
             'find': {k: v for k, v in find.items() if not k.startswith('_')},
             'checked': {k: v for k, v in checked.items() if not k.startswith('_')}}   # Tommy's own names (NASA, IMAP, ESA...)
    return _DICT


def spell_out(w): return ' '.join(w)


def fold(t):
    """Accents off (Dec 17, v18: 'Mandë' was cut to 'mand' in the check): ë -> e, ñ -> n, keeping every other character."""
    return unicodedata.normalize('NFC', ''.join(c for c in unicodedata.normalize('NFD', t) if not unicodedata.combining(c)))


NOT_CODE = set('km kg mm cm nm mph kph lb lbs ft hr hrs yr yrs pts pct mg ml hz khz mhz ghz kw kwh mw gw tw st nd rd th vs mr mrs dr jr sr ms pm bc hmm shh psst nth tsk brr pfft'.split())


def consonant_code(t):
    """A lower-case word with no vowel ('deca-ctx', a gene family) is said letter by letter, as written in capitals
    (Dec 17, v18: 'ctx' was heard as cax, sox, sex, cocked)."""
    return re.sub(r"(?<![A-Za-z'\u2019])([b-df-hj-np-tv-xz]{2,5})(?![A-Za-z])",
                  lambda m: m.group(1) if m.group(1) in NOT_CODE or m.group(1) in UNITS else ' '.join(m.group(1).upper()), t)


# ---------------------------------------------------------------- the passes
def normalize(text, flags=None, respell=True):
    """respell=False: the same text as words but with no pronounce.json respellings (NASA stays nasa), used to
    compare what the voice was asked to say with what Whisper wrote down."""
    flags = [] if flags is None else flags
    D = load_dict()
    if not respell: D = {**D, 'say': {}, 'rx': None}
    t = consonant_code(fold(text))
    # 1. characters
    t = t.replace('\u00a0', ' ').replace('\u2009', ' ').replace('\u202f', ' ')
    t = re.sub(r"[‘’‛`´]", "'", t); t = re.sub(r'[“”„«»]', '"', t)
    t = t.replace('…', '...').replace('−', '-').replace('‑', '-')
    t = re.sub(r'(?<=\d)\s*[–—]\s*(?=\d)', '-', t)  # number ranges
    t = re.sub(r'\s*[–—]+\s*', ', ', t)  # dashes in prose become a pause
    t = re.sub(r'(?<=\w)\s+-{1,2}\s+(?=\w)', ', ', t)
    t = ''.join(c for c in t if not (unicodedata.category(c) == 'So' and c not in '°©®™') and ord(c) < 0x1F000)
    t = t.replace('©', '').replace('®', '').replace('™', '')
    t = re.sub(r'(?:(?<=^)|(?<=[\s(,;:]))-(?=\d)', 'minus ', t)  # -173 -> minus 173
    t = re.sub(r'[α-ωΑ-Ω]', lambda m: ' ' + GREEK.get(m[0].lower(), '') + ' ', t)
    t = re.sub(r'([²³¹⁰⁴⁵⁶⁷⁸⁹⁻]+)', lambda m: '^' + m.group(1).translate(SUPER), t)
    # 2. links, handles, tags
    t = re.sub(r'https?://\S+|www\.\S+', '', t)
    t = re.sub(r'\b[\w.+-]+@[\w-]+\.[\w.]+\b', '', t)
    t = re.sub(r'(?<!\w)@(\w+)', r'\1', t)
    t = re.sub(r'(?<!\w)#(?=\d)', 'number ', t)
    t = re.sub(r'(?<!\w)#(\w+)', r'\1', t)
    # 3. abbreviations with periods, month abbreviations
    for rx, sp in ABBREV: t = re.sub(rx, sp, t)
    t = re.sub(r'\b(' + '|'.join(MON_ABBR) + r')\.?(?=\s+\d)', lambda m: MON_ABBR[m.group(1)], t)
    # 4. pronunciation list (exact words / phrases, custom wins)
    if D['rx']:
        t = D['rx'].sub(lambda m: D['say'][m.group(1)], t)
    # 5. dates and times
    t = re.sub(r'\b(\d{4})-(\d{2})-(\d{2})\b', lambda m: f'{MONTHS[int(m[2]) - 1]} {int(m[3])}, {m[1]}'
               if 1 <= int(m[2]) <= 12 else m[0], t)
    t = re.sub(MON_RE + r'\s+(\d{1,2})(?:st|nd|rd|th)?\b(?!\s*(?:%|' + UNIT_RE + r')\b)(,?\s+(\d{4}))?',
               lambda m: f'{m[1]} {ordinal(m[2])}' + (f', {year(m[4])}' if m[4] else ''), t)
    t = re.sub(r'\b(\d{1,2})(?:st|nd|rd|th)?\s+' + MON_RE + r'(,?\s+(\d{4}))?',
               lambda m: f'{m[2]} {ordinal(m[1])}' + (f', {year(m[4])}' if m[4] else ''), t)
    t = re.sub(MON_RE + r'(,?\s+)(\d{4})\b', lambda m: m[1] + ' ' + year(m[3]), t)
    t = re.sub(r"'(\d)0s\b", lambda m: TENS[int(m[1])].replace('y', 'ies'), t)
    t = re.sub(r'\b(1[0-9]|20)(\d)0s\b', lambda m: re.sub(r'y$', 'ies', year(m[1] + m[2] + '0')) if m[2] != '0' or m[1] == '20'
               and False else (year(m[1] + m[2] + '0') + 's' if m[2] == '0' else re.sub(r'y$', 'ies', year(m[1] + m[2] + '0'))), t)
    ampm = r'\s?(a\.?m\.?|p\.?m\.?|AM|PM|am|pm)(?![a-zA-Z])'
    t = re.sub(r'\b(\d{1,2})(?::(\d{2}))?' + ampm,
               lambda m: card(m[1]) + ('' if not m[2] or m[2] == '00' else ' ' + ('oh ' + ONES[int(m[2])] if m[2][0] == '0' else card(m[2])))
               + (' A M' if m[3][0] in 'aA' else ' P M')
               + ('.' if m[3].endswith('.') and re.match(r'\s*$|\s+[A-Z]', m.string[m.end():]) else ''), t)
    t = re.sub(r'\b(\d{1,2}):(\d{2})\b', lambda m: card(m[1]) + ' ' + ('hundred' if m[2] == '00' else
               ('oh ' + ONES[int(m[2])] if m[2][0] == '0' else card(m[2]))), t)
    t = re.sub(r'\b(\d{1,2}):(\d{1,2})\b', lambda m: f'{card(m[1])} to {card(m[2])}', t)  # ratios
    # ranges: 10-20 -> 10 to 20 (before units, so '10-20 km' reads whole)
    t = re.sub(r'(?<![\w.])(\d[\d,.]*)\s?-\s?(\d[\d,.]*)(?![\w.]*\d-)', lambda m: f'{m[1]} to {m[2]}', t)
    # dotted initials in any case (a.i. solutions, U.S.A, N.A.S.A.): letters read one by one
    t = re.sub(r'(?<![\w.])([A-Za-z](?:\.[A-Za-z])+)\.?(?!\w)', lambda m: ' '.join(m[1].upper().split('.')) + ' ', t)
    # 6. scientific notation
    t = re.sub(r'(\d+(?:\.\d+)?)\s?[x×*]\s?10\^?(-?\d+)', lambda m: f'{num(m[1])} times ten to the {ord_pow(m[2])}', t)
    t = re.sub(r'\b(\d+(?:\.\d+)?)[eE](-?\d+)\b', lambda m: f'{num(m[1])} times ten to the {ord_pow(m[2])}', t)
    t = re.sub(r'\b10\^(-?\d+)', lambda m: 'ten to the ' + ord_pow(m[1]), t)
    # 7. money, percents, "+"
    N = r'(\d(?:[\d,]*\d)?(?:\.\d+)?)'
    t = re.sub(r'(US\$|[$€£¥₹])\s?' + N + r'(?:\s?(trillion|billion|million|thousand|bn|mn|tn|[KkMmBbT])\b)?',
               money, t)
    t = re.sub(N + r'\s?%', lambda m: num(m[1]) + ' percent', t)
    t = re.sub(r'\b' + N + r'\s?(?:percentage points|pp)\b', lambda m: num(m[1]) + ' percentage points', t)
    t = re.sub(N + r'\+(?!\d)', lambda m: 'more than ' + num(m[1]), t)
    t = re.sub(r'(?<=[\d\s])±\s?', ' plus or minus ', t)
    t = re.sub(r'[~≈]\s?(?=\d)', 'about ', t)
    t = re.sub(r'(?<=\d)\s?[x×]\s?(?=\d)', ' by ', t)
    # 8. numbers with magnitude letters, units, ordinals, fractions
    t = re.sub(r'\b' + N + r'\s?(trillion|billion|million|thousand)\b(?:\s(' + UNIT_RE + r')(?![\w/]))?',
               lambda m: num(m[1]) + ' ' + m[2] + (' ' + UNITS[m[3]][1] if m[3] else ''), t)
    t = re.sub(r'(?<![A-Za-z]-)\b(\d+(?:\.\d+)?)([KMBT])\b(?![\w-])', mag_letter, t)
    t = re.sub(r'\b' + N + r'(?:\s?|-)(' + UNIT_RE + r')(\^[23])?(?![\w/])', unit, t)
    t = re.sub(r'\b(\d+)(st|nd|rd|th)\b', lambda m: ordinal(m[1]), t)
    t = re.sub(r'\b(\d+)/(\d+)\b', frac, t)
    # 9. ranges and hyphen joins
    t = re.sub(r'(\d)-(?=[A-Za-z])', r'\1 ', t); t = re.sub(r'(?<=[A-Za-z])-(?=\d)', ' ', t)
    # 10. Roman numerals after a capitalized name (Artemis II -> Artemis two)
    t = re.sub(r'\b([A-Z][a-z]+)\s+(' + '|'.join(ROMAN) + r')\b', lambda m: f'{m[1]} {card(ROMAN[m[2]])}', t)
    # 11. versions and decimals, then any number left
    t = re.sub(r'\b(?:[Vv]ersion\s+)?v(\d+(?:\.\d+)*)\b', r'version \1', t)
    t = re.sub(r'\b\d+(?:\.\d+){2,}\b', lambda m: ' point '.join(num(x) for x in m[0].split('.')), t)
    t = re.sub(r'(?<=[A-Za-z])(\d+)\.(\d+)\b', lambda m: f' {num(m[1])} point {digits(m[2])}', t)   # Dec 17 (v16): V4.1, K3.1 had no 'point'
    t = re.sub(r'\b(in|since|by|from|until|till|before|after|of|year|around|circa) (1[1-9]\d\d|20\d\d)\b', lambda m: m[1] + ' ' + year(m[2]), t)
    t = re.sub(r'(?<![\w.])-?\d[\d,]*\.\d+\b', lambda m: num(m[0]), t)
    t = re.sub(r'\b\d{1,3}(?:,\d{3})+\b', lambda m: num(m[0]), t)
    t = re.sub(r'\b(19[5-9]\d|20[0-5]\d)\b', lambda m: year(m[1]), t)
    # 12. tokens: camelCase acronyms, letter+digit names, acronyms
    t = re.sub(r'\b([A-Z]{2,})/(\d+|[A-Z]{2,})\b', r'\1 \2', t)   # Dec 17: HTTP/2 is 'H T T P two', TCP/IP 'T C P I P', never 'or'
    # Dec 17 (v28): 'frEGGs' (free-floating evaporating gaseous globules) is said 'freggs', never 'fr E G Gs': a word
    # with a plain word in capitals inside it ('EGG') is read as one word
    t = re.sub(r"\b([A-Z]?[a-z]+)([A-Z]{3,})(s?)\b", lambda m: (m[1] + m[2] + m[3]).lower()
               if len(m[1]) >= 2 and m[2][0] in 'AEIOU' and _plain(m[2].lower()) else m[0], t)
    t = re.sub(r'([a-z])([A-Z]{2,})', r'\1 \2', t)
    t = re.sub(r"[A-Za-z]*\d[A-Za-z\d]*(?:'s)?", lambda m: alnum(m[0], D, flags), t)
    t = re.sub(r"\b([A-Z][A-Z&]{1,})(s|'s)?\b", lambda m: acronym(m[1], m[2] or '', D, flags), t)
    # 13. symbols and leftover punctuation
    t = re.sub(r'\s?&\s?', ' and ', t)
    t = re.sub(r'(?<=\w)\+\+', ' plus plus', t)
    t = re.sub(r'\s?\+\s?', ' plus ', t); t = re.sub(r'\s=\s', ' equals ', t)
    t = re.sub(r'\s<\s', ' less than ', t); t = re.sub(r'\s>\s', ' greater than ', t)
    t = re.sub(r'(?<=[A-Za-z])/(?=[A-Za-z])', ' or ', t)
    t = re.sub(r'[()\[\]{}]', ', ', t); t = re.sub(r'["*_|\\^<>~]', '', t)
    t = t.replace('/', ' ').replace('°', ' degrees').replace('§', 'section ').replace('@', ' at ')
    t = re.sub(r'\.{2,}', '.', t)
    t = re.sub(r'\s+([,.;:!?])', r'\1', t); t = re.sub(r',\s*([,.;:!?])', r'\1', t)
    t = re.sub(r'([,;:])(?=\w)', r'\1 ', t)
    t = re.sub(r'^[\s,;:]+', '', t); t = re.sub(r'\s{2,}', ' ', t).strip()
    # 14. anything still odd gets flagged
    for c in set(t):
        if not (c.isascii() and (c.isalpha() or c in " ,.;:!?'-")):
            flags.append((c, 'character left in text')); t = t.replace(c, ' ')
    if re.search(r'\d', t): flags.append((re.findall(r'\S*\d\S*', t)[0], 'number left unspoken'))
    return re.sub(r'\s{2,}', ' ', t).strip()


def ord_pow(p):
    p = int(p)
    return ('minus ' if p < 0 else '') + ordinal(abs(p)) if abs(p) != 1 else ('minus ' if p < 0 else '') + 'first'


def money(m):
    sym, amt, mag = m[1], m[2], m[3]
    one, many, c1, cn = CUR[sym]
    if mag:
        return f'{num(amt)} {MAG[mag]} {many}'
    a = amt.replace(',', '')
    if '.' in a and len(a.split('.')[1]) == 2 and c1:
        d, c = a.split('.'); d, c = int(d), int(c)
        out = f'{card(d)} {one if d == 1 else many}' if d else ''
        if c: out += (' and ' if out else '') + f'{card(c)} {c1 if c == 1 else cn}'
        return out or f'zero {many}'
    return f'{num(amt)} {one if is_one(amt) else many}'


def mag_letter(m):
    n, L = m[1], m[2]
    if L == 'K' and n in ('2', '4', '5', '8') or L == 'T' and False:
        return f'{num(n)} K'
    return f'{num(n)} {MAG[L]}'


def unit(m):
    n, u, p = m[1], m[2], m[3]
    one, many = UNITS[u]
    pre = SQ[p[1]] if p else ''
    if u in ('x', '×'): return f'{num(n)} times'
    return f'{num(n)} {pre}{one if is_one(n) else many}'


def frac(m):
    a, b = int(m[1]), int(m[2])
    if m[0] == '24/7': return 'twenty-four seven'
    if 2 <= b <= 10 and 0 < a < b:
        one, many = FRAC.get(b, (ordinal(b), ordinal(b) + 's'))
        return f'{card(a)} {one if a == 1 else many}'
    return f'{card(a)} out of {card(b)}'


CODA = set('RS RT RK RN RM RD RL RB RP RG RF RV LS LT LD LK LM LP LF NS NT ND NG NK NC MP MB MS ST SK SP CT PT FT KS GS DS TS'.split())
ONSET = set('BR BL CR CL DR FR FL GR GL PR PL TR ST SP SK SC SM SN SL SW TH SH CH PH WH TW DW KR KL'.split())


def hard_cluster(w):
    """Consonants a reader can't say in a row: four, or three that don't split into an ending and a start
    (Dec 17: TARSBOT is 'tars-bot', said as a word; NVDA is spelled)."""
    for m in re.finditer(r'[^AEIOUY&]{3,}', w):
        c = m.group(0)
        if len(c) > 3 or not (c[:2] in CODA or c[1:] in ONSET): return True
    return False


def acronym(w, suf, D, flags):
    if w in D['say']: return D['say'][w] + suf
    if w in D['word']: return w.capitalize() + suf
    if w in D['spell'] or len(w) <= 3 or not (VOWELS & set(w)) or hard_cluster(w):
        out = ' '.join(c for c in w if c != '&')
        if suf == 's': out = out[:-1] + out[-1] + "'s" if False else out + 's'
        elif suf: out += suf
        return out
    flags.append((w, 'acronym read as a word, check it'))
    return w.capitalize() + suf


def alnum(tok, D, flags):
    """H100, B200, M4, Qwen3, CO2, 3D, 4K, 5G, COVID-19 leftovers."""
    base, suf = (tok[:-2], "'s") if tok.endswith("'s") else (tok, '')
    if base in D['say']: return D['say'][base] + suf
    if base.isdigit(): return (num(base) if len(base) < 16 else digits(base)) + suf
    parts = re.findall(r'[A-Za-z]+|\d+', base)
    chem = re.fullmatch(r'(?:[A-Z][a-z]?\d{0,2}){2,}', base) and any(c.isdigit() for c in base)
    out = []
    for p in parts:
        if p.isdigit():
            out.append(digits(p) if (p.startswith('0') and len(p) > 1) or len(p) > 4 else card(p))
        elif chem:
            out.append(' '.join(re.findall(r'[A-Z][a-z]?', p)))
        elif p in D['say']:
            out.append(D['say'][p])
        elif p.isupper() and p not in D['word']:
            out.append(spell_out(p))
        elif p.isupper():
            out.append(p.capitalize())
        elif len(p) == 1:
            out.append(p.upper())
        else:
            out.append(p)
    res = ' '.join(out) + suf
    if not chem and len(parts) > 2: flags.append((tok, 'model or part name, check it'))
    return res


# ---------------------------------------------------------------- CLI
def normalize_script(path):
    f = os.path.join(path, 'script.json') if os.path.isdir(path) else path
    d = json.load(open(f, encoding='utf-8'))
    raw = d.get('lines_raw') or d.get('lines') or []
    flags = []
    d['lines_raw'] = raw
    d['lines'] = [normalize(x, flags) if isinstance(x, str) else x for x in raw]
    json.dump(d, open(f, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    seen = sorted({(a, b) for a, b in flags})
    json.dump([{'token': a, 'why': b} for a, b in seen],
              open(os.path.join(os.path.dirname(f), 'tts_flags.json'), 'w', encoding='utf-8'), indent=1)
    print(f'TTS_OK lines={len(raw)} flags={len(seen)}' + ('' if not seen else ' ' + ', '.join(a for a, _ in seen[:12])))
    return 0


TESTS = [
    ('NASA launched Artemis II on Dec. 15, 2026 at 5:30 a.m.',
     'Nassa launched Artemis two on December fifteenth, twenty twenty-six at five thirty A M.'),
    ('The $1.2B deal covers 3.5% of the 1,200 robots.',
     'The one point two billion dollars deal covers three point five percent of the one thousand two hundred robots.'),
    ('Nvidia H100 GPUs run at 1.98 GHz and 700 W.',
     'Envidia H one hundred G P Us run at one point nine eight gigahertz and seven hundred watts.'),
    ('CO2 levels hit 427 ppm; the probe flew 10-20 km at 7.8 km/s.',
     'C O two levels hit four hundred twenty-seven parts per million; the probe flew ten to twenty kilometers at seven point eight kilometers per second.'),
    ('About 2/3 of LLMs, e.g. GPT-5, use 4K screens in the 1990s.',
     'About two thirds of L L Ms, for example G P T five, use four K screens in the nineteen nineties.'),
    ('It costs $3.50 and weighs 1 kg (2.2 lb).', 'It costs three dollars and fifty cents and weighs one kilogram, two point two pounds.'),
]


def selftest():
    bad = 0
    for i, o in TESTS:
        got = normalize(i)
        if got != o: bad += 1; print('IN  ', i, '\nGOT ', got, '\nWANT', o, '\n')
    print('TTS_TEST', 'OK' if not bad else f'{bad} FAILED')
    return 1 if bad else 0


if __name__ == '__main__':
    a = sys.argv[1:]
    if not a: print(__doc__); sys.exit(0)
    if a[0] == '--test': sys.exit(selftest())
    if a[0] == '--script': sys.exit(normalize_script(a[1]))
    fl = []; print(normalize(' '.join(a), fl))
    for tok, why in fl: print('FLAG', tok, '-', why)
