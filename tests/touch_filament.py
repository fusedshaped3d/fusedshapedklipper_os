"""Fused Touch: filament unit (Happy Hare demo), gate colour, Spoolman new-spool wizard into a gate, temperature graph, setup wizard."""
import os,sys,pathlib
URL=(pathlib.Path(__file__).resolve().parent.parent/"dashboard"/"index.html").as_uri()
OUT=os.environ.get("SHOTS","/tmp/fused_touch_shots");os.makedirs(OUT,exist_ok=True)
FAIL=[]
import asyncio
from playwright.async_api import async_playwright
async def main():
  async with async_playwright() as p:
    b=await p.chromium.launch(executable_path=os.environ.get('CHROME','/usr/bin/google-chrome'),args=['--no-sandbox'])
    for w,h in [(800,480),(720,1280)]:
      pg=await b.new_page(viewport={'width':w,'height':h},has_touch=True);errs=[]
      await pg.add_init_script("localStorage.setItem('fused.hSeen','1e12');localStorage.setItem('fused.popDue','false');localStorage.setItem('fused.mtNotice','false');localStorage.setItem('fused.setupDone','true')")
      pg.on('pageerror',lambda e:errs.append(str(e)))
      await pg.goto(URL+'?test&touch=1');await pg.wait_for_timeout(6000)
      n=f'{w}x{h}';F="window.__fused"
      async def shot(k):await pg.screenshot(path=f'{OUT}/n_{n}_{k}.png')
      await pg.click('#ft [data-t=go][data-p=tools]');await pg.wait_for_timeout(1200);await shot('tools')
      await pg.locator('#ft .ft-path g[data-t=gate]').nth(2).locator('circle').first.click(force=True);await pg.wait_for_timeout(600);await shot('gate')
      await pg.click('#ft [data-t=gset][data-k=color][data-vv="#2f7dff"]');await pg.wait_for_timeout(1200)
      print(n,'gate2 colour now',await pg.evaluate(F+".S.status.mmu.gate_color[2]"))
      await pg.click('#ft [data-t=spfor]');await pg.wait_for_timeout(1500);await shot('spools')
      await pg.click('#ft [data-t=spnew]');await pg.wait_for_timeout(400)
      await pg.click('#ft [data-t=sw][data-vv=PETG]');await pg.click('#ft [data-t=swnext]');await pg.wait_for_timeout(200)
      await pg.click('#ft [data-t=sw][data-vv=e53935]');await pg.click('#ft [data-t=swnext]');await pg.wait_for_timeout(200)
      await pg.click('#ft [data-t=sw][data-vv="1000"]');await pg.wait_for_timeout(300);await shot('spnew')
      await pg.click('#ft [data-t=swnext]');await pg.wait_for_timeout(2500)
      print(n,'page',await pg.evaluate("document.querySelector('#ft .ft-nav .on').innerText"),'gate2 spool',await pg.evaluate(F+".S.status.mmu.gate_spool_id[2]"),'mat',await pg.evaluate(F+".S.status.mmu.gate_material[2]"))
      await pg.click('#ft [data-t=go][data-p=ctl]');await pg.wait_for_timeout(800);await shot('graph')
      print(n,'graph',bool(await pg.query_selector('#ft .ft-graph polyline')))
      await pg.click('#ft [data-t=go][data-p=more]');await pg.wait_for_timeout(400);await pg.click('#ft [data-t=wzopen]');await pg.wait_for_timeout(500);await shot('wz0')
      for k in range(1,6):
        await pg.click('#ft [data-t=wz][data-d="1"]');await pg.wait_for_timeout(900);await shot(f'wz{k}')
      await pg.click('#ft [data-t=wz][data-d="1"]');await pg.wait_for_timeout(500)
      ok=[await pg.evaluate(F+".S.status.mmu.gate_color[2]")=='e53935',await pg.evaluate(F+".S.status.mmu.gate_material[2]")=='PETG',not errs]
      if not all(ok):FAIL.append((n,ok,errs))
      print(n,'wizard closed',await pg.evaluate("!document.querySelector('#ft .ft-steps')"),'ERR',errs[:3])
    await b.close()
asyncio.run(main())
print('touch filament:',len(FAIL),'failed',FAIL);sys.exit(1 if FAIL else 0)
