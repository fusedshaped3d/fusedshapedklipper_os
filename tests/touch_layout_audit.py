"""Fused Touch layout audit: visits every page, sheet and sub-page at several screen sizes and reports any
text or box that spills outside its container (cut letters, text over badges, boxes past the screen edge).
Ellipsis truncation on purpose (text-overflow: ellipsis) is allowed. Exit code 1 if anything spills."""
import asyncio, os, sys, pathlib, json
from playwright.async_api import async_playwright
ROOT = pathlib.Path(__file__).resolve().parent.parent
URL = (ROOT / 'dashboard' / 'index.html').as_uri() + '?test&touch=1'
SIZES = [(480, 272), (800, 480), (1024, 600), (1280, 720), (480, 800), (720, 1280)]
ONLY = os.environ.get('SIZES')
if ONLY: SIZES = [tuple(map(int, s.split('x'))) for s in ONLY.split(',')]
INIT = "for(const [k,v] of [['hSeen','1e12'],['popDue','false'],['mtNotice','false'],['setupDone','true'],['ftSetup','true']])localStorage.setItem('fused.'+k,v)"
CHECK = r"""(()=>{const out=[],W=innerWidth,H=innerHeight;
 const boxes=[...document.querySelectorAll('#ft button,#ft .ft-li,#ft .ft-chip,#ft .ft-card,#ft .ft-bt,#ft .ft-kv>div,#ft .ft-file,#ft .ft-tool,#ft .ft-gate,#ft .ft-sl,#ft .ft-pb,#ft .ft-steps span,#ft .ft-jinfo')];
 const vis=e=>{const r=e.getBoundingClientRect();if(!r.width||!r.height)return false;const s=getComputedStyle(e);return s.visibility!=='hidden'&&s.display!=='none'};
 const name=e=>(e.className&&typeof e.className==='string'?'.'+e.className.trim().split(/\s+/).slice(0,2).join('.'):e.tagName)+' "'+(e.innerText||'').replace(/\s+/g,' ').trim().slice(0,40)+'"';
 for(const b of boxes){if(!vis(b))continue;const r=b.getBoundingClientRect();
  // the box itself off screen sideways (inside a page, not a scroller)
  let sc=b.parentElement,inScroll=false;while(sc&&sc.id!=='ft'){const s=getComputedStyle(sc);if(/(auto|scroll)/.test(s.overflowX)&&sc.scrollWidth>sc.clientWidth+1){inScroll=true;break}sc=sc.parentElement}
  if(!inScroll&&(r.left<-1||r.right>W+1))out.push('offscreen '+name(b)+' ['+Math.round(r.left)+','+Math.round(r.right)+']');
  // text that leaves the box
  const w=document.createTreeWalker(b,NodeFilter.SHOW_TEXT);let n;while(n=w.nextNode()){if(!n.textContent.trim())continue;const p=n.parentElement;if(!vis(p))continue;
   const cs=getComputedStyle(p);if(cs.textOverflow==='ellipsis'||getComputedStyle(b).textOverflow==='ellipsis')continue;
   let el=p,clipped=false;while(el&&el!==b){const s=getComputedStyle(el);if(s.textOverflow==='ellipsis'){clipped=true;break}el=el.parentElement}if(clipped)continue;
   const rg=document.createRange();rg.selectNodeContents(n);for(const q of rg.getClientRects()){if(q.width<1)continue;
    if(q.left<r.left-2||q.right>r.right+2||q.top<r.top-3||q.bottom>r.bottom+3){out.push('spill '+name(b)+' text "'+n.textContent.trim().slice(0,30)+'" box '+[r.left,r.right,r.top,r.bottom].map(Math.round)+' text '+[q.left,q.right,q.top,q.bottom].map(Math.round));break}}}
  // overlap of a badge with sibling text inside list rows
 }
 for(const li of document.querySelectorAll('#ft .ft-li')){if(!vis(li))continue;const ch=li.querySelector(':scope>.ft-chip');const sp=li.querySelector(':scope>span:not(.ft-chip)');if(!ch||!sp)continue;
  const a=ch.getBoundingClientRect(),w=document.createTreeWalker(sp,NodeFilter.SHOW_TEXT);let n;while(n=w.nextNode()){const rg=document.createRange();rg.selectNodeContents(n);for(const q of rg.getClientRects()){if(q.right>a.left+1&&q.left<a.right&&q.bottom>a.top&&q.top<a.bottom){out.push('overlap '+name(li));break}}}}
 return [...new Set(out)]})()"""
async def views(pg):
    async def c(sel, wait=500):
        for _ in range(3):
            try:
                if not await pg.query_selector(sel): return False
                await pg.locator(sel).first.click(force=True, timeout=3000); await pg.wait_for_timeout(wait); return True
            except Exception:
                await pg.wait_for_timeout(200)
        return False
    yield 'home-print'
    if await c('#ft [data-t=psmore]'): yield 'print-more'; await c('#ft [data-t=psmx]')
    await c('#ft [data-t=tq] >> nth=0') or await c('#ft .ft-chipg[data-t=tq]')
    for sub in ['tune', 'skip']:
        await c('#ft [data-t=go][data-p=more]');
        if await c(f'#ft [data-s={sub}]', 800): yield 'sub-' + sub
    await c('#ft [data-t=go][data-p=files]', 1500); yield 'files'
    await c('#ft [data-t=go][data-p=ctl]'); yield 'ctl-temp'
    if await c('#ft [data-t=kpo] >> nth=0'): yield 'keypad'; await c('#ft [data-t=kpx]')
    await c('#ft [data-t=ctl][data-c=move]'); yield 'ctl-move'
    await c('#ft [data-t=ctl][data-c=fan]', 1200); yield 'ctl-fan'
    await c('#ft [data-t=go][data-p=tools]', 1200); yield 'tools'
    if await c('#ft .ft-path g[data-t=gate] circle >> nth=0'): yield 'gate'
    await c('#ft [data-t=go][data-p=more]'); yield 'more'
    for sub in ['cal', 'macros', 'update', 'link', 'hist', 'spools', 'mesh', 'console', 'models', 'tag', 'hw']:
        await c('#ft [data-t=go][data-p=more]')
        if await c(f'#ft [data-s={sub}]', 1200): yield 'sub-' + sub
    await c('#ft [data-t=go][data-p=more]')
    if await c('#ft [data-s=spools]', 1000) and await c('#ft [data-t=spnew]'): yield 'spool-wizard'
    await c('#ft [data-t=go][data-p=more]')
    if await c('#ft [data-t=wzopen]'):
        for k in range(6):
            yield f'wizard-{k}'; await c('#ft [data-t=wz][data-d="1"]', 700)
    await pg.evaluate("window.__fused.G('CANCEL_PRINT\\nSDCARD_RESET_FILE')"); await pg.wait_for_timeout(1500)
    await c('#ft [data-t=endok]'); await c('#ft [data-t=go][data-p=home]', 800); yield 'home-idle'
async def main():
    bad = {}
    async with async_playwright() as p:
        b = await p.chromium.launch(executable_path=os.environ.get('CHROME', '/usr/bin/google-chrome'), args=['--no-sandbox'])
        for w, h in SIZES:
            pg = await b.new_page(viewport={'width': w, 'height': h}); await pg.add_init_script(INIT)
            errs = []; pg.on('pageerror', lambda e: errs.append(str(e)))
            await pg.goto(URL); await pg.wait_for_timeout(5000)
            async for v in views(pg):
                await pg.wait_for_timeout(250)
                r = await pg.evaluate(CHECK)
                if r: bad[f'{w}x{h} {v}'] = r
                if os.environ.get('SHOTS'): await pg.screenshot(path=f"{os.environ['SHOTS']}/{w}x{h}_{v}.png")
            if errs: bad[f'{w}x{h} errors'] = errs[:3]
            await pg.close()
        await b.close()
    for k, v in bad.items():
        print(k); [print('   ', x) for x in v[:8]]
    n = sum(len(v) for v in bad.values()); print('layout audit:', n, 'problems'); sys.exit(1 if n else 0)
asyncio.run(main())
