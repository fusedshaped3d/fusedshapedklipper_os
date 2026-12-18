"""First-time setup: opens by itself, blocks printing, runs every step, saves once (needs mock_moonraker.py + a fresh run_health.py)."""
import asyncio,time,os
from playwright.async_api import async_playwright
async def main():
  async with async_playwright() as p:
    b=await p.chromium.launch();pg=await b.new_page(viewport={'width':390,'height':844});errs=[];pg.on('pageerror',lambda e:errs.append(str(e)))
    await pg.goto('http://127.0.0.1:7125/?test=1');await pg.wait_for_timeout(8000)
    print('setup open:',await pg.locator('#stw').count(), (await pg.locator('#stw .stw-body h2').first.inner_text()) if await pg.locator('#stw .stw-body h2').count() else '')
    print('close hidden:',await pg.evaluate("[...document.querySelectorAll('#stw [data-act=stclose]')].every(b=>b.hidden)"))
    print('print blocked:',await pg.evaluate("__fused.R('printer.print.start',{filename:'x.gcode'}).then(()=>'NOT blocked',e=>e.message)"))
    await pg.screenshot(path=os.path.join(os.path.dirname(os.path.abspath(__file__)),'_shots','setup_prep.png'))
    print('start waits for hardware:',await pg.evaluate("document.querySelector('#stw [data-act=sugo]').disabled"))
    await pg.click('#stw [data-act=hwsetup]'); await pg.wait_for_timeout(500)
    await pg.screenshot(path=os.path.join(os.path.dirname(os.path.abspath(__file__)),'_shots','setup_hw.png'))
    await pg.click('[data-act=hwok]'); await pg.wait_for_timeout(800)
    for k in ('clear','nozzle','path'): await pg.check(f'#stw input[data-k={k}]')
    print('start ready:',not await pg.evaluate("document.querySelector('#stw [data-act=sugo]').disabled"))
    await pg.click('#stw [data-act=sugo]'); t0=time.time()
    while time.time()-t0<600:
      await pg.wait_for_timeout(5000)
      if await pg.locator('#stw .stw-res').count(): break
    await pg.wait_for_timeout(1500)
    print('done after %ds'%(time.time()-t0))
    await pg.screenshot(path=os.path.join(os.path.dirname(os.path.abspath(__file__)),'_shots','setup_done.png'))
    print((await pg.locator('#stw .stw-body').inner_text())[:500].replace('\n',' | '))
    print('errs',errs[:3]);await b.close()
asyncio.run(main())
