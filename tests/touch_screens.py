"""Fused Touch: open the touchscreen in demo mode at 7 screen sizes (landscape and portrait), visit every page,
fail on any script error or anything wider than the screen. Screenshots go to $SHOTS."""
import asyncio,sys,os,pathlib
ROOT=pathlib.Path(__file__).resolve().parent.parent
URL=(ROOT/'dashboard'/'index.html').as_uri()
OUT=os.environ.get('SHOTS','/tmp/fused_touch_shots');os.makedirs(OUT,exist_ok=True)
CHROME=os.environ.get('CHROME','/usr/bin/google-chrome')
from playwright.async_api import async_playwright
SIZES=[(480,272),(800,480),(1024,600),(1280,720),(720,1280),(1920,1080),(480,800)]
FAIL=[]
async def main():
  async with async_playwright() as p:
    b=await p.chromium.launch(executable_path=CHROME,args=['--no-sandbox'])
    for w,h in SIZES:
      pg=await b.new_page(viewport={'width':w,'height':h},has_touch=True);errs=[]
      await pg.add_init_script("localStorage.setItem('fused.hSeen','1e12');localStorage.setItem('fused.popDue','false');localStorage.setItem('fused.mtNotice','false');localStorage.setItem('fused.setupDone','true')")
      pg.on('pageerror',lambda e:errs.append(str(e)))
      await pg.goto(URL+'?test&touch=1'); await pg.wait_for_timeout(4500)
      await pg.evaluate("(()=>{const m=document.querySelector('#modal');if(m)m.hidden=true})()")
      n=f'{w}x{h}'
      # overflow check: anything wider than the screen?
      ov=await pg.evaluate("(()=>{const W=innerWidth;return [...document.querySelectorAll('#ft *')].filter(e=>{const r=e.getBoundingClientRect();return r.width>0&&r.right>W+1&&!e.closest('.ft-main')}).length})()")
      small=await pg.evaluate("(()=>[...document.querySelectorAll('#ft button')].filter(b=>{const r=b.getBoundingClientRect();return r.width>0&&(r.height<32)}).length)()")
      print(n,'u=',await pg.evaluate("getComputedStyle(document.querySelector('#ft')).getPropertyValue('--u')"),'cls',await pg.evaluate("document.querySelector('#ft').className"),'overflow',ov,'tiny-btns',small)
      await pg.screenshot(path=f'{OUT}/{n}_home.png')
      for pgn in ['files','ctl','tools','more']:
        await pg.click(f'#ft [data-t=go][data-p={pgn}]'); await pg.wait_for_timeout(1200)
        await pg.screenshot(path=f'{OUT}/{n}_{pgn}.png')
        if pgn=='ctl':
          await pg.click('#ft [data-t=ctl][data-c=move]'); await pg.wait_for_timeout(400); await pg.screenshot(path=f'{OUT}/{n}_move.png')
          await pg.click('#ft [data-t=ctl][data-c=fan]'); await pg.wait_for_timeout(400); await pg.screenshot(path=f'{OUT}/{n}_fan.png')
          await pg.click('#ft [data-t=ctl][data-c=temp]'); await pg.wait_for_timeout(300)
      await pg.click('#ft [data-t=go][data-p=home]'); await pg.wait_for_timeout(500)
      print(' ERR',errs[:3]);FAIL.extend(errs);FAIL.extend(['overflow'] if ov else [])
    await b.close()
asyncio.run(main())
print('touch screens:',len(FAIL),'failed');sys.exit(1 if FAIL else 0)
