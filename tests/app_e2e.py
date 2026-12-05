"""Browser test of the Fused phone app (app/) against the relay, Fused Link and tests/mock_moonraker.py."""
import asyncio, configparser, os, sys, subprocess, tempfile, time
R=os.path.join(os.path.dirname(os.path.abspath(__file__)),'..')
sys.path.insert(0,R+'/guard')
import fused_link
from fused_guard import Moonraker
from playwright.async_api import async_playwright
async def main():
    RELAY=os.environ.get('FUSED_RELAY_URL','ws://127.0.0.1:8765'); WEB=RELAY.replace('ws://','http://').replace('wss://','https://')
    relay=None if 'FUSED_RELAY_URL' in os.environ else subprocess.Popen([sys.executable,R+'/relay/fused_relay.py'],env=dict(os.environ,FUSED_RELAY_DB=tempfile.mkdtemp()+'/r.db'))
    await asyncio.sleep(1.5)
    d=tempfile.mkdtemp(); cp=configparser.ConfigParser(); cp.read_dict({"guard":{"link_relay":RELAY,"link_lan":"false"}})
    mr=Moonraker("http://127.0.0.1:7125"); L=fused_link.Link(cp["guard"],mr,d); L.start()
    for _ in range(40):
        if L.state=='online': break
        await asyncio.sleep(.25)
    mr.gcode("FUSED_LINK REQ=rename:Trident-430"); await asyncio.sleep(2.5)
    mr.gcode("FUSED_LINK REQ=pair")
    for _ in range(40):
        if os.path.exists(d+'/link_pair.txt'): break
        await asyncio.sleep(.25)
    uri=open(d+"/link_pair.txt").read()
    os.makedirs(R+'/tests/gcodes',exist_ok=True); open(R+'/tests/gcodes/benchy_PLA_1h30m.gcode','w').write(';TYPE:Outer wall\nG1 X10 Y10 E1\n')
    res={}  # pairs from a link, live status, set nozzle temp, survives reload, removed on printer -> gone in app
    async with async_playwright() as p:
        b=await p.chromium.launch(executable_path='/usr/bin/google-chrome',args=['--no-sandbox'])
        ctx=await b.new_context(viewport={'width':390,'height':844},device_scale_factor=2,is_mobile=True,has_touch=True)
        # sign-in is mandatory in the app: start as an already signed-in user
        await ctx.add_init_script("localStorage.setItem('fused.acct', JSON.stringify({name:\"Vignesh's Pixel\",user:'tester',email:'t@example.com',photo:''}))")
        pg=await ctx.new_page(); errs=[]; pg.on('pageerror',lambda e: errs.append(str(e)))
        await pg.goto(WEB+'/'); await pg.wait_for_timeout(1500)
        # the account name is used as this phone's name on the printer (no separate field when signed in)
        import urllib.parse
        await pg.goto(WEB+'/#pair='+urllib.parse.quote(uri)); await pg.wait_for_timeout(5000)
        res['view']=await pg.evaluate("S.view"); res['printers']=await pg.evaluate("printers.length")
        res['dev_on_printer']=[x['name'] for x in L.store.d['devices']]
        await pg.wait_for_timeout(3000)
        res['status_live']=await pg.evaluate("!!(S.status[S.cur]&&S.status[S.cur].print_stats)")
        await pg.click('[data-tab=files]'); await pg.wait_for_timeout(4000)
        res['files']=await pg.locator('.fl').count()>0
        if res['files']:
            await pg.locator('.fl').first.click(); await pg.wait_for_timeout(2500)
            res['file_sheet']=await pg.locator('#dprint').count()==1; await pg.click('#dno')
        await pg.click('[data-tab=history]'); await pg.wait_for_timeout(3000)
        res['history']=await pg.evaluate("!!(S.hist[S.cur]&&S.hist[S.cur].jobs)")
        await pg.click('[data-tab=ctrl]'); await pg.wait_for_timeout(500)
        await pg.screenshot(path=os.path.join(R,'tests','_shots','app_ctrl.png'))
        await pg.add_style_tag(content="#epops{display:none!important}"); await pg.fill('#tn','215'); await pg.click('[data-heat=extruder]'); await pg.wait_for_timeout(2500)
        res['nozzle_target']=mr.query('extruder')['extruder'].get('target')
        await pg.evaluate("(()=>{const r=document.querySelector('[data-sl^=M220]');r.value=150;r.dispatchEvent(new Event('change',{bubbles:true}))})()"); await pg.wait_for_timeout(2500)
        res['speed']=round(mr.query('gcode_move')['gcode_move'].get('speed_factor',0),2)
        await pg.click('[data-tab=live]'); await pg.wait_for_timeout(6000)
        cam=await pg.evaluate("(()=>{const c=S.cam[S.cur]||{};return {mode:c.mode,got:c.got||0,fps:Math.round(c.fps||0),src:(S.snap[S.cur]||'').slice(0,5)}})()")
        await pg.click('[data-tab=files]'); await pg.wait_for_timeout(1500); g1=await pg.evaluate("(S.cam[S.cur]||{}).got||0"); await pg.wait_for_timeout(2500)
        await pg.click('[data-tab=live]'); await pg.wait_for_timeout(1500); cam['cams']=await pg.evaluate("camList(S.cur).length")
        await pg.wait_for_timeout(4500); cam['thumbs']=await pg.evaluate("Object.keys((S.cam[S.cur]||{}).th||{}).length")
        await pg.screenshot(path=os.path.join(R,'tests','_shots','app_cams.png'))
        await pg.click('[data-camsel="1"]'); await pg.wait_for_timeout(3000); cam['switched']=await pg.evaluate("(S.cam[S.cur]||{}).ci")
        await pg.click('[data-camgrid]'); await pg.wait_for_timeout(2500); cam['grid']=await pg.locator('.camgrid .cg img').count()
        await pg.screenshot(path=os.path.join(R,'tests','_shots','app_camgrid.png')); await pg.click('[data-camsel="0"]'); await pg.wait_for_timeout(1500); await pg.click('[data-tab=files]'); await pg.wait_for_timeout(1500); g1=await pg.evaluate("(S.cam[S.cur]||{}).got||0"); await pg.wait_for_timeout(2500)
        cam['img_w']=await pg.evaluate("new Promise(r=>{const i=new Image();i.onload=()=>r(i.naturalWidth);i.onerror=()=>r(-1);i.src=S.snap[S.cur]})")
        cam['dbg']=await pg.evaluate("(S.snap[S.cur]||'').slice(0,60)+' len '+(S.snap[S.cur]||'').length")
        cam['stops_off_tab']=(await pg.evaluate("(S.cam[S.cur]||{}).got||0"))-g1<=2; await pg.click('[data-tab=live]'); await pg.wait_for_timeout(800)
        res['camera']=cam
        await pg.screenshot(path=os.path.join(R,'tests','_shots','app_live.png'))
        await pg.click('#back'); await pg.wait_for_timeout(2500)
        # reload: pairing persists (keys in storage)
        await pg.reload(); await pg.wait_for_timeout(4000)
        res['after_reload_online']=await pg.evaluate("Object.values(S.online).some(Boolean)")
        # remove on the printer -> app drops it
        key=L.store.d['devices'][0]['key']; mr.gcode('FUSED_LINK REQ="remove:%s"'%key); await pg.wait_for_timeout(5000)
        res['after_remove_printers']=await pg.evaluate("printers.length")
        res['errors']=errs[:3]
        await b.close()
    relay and relay.terminate()
    want = {'view': 'printer', 'printers': 1, 'status_live': True, 'files': True, 'file_sheet': True, 'history': True, 'speed': 1.5, 'nozzle_target': 215.0, 'after_reload_online': True, 'after_remove_printers': 0, 'errors': []}
    bad = {k: (res.get(k), v) for k, v in want.items() if res.get(k) != v}
    if res.get('dev_on_printer') != ["Vignesh's Pixel"]:
        bad['dev_on_printer'] = res.get('dev_on_printer')
    c=res.get('camera') or {}
    print('camera:', c)
    if c.get('mode')!='push' or c.get('got',0)<20 or c.get('src') not in ('data:','blob:') or c.get('img_w',0)<600 or c.get('cams')!=2 or c.get('switched')!=1 or c.get('grid',0)<2 or not c.get('stops_off_tab'):
        bad['camera']=c
    print('app e2e:', 'PASS' if not bad else 'FAIL %s' % bad)
    return not bad
sys.exit(0 if asyncio.run(main()) else 1)
