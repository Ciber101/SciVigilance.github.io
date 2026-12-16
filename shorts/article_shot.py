"""Real article page shots for shorts (Tommy, Dec 16: "ACTUAL article crops with an orange underline for where the ai
is speaking about", "article scrolling with the orange underline").

capture(url, html, sentence, out_jpg) renders the source article's own page in a headless browser already on the PC
(Edge or Chrome, nothing installed), at phone width, with the article's sentence placed near the top of the view,
and returns where each of the sentence's words is on the picture, so render.py can scroll the page and draw the
underline under the words as they are said.

How the word places are found without touching the page: the window is twice the view's height; the top half is the
page as it is, and in the bottom half a small block of a unique color sits exactly one view below each word. The
picture's top half is kept; the colored blocks give the word boxes. The site's own scripts are left out (no pop-ups,
no layout changes after the page is measured); fixed bars, cookie banners and dialogs are hidden.
"""
import html as _html, json, os, re, shutil, subprocess, sys, tempfile

VIEW_W, VIEW_H, AT, DPR = 540, 1500, 430, 2   # css px: phone width; the sentence starts 430 px down the view
BROWSERS = [os.environ.get('SV_BROWSER', ''),
            r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe', r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
            r'C:\Program Files\Google\Chrome\Application\chrome.exe', r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
            '/usr/bin/google-chrome', '/usr/bin/chromium']

JS = r"""
(function(){
var TARGET=%s, VH=%d, AT=%d, hid=false, marks=[];
function norm(c){c=c.toLowerCase(); if(c=='\u2018'||c=='\u2019')return "'"; if(c=='\u201c'||c=='\u201d')return '"'; if(c=='\u2013'||c=='\u2014')return '-'; return c;}
function hide(){
  if(hid)return; hid=true;
  var all=document.querySelectorAll('body *');
  for(var i=0;i<all.length;i++){var cs=getComputedStyle(all[i]); if(cs.position=='fixed'||cs.position=='sticky') all[i].style.setProperty('display','none','important');}
  var dl=document.querySelectorAll('dialog,[role=dialog],[aria-modal=true],[class*=cookie],[id*=cookie],[class*=consent],[id*=consent]');
  for(var i=0;i<dl.length;i++) dl[i].style.setProperty('display','none','important');
  document.documentElement.style.setProperty('overflow','visible','important'); document.body.style.setProperty('overflow','visible','important');
}
function measure(){
 try{
  hide();
  var root=document.documentElement;
  for(var i=0;i<marks.length;i++) marks[i].remove(); marks=[];
  root.style.transform='none'; void root.offsetHeight;   // measured where the page is laid out now (web fonts swap in late)
  var w=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT,null), n, full='', map=[], sp=true;
  while(n=w.nextNode()){
   var p=n.parentElement; if(!p)continue; var t=p.tagName; if(t=='SCRIPT'||t=='STYLE'||t=='NOSCRIPT')continue;
   if(!p.offsetParent) continue;
   var s=n.nodeValue;
   for(var k=0;k<s.length;k++){var c=s[k]; if(/\s/.test(c)){ if(!sp){full+=' '; map.push([n,k]); sp=true;} } else { full+=norm(c); map.push([n,k]); sp=false; } }
  }
  var tg=''; for(var k=0;k<TARGET.length;k++){var c=TARGET[k]; tg+=/\s/.test(c)?' ':norm(c);} tg=tg.replace(/ +/g,' ').trim();
  var at=full.indexOf(tg), len=tg.length;
  if(at<0){ var h=tg.slice(0,Math.min(70,tg.length)); at=full.indexOf(h); len=h.length; }
  if(at<0){ document.title='SV_NOTFOUND'; return; }
  var boxes=[], i0=at;
  for(var k=at;k<=at+len;k++){
   if(k==at+len||full[k]==' '){
    if(k>i0){ var r=document.createRange(); try{ r.setStart(map[i0][0],map[i0][1]); r.setEnd(map[k-1][0],map[k-1][1]+1);
      var rs=r.getClientRects(), b=null; for(var j=0;j<rs.length;j++){ if(rs[j].width>0){ b=rs[j]; break; } } boxes.push(b?[b.left+scrollX,b.top+scrollY,b.width,b.height]:null);
     }catch(e){ boxes.push(null); } }
    i0=k+1;
   }
  }
  var first=null; for(var j=0;j<boxes.length;j++) if(boxes[j]){first=boxes[j];break;}
  if(!first){ document.title='SV_NOTFOUND'; return; }
  var rr=root.getBoundingClientRect(), ox=rr.left+scrollX, oy=rr.top+scrollY;
  root.style.position='relative';
  for(var j=0;j<boxes.length;j++){ var b=boxes[j]; if(!b)continue;
   var d=document.createElement('div');
   d.setAttribute('style','position:absolute;margin:0;padding:0;border:0;z-index:2147483647;left:'+(b[0]-ox+2)+'px;top:'+(b[1]-oy+VH+2)+'px;width:'+Math.max(2,b[2]-4)+'px;height:'+Math.max(2,b[3]-4)+'px;background:rgb(7,251,'+(j+10)+')');
   root.appendChild(d); marks.push(d); }
  root.style.transform='translateY('+(-(first[1]-AT))+'px)';
  document.title='SV_OK';
 }catch(e){ document.title='SV_ERR '+e; }
}
var started=false;
function start(){   // Dec 16: words were measured in the fallback font, then the page's own font came in; every face is loaded
  if(started)return; started=true;   // first, and the words are measured again whenever a font arrives, and every 0.7 s to the end
  var ps=[]; try{ document.fonts.forEach(function(f){ ps.push(f.load().catch(function(){})); }); }catch(e){}
  Promise.all(ps).then(function(){ setTimeout(measure,200); });
  try{ document.fonts.addEventListener('loadingdone',function(){ setTimeout(measure,50); }); }catch(e){}
  measure(); setInterval(measure,700); }
window.addEventListener('load',function(){ (document.fonts&&document.fonts.ready?document.fonts.ready:Promise.resolve()).then(function(){ setTimeout(start,400); }); });
document.addEventListener('DOMContentLoaded',function(){ setTimeout(start,6000); });
})();
"""


def browser():
    return next((b for b in BROWSERS if b and os.path.exists(b)), None)


def local_page(url, page, sentence):
    """The article's own page with its scripts left out, a base address so its styles and pictures load, and the
    measuring script added at the end."""
    h = re.sub(r'<script\b[^>]*>.*?</script\s*>', '', page, flags=re.S | re.I)
    h = re.sub(r'<script\b[^>]*/>', '', h, flags=re.I)
    h = re.sub(r'<meta[^>]+http-equiv=["\']?(refresh|content-security-policy)[^>]*>', '', h, flags=re.I)
    h = re.sub(r'<base\b[^>]*>', '', h, flags=re.I)
    h = re.sub(r'\s(data-src|data-lazy-src)=', ' src=', h, flags=re.I)   # lazy pictures that need the site's script
    base = f'<base href="{_html.escape(url, quote=True)}"><meta name="viewport" content="width=device-width,initial-scale=1">'
    h = re.sub(r'<head\b[^>]*>', lambda m: m.group(0) + base, h, count=1, flags=re.I) if re.search(r'<head\b', h, re.I) else base + h
    js = '<script>' + JS % (json.dumps(sentence), VIEW_H, AT) + '</script>'
    return re.sub(r'</body\s*>', lambda m: js + '</body>', h, count=1, flags=re.I) if re.search(r'</body', h, re.I) else h + js


def capture(url, page, sentence, out_jpg, timeout=60):
    """Returns {'img': out_jpg, 'boxes': [[x0, y0, x1, y1] or None per word], 'w', 'h'} in picture pixels, or None."""
    import numpy as np
    from PIL import Image
    b = browser()
    if not b: print('    article shot: no Edge or Chrome found'); return None
    tmp = tempfile.mkdtemp(prefix='svart_')
    try:
        hp = os.path.join(tmp, 'page.html'); png = os.path.join(tmp, 'shot.png')
        open(hp, 'w', encoding='utf-8').write(local_page(url, page, sentence))
        cmd = [b, '--headless', '--disable-gpu', '--hide-scrollbars', '--no-first-run', '--no-default-browser-check', '--mute-audio',
               '--disable-extensions', '--disable-notifications', f'--user-data-dir={os.path.join(tmp, "prof")}', '--force-color-profile=srgb',
               f'--force-device-scale-factor={DPR}', f'--window-size={VIEW_W},{2 * VIEW_H}', '--virtual-time-budget=20000',
               f'--screenshot={png}', 'file:///' + hp.replace('\\', '/').lstrip('/')]
        try: subprocess.run(cmd, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired: print('    article shot: browser timed out'); return None
        if not os.path.exists(png): print('    article shot: no picture'); return None
        im = np.asarray(Image.open(png).convert('RGB'))
        H2 = VIEW_H * DPR
        if im.shape[0] < 2 * H2 - 4: print(f'    article shot: picture {im.shape} too small'); return None
        top, bot = im[:H2], im[H2:]
        words = len(sentence.split()); boxes = []
        mk = (bot[..., 0] == 7) & (bot[..., 1] == 251)
        for j in range(words):
            m = mk & (bot[..., 2] == j + 10)
            ys, xs = np.nonzero(m)
            if len(xs) < 6: boxes.append(None); continue
            boxes.append([int(xs.min()) - 4, int(ys.min()) - 4, int(xs.max()) + 5, int(ys.max()) + 5])
        got = [x for x in boxes if x]
        if len(got) < max(3, 0.6 * words): print(f'    article shot: sentence found for {len(got)} of {words} words'); return None
        if np.asarray(top, np.float32).std() < 12: print('    article shot: page came out blank'); return None
        Image.fromarray(top).save(out_jpg, quality=92)
        return {'img': out_jpg, 'boxes': boxes, 'w': int(top.shape[1]), 'h': int(top.shape[0])}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':   # python article_shot.py page.html "sentence" out.jpg
    r = capture('https://example.com/', open(sys.argv[1], encoding='utf-8').read(), sys.argv[2], sys.argv[3])
    print(json.dumps(r))
