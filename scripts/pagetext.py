"""An article page's own paragraphs, for every script that reads articles (site writer, summaries, shorts).
Leaves out scripts, menus, headers, footers, side boxes, figures and forms, and (Dec 17) a site's own AI-written
summary box (the Google blog's "Read AI-generated summary"), which is not the article and is not checked."""
import re

SUMMARY_BOX = re.compile(r'ai[-_]?summar|summary[-_]?(?:dropdown|copy)|key[-_]?takeaway|tldr|pull[-_]?quote|pullquote', re.I)   # pull quotes repeat the text
# Dec 17 (v29): IEEE Spectrum's reader comments ('Computerised Robots can interact with human operators...') were read
# as the article's own text. Comment threads are not the article.
COMMENTS = re.compile(r'^(?:comments?|commentlist|comment[-_]?(?:list|body|content|section|area|thread|text|wrap\w*|respond)|'
                      r'comments[-_]?(?:area|list|section|wrap\w*|container|block)|disqus\w*|coral[-_]\w+|spot-?im\w*|viafoura\w*|respond)$', re.I)
SR_ONLY = re.compile(r'sr[-_]?only|visually[-_]?hidden|screen[-_]?reader|\ba11y\b|assistive|offscreen|hide[-_]?text', re.I)   # Dec 17: text only screen readers say, like "(opens in a new window)"


def paragraphs(h):
    """The article's paragraphs, leaving out what scripts, menus and boxes hold, and (Dec 17) a site's own
    AI-written summary box (the Google blog's 'Read AI-generated summary'), which is not the article."""
    from html.parser import HTMLParser
    VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'source', 'track', 'wbr'}
    SKIP = {'script', 'style', 'nav', 'footer', 'header', 'aside', 'figure', 'form', 'noscript', 'template'}

    class P(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True); self.st = []; self.out = []; self.cur = None
        def handle_starttag(self, tag, attrs):
            if tag in VOID: return
            a = dict(attrs); bad = tag in SKIP or bool(SUMMARY_BOX.search((a.get('class') or '') + ' ' + (a.get('id') or ''))) or any(COMMENTS.match(x) for x in ((a.get('class') or '') + ' ' + (a.get('id') or '')).split())
            if not bad and (SR_ONLY.search((a.get('class') or '') + ' ' + (a.get('id') or '')) or 'hidden' in a):
                bad = 'quiet'   # inside a paragraph: left out of the text, the paragraph is kept
            self.st.append((tag, bad))
            if tag == 'p' and self.cur is None and not any(b is True for _, b in self.st): self.cur = []
        def handle_endtag(self, tag):
            if tag in VOID: return
            while self.st:
                t, _ = self.st.pop()
                if t == 'p' and self.cur is not None and not any(x == 'p' for x, _ in self.st):
                    t_ = re.sub(r'\s+', ' ', ''.join(self.cur)).strip(); self.cur = None
                    if t_: self.out.append(t_)
                if t == tag: break
        def handle_data(self, d):
            if self.cur is not None and not any(b for _, b in self.st): self.cur.append(d)
    q = P()
    try: q.feed(h); q.close()
    except Exception: pass
    return q.out


