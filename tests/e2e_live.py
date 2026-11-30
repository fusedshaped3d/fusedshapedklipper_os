import asyncio,os,time,sys
HERE=os.path.dirname(os.path.abspath(__file__));REPO=os.path.dirname(HERE);SHOT=os.path.join(HERE,'_shots');os.makedirs(SHOT,exist_ok=True)
from playwright.async_api import async_playwright
async def main():
  # this suite tests the normal dashboard: the first-time setup has its own test (tests/setup_e2e.py)
  import urllib.request; urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:7125/printer/gcode/script?script=FUSED_SETUP_SKIP',data=b'')).read(); time.sleep(4)
  async with async_playwright() as p:
    b=await p.chromium.launch(args=['--no-sandbox'])
    pg=await b.new_page(viewport={'width':1440,'height':950});errs=[];pops=[]
    pg.on('pageerror',lambda e:errs.append('page: '+str(e)));pg.on('console',lambda m:errs.append('c:'+m.text) if m.type=='error' else None)
    await pg.goto('http://127.0.0.1:7125/'); await pg.wait_for_timeout(4000)
    print('mode', await pg.evaluate("document.querySelector('.topbar, header')?.innerText.slice(0,120)"))
    for i in range(10):
      await pg.wait_for_timeout(2000)
      t=await pg.evaluate("document.querySelector('#modal').hidden?'':document.querySelector('#modal').innerText.slice(0,60)")
      if t and (not pops or pops[-1]!=t): pops.append(t)
    print('POPUPS in 24 s:',pops)
    await pg.screenshot(path=SHOT+'/e2e_pop.png')
    if pops: await pg.click('#modal [data-act=hrun]')
    else:
      await pg.evaluate("location.hash='#health'"); await pg.wait_for_timeout(1500); await pg.click('button[data-act=hrun][data-q="1"]')
    await pg.wait_for_timeout(800)
    for k in ['clear','nozzle','path']: await pg.click(f'#stw input[data-k={k}]')
    await pg.click('#stw button[data-act=stmode][data-m=quick]'); await pg.click('#stw button[data-act=stgo]'); await pg.wait_for_timeout(6000)
    await pg.screenshot(path=SHOT+'/e2e_run.png')
    for i in range(60):
      await pg.wait_for_timeout(2000)
      ph=await pg.evaluate("document.querySelector('#stw .stw-res')?'done':document.querySelector('#stw .stw-run')?'run':'?'")
      if ph=='done': break
    print('wizard phase',ph,'after',i*2,'s')
    await pg.screenshot(path=SHOT+'/e2e_done.png')
    await pg.click('#stw button[data-act=stfinish]'); await pg.wait_for_timeout(500)
    # config editing
    await pg.evaluate("location.hash='#machine'"); await pg.wait_for_timeout(3000)
    await pg.click('.cf-r:has-text("printer.cfg") .stw-tx'); await pg.wait_for_timeout(1500)
    await pg.click('#ed'); await pg.keyboard.press('Control+End'); await pg.keyboard.type("\n# edited by e2e: it's #1; ok\n[gcode_macro E2E]\ngcode:\n  RESPOND MSG=hi")
    dirty=await pg.evaluate("!document.querySelector('#eddirty').hidden")
    await pg.keyboard.press('Control+s'); await pg.wait_for_timeout(1500)
    print('dirty before save',dirty,'| on disk:', 'edited by e2e' in open(os.path.join(HERE,'_mock_config','printer.cfg')).read())
    await pg.screenshot(path=SHOT+'/e2e_edit.png')
    await pg.click('button[data-act=cfgclose]'); await pg.wait_for_timeout(1500)
    await pg.click('.cf-r:has-text("fused_led.cfg") .stw-tx'); await pg.wait_for_timeout(1500)
    print('pack file readonly:', await pg.evaluate("document.querySelector('#ed').readOnly"), 'save button:', await pg.evaluate("!!document.querySelector('button[data-act=cfgsave]')"))
    await pg.screenshot(path=SHOT+'/e2e_ro.png')
    await pg.click('button[data-act=cfgclose]'); await pg.wait_for_timeout(800)
    # settings with risky characters through Klipper parsing
    await pg.evaluate("location.hash='#tools'"); await pg.wait_for_timeout(2500)
    has=await pg.evaluate("!!document.querySelector('button[data-act=spedit]')")
    if has:
      await pg.click('button[data-act=spedit] >> nth=0'); await pg.wait_for_timeout(500); await pg.fill('#spb',"Mom's #1; best"); await pg.click('button[data-act=spsave]'); await pg.wait_for_timeout(2500)
      print('spool brand now:', await pg.evaluate("document.querySelector('[data-res=spools]')?.innerText.slice(0,80)"))
    # auto reload after an update
    marker=await pg.evaluate("window.__mk=Math.random()")
    os.utime(os.path.join(REPO,'dashboard','index.html'),None)
    await pg.wait_for_timeout(40000)
    print('page reloaded by itself:', await pg.evaluate("window.__mk===undefined"))
    print('ERRORS',[e for e in errs if 'Method not found' not in e][:8])
    await b.close()
asyncio.run(main())
