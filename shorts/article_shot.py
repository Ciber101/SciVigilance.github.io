"""Real article page shots for shorts (Tommy, Dec 16: "ACTUAL article crops with an orange underline for where the ai
is speaking about", "article scrolling with the orange underline").

capture(url, html, sentence, out_jpg) renders the source article's own page in a headless browser already on the PC
(Edge or Chrome, nothing installed), at phone width, with the article's sentence placed near the top of the view,
and returns where each of the sentence's words is on the picture, so render.py can scroll the page and draw the
underline under the words as they are said.

How the word places are found: the window is twice the view's height; the top half is the page as it is, and each
word of the sentence carries a small block of a unique color that the page paints exactly one view below the word, in
the bottom half (so the blocks move with the text if a font or picture arrives late). The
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
var TARGET=%s, VH=%d, AT=%d, hid=false, SRC=%s, PHOTO=SRC!==null, pOnly=null;
function norm(c){c=c.toLowerCase(); if(c=='\u2018'||c=='\u2019')return "'"; if(c=='\u201c'||c=='\u201d')return '"'; if(c=='\u2013'||c=='\u2014')return '-'; return c;}
function hide(){
  if(hid)return; hid=true;
  var all=document.querySelectorAll('body *');
  for(var i=0;i<all.length;i++){var cs=getComputedStyle(all[i]); if(cs.position=='fixed'||cs.position=='sticky') all[i].style.setProperty('display','none','important');}
  var dl=document.querySelectorAll('dialog,[role=dialog],[aria-modal=true],[class*=cookie],[id*=cookie],[class*=consent],[id*=consent]');
  for(var i=0;i<dl.length;i++) dl[i].style.setProperty('display','none','important');
  document.documentElement.style.setProperty('overflow','visible','important'); document.body.style.setProperty('overflow','visible','important');
}
var wrapped=false, firstW=null, lastW=null, figM=null, VW=%d;
function wrap(){   // Dec 16: each word of the sentence gets its own marker, painted one view below the word by the page itself,
  hide();          // so a late font or picture that moves the text moves the markers with it (measuring once went stale)
  var full, map;
  function collect(all){
   var w=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT,null), n, sp=true; full=''; map=[];
   while(n=w.nextNode()){
    var p=n.parentElement; if(!p)continue; var t=p.tagName; if(t=='SCRIPT'||t=='STYLE'||t=='NOSCRIPT'||t=='TEXTAREA'||t=='TEMPLATE')continue;
    if(!all&&!p.offsetParent) continue;
    if(quiet(p)) continue;   // Dec 17: screen-reader-only text, like "(opens in a new window)"
    var s=n.nodeValue;
    for(var k=0;k<s.length;k++){var c=s[k]; if(/\s/.test(c)){ if(!sp){full+=' '; map.push([n,k]); sp=true;} } else { full+=norm(c); map.push([n,k]); sp=false; } }
   }
  }
  function quiet(p){ if(p.__q!==undefined) return p.__q; var q=false;
   for(var e=p,d=0;e&&e!==document.body&&d<4;e=e.parentElement,d++){
    var c=(e.className&&e.className.baseVal!==undefined?e.className.baseVal:e.className)||'';
    if(/sr[-_]?only|visually[-_]?hidden|screen[-_]?reader|\ba11y\b|assistive|offscreen|hide[-_]?text/i.test(c+' '+(e.id||''))){ q=true; break; }
    var r=e.getBoundingClientRect(); if(r.width<=2&&r.height<=2&&getComputedStyle(e).position=='absolute'){ q=true; break; } }
   p.__q=q; return q; }
  var tg=''; for(var k=0;k<TARGET.length;k++){var c=TARGET[k]; tg+=/\s/.test(c)?' ':norm(c);} tg=tg.replace(/ +/g,' ').trim();
  var at, len;
  function pull(k){ for(var e=map[k][0].parentElement;e&&e!==document.body;e=e.parentElement){   // a pull quote repeats the text
    if(/pull-?quote|pullquote/i.test((e.className&&e.className.baseVal!==undefined?e.className.baseVal:e.className)||'')) return true; } return false; }
  function first(x){ var k=full.indexOf(x), f=k; while(k>=0&&pull(k)){ k=full.indexOf(x,k+1); } return k>=0?k:f; }
  function find(){ at=first(tg); len=tg.length;
   if(at<0){ var h=tg.slice(0,Math.min(70,tg.length)); at=first(h); len=h.length; } }
  collect(false); find(); var hiddenText=false;
  if(at<0&&tg){ collect(true); find(); hiddenText=true; }
  if(at>=0&&tg){   // Dec 17: the Google blog keeps its article in a part only its own script shows (or fades in); show it
   {
    var seen=[];
    for(var k=at;k<at+len;k++){ var e=map[k][0].parentElement; if(seen.indexOf(e)>=0)continue; seen.push(e);
     for(;e&&e!==document.body;e=e.parentElement){ var cs=getComputedStyle(e);
      if(e.hasAttribute('hidden')) e.removeAttribute('hidden');
      if(e.getAttribute('aria-hidden')=='true') e.removeAttribute('aria-hidden');
      if(cs.display=='none') e.style.setProperty('display','block','important');
      if(cs.visibility=='hidden') e.style.setProperty('visibility','visible','important');
      if(cs.opacity=='0') e.style.setProperty('opacity','1','important');
      if(cs.maxHeight!='none'&&parseFloat(cs.maxHeight)<50) e.style.setProperty('max-height','none','important');
      if(cs.height=='0px') e.style.setProperty('height','auto','important');
      if(cs.transform&&cs.transform!='none'&&e.hasAttribute('data-reveal-animation')) e.style.setProperty('transform','none','important'); } }
    if(hiddenText){ collect(false); find(); }
   }
  }
  if(at<0||!tg){ if(PHOTO){ pOnly=true; return true; } document.title='SV_NOTFOUND'; return false; }
  var segs=[], i0=at, j=0;          // [node, start, end, word number], one per text node a word touches
  for(var k=at;k<=at+len;k++){
   if(k==at+len||full[k]==' '){
    if(k>i0){ var a=i0; for(var q=i0;q<k;q++){ if(q==k-1||map[q+1][0]!==map[a][0]){ segs.push([map[a][0],map[a][1],map[q][1]+1,j]); a=q+1; } } j++; }
    i0=k+1;
   }
  }
  var ws=[];
  for(var x=segs.length-1;x>=0;x--){   // from the end, so the places still to wrap stay right
   var g=segs[x], node=g[0];
   if(g[2]<node.nodeValue.length) node.splitText(g[2]);
   var mid=g[1]>0?node.splitText(g[1]):node;
   var sw=document.createElement('sv-w'); sw.setAttribute('style','position:relative !important;display:inline !important');
   mid.parentNode.insertBefore(sw,mid); sw.appendChild(mid);
   var m=document.createElement('sv-m');
   m.setAttribute('style','position:absolute !important;display:block !important;left:2px !important;right:2px !important;top:2px !important;bottom:2px !important;margin:0 !important;padding:0 !important;border:0 !important;z-index:2147483647 !important;transform:translateY('+VH+'px) !important;background:rgb(7,251,'+(g[3]+10)+') !important');
   sw.appendChild(m); ws.unshift(sw);
   for(var e=sw.parentElement;e&&e!==document.documentElement;e=e.parentElement){   // nothing above the words may clip the markers
    var cs=getComputedStyle(e);
    if(cs.overflow!='visible'||cs.overflowX!='visible'||cs.overflowY!='visible') e.style.setProperty('overflow','visible','important');
    if(cs.clipPath&&cs.clipPath!='none') e.style.setProperty('clip-path','none','important');
    if(cs.contain&&cs.contain!='none') e.style.setProperty('contain','none','important');
   }
  }
  firstW=ws[0]; lastW=ws[ws.length-1]; return true;
}
function tidy(){   // players, ads and empty boxes (pictures the site's own script would have filled) read as dark blocks
  // Dec 17 (v38): NVIDIA's text links were underlined, so every line had several underlines beside the orange one
  var ls=document.createElement('style'); ls.textContent='p a,p a *,li a,li a *,blockquote a,blockquote a *{text-decoration:none !important;border-bottom:0 !important;box-shadow:none !important;background-image:none !important}';
  (document.head||document.documentElement).appendChild(ls);
  var q=document.querySelectorAll('iframe,video,object,embed,[class*=jwplayer],[class*=player],[class*=advert],[id*=advert],[class*=ad-slot],[class*=dfp],[class*=taboola],[class*=outbrain]');
  for(var i=0;i<q.length;i++) if(!q[i].querySelector('sv-w')) q[i].style.setProperty('display','none','important');
  var b=document.querySelectorAll('div,figure,aside,section,picture');
  for(var i=0;i<b.length;i++){ var e=b[i]; if(e.offsetHeight<60||e.querySelector('sv-w,svg,canvas')) continue;
   if((e.innerText||'').trim()) continue;
   var im=e.querySelectorAll('img'), ok=false; for(var k=0;k<im.length;k++) if(im[k].complete&&im[k].naturalWidth>40) ok=true;
   if(!ok) e.style.setProperty('display','none','important'); }
  // Dec 17 (v8): the site's newsletter box, 'You may like' links and other photo-of-the-day teasers showed in the crop
  var JUNK=/^(recent|latest|related|more) (blogs|posts|articles|stories|news)$|^(read|see|view|browse) all\b[^\n]{0,80}$|sign ?up (to|for) [^\n]{0,40}newsletters?|test your [^\n]{0,30}(smarts|knowledge)|take (our|the|this) [^\n]{0,20}quiz|^(read|load|show|see) more$|newsletter sign ?up|you may like|related (articles|stories|content)|recommended (for you|videos|stories)|more from |most (popular|read)|photo of the day for|subscribe (now|today|to)|join (our|the) (newsletter|club)|follow us on|read more:|trending now|sponsored|sponsor me|sponsor (&|and) subscribe|more recent articles|^(previous|next)( post| article)?:\s|^this is .{0,200} posted on|^posted .{0,60} (at|on) \d|on patreon|watch it free|our latest video|support us on/i;   // Dec 17 (v22): a 'latest video, free on Patreon' box   // Dec 17 (v19): a blog's sidebar, sponsor box and post links
  var c=document.querySelectorAll('div,aside,section,form,ul,figure,a,p');
  for(var i=0;i<c.length;i++){ var e=c[i]; if(e.querySelector('sv-w')||e.tagName=='SV-W') continue;
   var t=(e.innerText||e.textContent||'').trim(); if(t.length>1500) continue;
   if(JUNK.test(t)) e.style.setProperty('display','none','important');
   else if(/relevant-terms|post-tags|entry-tags|tag-?list|article-tags|item-tag|metabox|recent-articles|entryfooter|sidebar|\bcta\b|-cta\b|promo|author-footer|author-bio|crumb|td-category|entry-categor|post-categor|cat-links/i.test(String(e.className&&e.className.baseVal!==undefined?e.className.baseVal:e.className||''))&&t.length<400) e.style.setProperty('display','none','important');
   else if(/related-?posts?|recent-?posts?|relatedpost/i.test(String(e.className&&e.className.baseVal!==undefined?e.className.baseVal:e.className||''))) e.style.setProperty('display','none','important');   // Dec 17 (v33): 'Recent Blogs' cards
   else if(/(^|\s)(tags|post-author-list|post-author|around-the-web|author-box|about-author)(\s|$)|tags__|author-footer|author-bio/i.test(String(e.className&&e.className.baseVal!==undefined?e.className.baseVal:e.className||''))) e.style.setProperty('display','none','important');   // Dec 17 (v24): a tag row, 'About the author' and 'Around the Web' after the story
   else if(t.length<400&&/^(topics|tags|filed under|related topics)\s*(:|\n)|^when you (buy|purchase|shop) (through|via|using) (links|our links)|we may earn (a small |an affiliate )?commission/i.test(t)) e.style.setProperty('display','none','important'); }   // Dec 17 (v17): the page's tag row and affiliate note at the end
  // Dec 17 (v32): Live Science's sign-up box (email field and SIGN ME UP) under the story's sentences
  var em=document.querySelectorAll('input[type=email],input[name*=mail],input[placeholder*=mail i]');
  for(var i=0;i<em.length;i++){ var n=em[i], top=n; for(var up=0;up<6&&n.parentElement&&n.parentElement.tagName!='BODY';up++){ n=n.parentElement; if(n.querySelector('sv-w')) break; if((n.innerText||'').trim().length<500) top=n; }
   top.style.setProperty('display','none','important'); }
  var hh=document.querySelectorAll('h2,h3,h4,h5,strong,b');   // Dec 17 (v18): 'For More Information' and its links, after the story
  for(var i=0;i<hh.length;i++){ var e=hh[i]; if(e.querySelector('sv-w')) continue;
   if(!/^(for more information|more information|further reading|learn more|references|sources|related links|more on this|more recent articles|recent articles|recent posts|related posts|recent blogs|latest blogs|related blogs|more blogs|latest posts|latest news)\s*:?$/i.test((e.innerText||'').trim())) continue;
   var blk=(e.tagName=='STRONG'||e.tagName=='B')&&e.parentElement&&e.parentElement.tagName=='P'?e.parentElement:e;
   for(var n=blk;n;n=n.nextElementSibling){ if(n.querySelector&&n.querySelector('sv-w')) break; n.style.setProperty('display','none','important'); } }
  var hc=document.querySelectorAll('div,aside,section,p');   // a 'Verified human-written by ...' or 'Made by humans' card
  for(var i=0;i<hc.length;i++){ var e=hc[i]; if(e.querySelector('sv-w')) continue; var t=(e.innerText||'').trim();
   if(t.length<400&&/verified human[- ]written|made by humans|human-written by/i.test(t)) e.style.setProperty('display','none','important'); }
  var ft=document.querySelectorAll('footer,nav,[role=contentinfo],[role=navigation],div,ul,section');   // Dec 17 (v19): the site footer (copyright, year archive links)
  for(var i=0;i<ft.length;i++){ var e=ft[i]; if(e.querySelector('sv-w')) continue; var t=(e.innerText||'').trim(), tg=e.tagName;
   var ys=0, as=e.querySelectorAll('a'); for(var k=0;k<as.length;k++) if(/^(19|20)\d\d$/.test((as[k].innerText||'').trim())) ys++;
   if(/^(FOOTER|NAV)$/.test(tg)||/^(contentinfo|navigation)$/.test(e.getAttribute('role')||'')||(t.length<1500&&!e.querySelector('img,picture,figure')&&(ys>=5||(/\u00a9|copyright/i.test(t)&&as.length>=3)))) e.style.setProperty('display','none','important'); }
  var sh=document.querySelectorAll('[class*=share i],[class*=social i],[id*=share i],[aria-label*=hare]');   // Dec 17 (v21): share buttons over the photo
  for(var i=0;i<sh.length;i++){ var e=sh[i]; var bigim=0, ims_=e.querySelectorAll('img'); for(var q=0;q<ims_.length;q++) if((ims_[q].naturalWidth||ims_[q].width||0)>100) bigim++;   // v33: 4 share icons are not a gallery
   if(bigim>3) continue; if(e.querySelector('sv-w')) continue;
   if((e.innerText||'').trim().length<200&&!(e.tagName=='IMG'&&e.naturalWidth>200)) e.style.setProperty('display','none','important'); }
  // Dec 17 (v27): Robohub's 'share this:' label and its row of share links (no 'share' in any class name)
  var sl=document.querySelectorAll('a[href*="twitter.com/intent"],a[href*="x.com/intent"],a[href*="linkedin.com/share"],a[href*="facebook.com/sharer"],a[href*="reddit.com/submit"],a[href*="printfriendly"],a[href*="mailto:?"],a[href*="bsky.app/intent"]');
  for(var i=0;i<sl.length;i++){ var e=sl[i]; if(e.querySelector('sv-w')) continue; var pe=e.parentElement;
   if(pe&&pe.tagName!='BODY'&&!pe.querySelector('sv-w')&&(pe.innerText||'').trim().length<200) pe.style.setProperty('display','none','important'); else e.style.setProperty('display','none','important'); }
  var sx=document.querySelectorAll('div,span,p,strong,b');
  for(var i=0;i<sx.length;i++){ var e=sx[i]; if(e.querySelector('sv-w')) continue; if(/^share( this( (article|story|post|page))?| on social( media)?| (it|via|on))?\s*:?$/i.test((e.innerText||'').trim())) e.style.setProperty('display','none','important'); }
  // Dec 17 (v27): 'tags: events, human-robot interaction' written straight into the story's box: the label, its links
  // and the commas between them
  var tw=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT,null), tn, tl=[];
  while((tn=tw.nextNode())) if(/^\s*(tags|tagged|topics|filed under)\s*:\s*$/i.test(tn.nodeValue)&&tn.nextSibling) tl.push(tn);
  for(var i=0;i<tl.length;i++){ var n=tl[i], run=[n], m=n.nextSibling, ok=false;
   while(m&&((m.nodeType==3&&/^[\s,;|]*$/.test(m.nodeValue))||(m.nodeType==1&&m.tagName=='A'&&!m.querySelector('sv-w,img')))){ if(m.nodeType==1) ok=true; run.push(m); m=m.nextSibling; }
   if(!ok) continue;
   for(var k=0;k<run.length;k++){ if(run[k].nodeType==3) run[k].nodeValue=''; else run[k].style.setProperty('display','none','important'); } }
  // Dec 17 (v29): IEEE Spectrum's 'READER RESPONSES' heading showed under the story; comment threads are not the article
  // (the heading was a ::before on .comment-headline)
  var cm=document.querySelectorAll('[class],[id]'), CMR=/^(([\w-]+__)?comments?([-_][\w-]+)?|commentlist|disqus\w*|coral[-_]\w+|spot-?im\w*|viafoura\w*|respond)$/i;
  for(var i=0;i<cm.length;i++){ var e=cm[i]; if(e.querySelector('sv-w')) continue; var ns=((e.getAttribute('class')||'')+' '+(e.id||'')).split(/\s+/);
   for(var k=0;k<ns.length;k++) if(ns[k]&&CMR.test(ns[k])){ e.style.setProperty('display','none','important'); break; } }
  var ch=document.querySelectorAll('h2,h3,h4,h5,div,span,p');
  for(var i=0;i<ch.length;i++){ var e=ch[i]; if(e.querySelector('sv-w')||e.children.length>2) continue;
   if(!/^(reader responses|comments?|\d+ comments?|leave a (reply|comment)|join the (conversation|discussion)|discussion)\s*:?$/i.test((e.innerText||'').trim())) continue;
   for(var n=e;n;n=n.nextElementSibling){ if(n.querySelector&&n.querySelector('sv-w')) break; n.style.setProperty('display','none','important'); } }
  // Dec 17 (v33): Boston Dynamics' Wistia player never loads here, so its picture stayed a blurred swatch on screen
  var bl=document.querySelectorAll('*');
  for(var i=0;i<bl.length;i++){ var e=bl[i]; if(e.querySelector('sv-w')||e.tagName=='SV-W') continue;
   var nm=e.tagName.toLowerCase(), f=getComputedStyle(e).filter||'';
   if((nm.indexOf('-')>0&&/player|video|embed|wistia|vimeo|youtube/.test(nm)&&!e.querySelector('img,video'))||/blur\(/.test(f)) e.style.setProperty('display','none','important'); }
  var sb=document.querySelectorAll('[class*=ai-summary],[id*=ai-summary],[class*=ai_summary]');   // a site's AI-written summary box
  for(var i=0;i<sb.length;i++) if(!sb[i].querySelector('sv-w')) sb[i].style.setProperty('display','none','important');
  var o=document.querySelectorAll('figure button,figure [role=button],figure [class*=expand],figure [class*=lightbox],figure [class*=fullscreen],figure [class*=enlarge],figure [class*=zoom]');   // the photo's own expand icon
  for(var i=0;i<o.length;i++) if(!o[i].querySelector('img,sv-w')&&o[i].tagName!='IMG') o[i].style.setProperty('display','none','important');
}
function measure(){
 try{
  if(!wrapped){ if(!wrap()) return; wrapped=true; }
  tidy();
  var root=document.documentElement;
  root.style.transform='none'; void root.offsetHeight;
  var rr=root.getBoundingClientRect(), fig=null, best=1e9;
  if(pOnly){   // Dec 17: the caption isn't on the page as text; the photo itself, found by its file name
   var ims=document.querySelectorAll('img'), pick=null;
   for(var i=0;i<ims.length;i++){ var e=ims[i], u=(e.currentSrc||e.src||''); if(SRC&&u.indexOf(SRC)<0) continue;
    if(!e.complete||e.naturalWidth<300) continue; var b=e.getBoundingClientRect(); if(b.width<VW*0.6||b.height<150) continue; pick=e; break; }
   if(!pick){ document.title='SV_NOPHOTO'; return; }
   firstW=lastW=pick; }
  var r=firstW.getBoundingClientRect(), ft=r.top-rr.top;
  var lw=lastW.getBoundingClientRect(), fb=lw.bottom-rr.top;
  if(pOnly) fig=[r.left-rr.left,ft,r.width,r.height];
  // Dec 17: the article's own photo next to the sentence (robots and AI have no free pictures of their own), so the
  // shot can show the photo with the underlined sentence. Nearest large picture just above the sentence, else just below.
  var im=document.querySelectorAll('img');
  for(var i=0;i<im.length&&!pOnly;i++){ var e=im[i]; if(!e.complete||e.naturalWidth<300||e.naturalHeight<180) continue;
   var b=e.getBoundingClientRect(); if(b.width<VW*0.6||b.height<150||b.height>VW*1.4) continue;
   var t=b.top-rr.top, bo=b.bottom-rr.top, d=(bo<=ft+2)?ft-bo:(t>=fb-2?(t-fb)+150:1e9);
   if(d<=(bo<=ft+2?380:330)&&d<best){best=d; fig=[b.left-rr.left,t,b.width,b.height];} }
  if(!figM){ figM=document.createElement('sv-f'); root.appendChild(figM); }
  var sh=ft-AT;
  if(fig){ figM.setAttribute('style','position:absolute !important;display:block !important;margin:0 !important;padding:0 !important;border:0 !important;z-index:2147483647 !important;left:'+(fig[0]+2)+'px !important;top:'+(fig[1]+2+VH)+'px !important;width:'+(fig[2]-4)+'px !important;height:'+(fig[3]-4)+'px !important;background:rgb(7,251,5) !important');
   if(fig[1]<ft||pOnly) sh=fig[1]-100; }
  else figM.setAttribute('style','display:none !important');
  root.style.transform='translateY('+(-sh)+'px)';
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


def local_page(url, page, sentence, photo=None):
    """The article's own page with its scripts left out, a base address so its styles and pictures load, and the
    measuring script added at the end."""
    h = re.sub(r'<script\b[^>]*>.*?</script\s*>', '', page, flags=re.S | re.I)
    h = re.sub(r'<script\b[^>]*/>', '', h, flags=re.I)
    h = re.sub(r'<meta[^>]+http-equiv=["\']?(refresh|content-security-policy)[^>]*>', '', h, flags=re.I)
    h = re.sub(r'<base\b[^>]*>', '', h, flags=re.I)
    h = re.sub(r'\s(data-src|data-lazy-src)=', ' src=', h, flags=re.I)   # lazy pictures that need the site's script
    base = f'<base href="{_html.escape(url, quote=True)}"><meta name="viewport" content="width=device-width,initial-scale=1">'
    h = re.sub(r'<head\b[^>]*>', lambda m: m.group(0) + base, h, count=1, flags=re.I) if re.search(r'<head\b', h, re.I) else base + h
    js = '<script>' + JS % (json.dumps(sentence), VIEW_H, AT, json.dumps(photo), VIEW_W) + '</script>'
    return re.sub(r'</body\s*>', lambda m: js + '</body>', h, count=1, flags=re.I) if re.search(r'</body', h, re.I) else h + js


def capture(url, page, sentence, out_jpg, timeout=60, photo=None):
    """Returns {'img': out_jpg, 'boxes': [[x0, y0, x1, y1] or None per word], 'fig': the article's photo next to the
    sentence [x0, y0, x1, y1] or None, 'w', 'h'} in picture pixels, or None. photo: the file name of the article's own
    photo whose caption the sentence is; the photo is shot even when the caption isn't on the page as text (no
    underline then)."""
    import numpy as np
    from PIL import Image
    b = browser()
    if not b: print('    article shot: no Edge or Chrome found'); return None
    tmp = tempfile.mkdtemp(prefix='svart_')
    try:
        hp = os.path.join(tmp, 'page.html'); png = os.path.join(tmp, 'shot.png')
        open(hp, 'w', encoding='utf-8').write(local_page(url, page, sentence, photo))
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
        fm = mk & (bot[..., 2] == 5); fig = None
        if fm.sum() > 2000:
            ys, xs = np.nonzero(fm); fig = [int(xs.min()) - 4, int(ys.min()) - 4, int(xs.max()) + 5, int(ys.max()) + 5]
        if photo is not None and fig and len(got) < max(3, 0.6 * words): boxes = []   # the photo alone, no underline
        elif len(got) < max(3, 0.6 * words): print(f'    article shot: sentence found for {len(got)} of {words} words'); return None
        if np.asarray(top, np.float32).std() < 12: print('    article shot: page came out blank'); return None
        Image.fromarray(top).save(out_jpg, quality=92)
        return {'img': out_jpg, 'boxes': boxes, 'fig': fig, 'w': int(top.shape[1]), 'h': int(top.shape[0])}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':   # python article_shot.py page.html "sentence" out.jpg
    r = capture('https://example.com/', open(sys.argv[1], encoding='utf-8').read(), sys.argv[2], sys.argv[3])
    print(json.dumps(r))
