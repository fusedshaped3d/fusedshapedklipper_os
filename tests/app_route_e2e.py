"""The app keeps working when the phone leaves the printer's Wi-Fi: it switches to the relay by itself, keeps live
status and camera, and goes back to the direct Wi-Fi link when that is reachable again."""
import asyncio, configparser, os, sys, subprocess, tempfile, time, urllib.parse
R = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
sys.path.insert(0, R + '/guard')
import fused_link
from fused_guard import Moonraker
from playwright.async_api import async_playwright
fails = 0
def ok(c, m):
    global fails
    print(("PASS " if c else "FAIL ") + m); fails += 0 if c else 1
async def main():
    mock = subprocess.Popen([sys.executable, R + '/tests/mock_moonraker.py'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    relay = subprocess.Popen([sys.executable, R + '/relay/fused_relay.py'], env=dict(os.environ, FUSED_RELAY_DB=tempfile.mkdtemp() + '/r.db'), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    await asyncio.sleep(2.5)
    try:
        d = tempfile.mkdtemp(); cp = configparser.ConfigParser(); cp.read_dict({"guard": {"link_relay": "ws://127.0.0.1:8765", "link_lan": "true"}})
        mr = Moonraker("http://127.0.0.1:7125"); L = fused_link.Link(cp["guard"], mr, d); L.lan_address = lambda: "127.0.0.1"
        FC = {"n": 0, "err": ""}; of = L.frame
        def fr(*a):
            FC["n"] += 1
            try: return of(*a)
            except Exception as e: FC["err"] = repr(e); raise
        L.frame = fr; L.start()
        for _ in range(60):
            if L.state == 'online': break
            await asyncio.sleep(.25)
        ok(L.state == 'online', "printer connected to the relay")
        mr.gcode("FUSED_LINK REQ=pair")
        for _ in range(40):
            if os.path.exists(d + '/link_pair.txt'): break
            await asyncio.sleep(.25)
        uri = open(d + "/link_pair.txt").read()
        async with async_playwright() as p:
            b = await p.chromium.launch(executable_path='/usr/bin/google-chrome', args=['--no-sandbox'])
            ctx = await b.new_context(viewport={'width': 390, 'height': 844})
            await ctx.add_init_script("localStorage.setItem('fused.acct', JSON.stringify({name:'Tester',user:'t',email:'t@example.com',photo:''}))")
            pg = await ctx.new_page(); errs = []; pg.on('pageerror', lambda e: errs.append(str(e)))
            await pg.goto('http://127.0.0.1:8765/'); await pg.wait_for_timeout(1200)
            await pg.goto('http://127.0.0.1:8765/#pair=' + urllib.parse.quote(uri)); await pg.wait_for_timeout(6000)
            info = await pg.evaluate("(()=>{const p=cur()||printers[0];return {l:p.l,r:p.r,mode:conn(p).mode,live:!!(S.status[p.id]&&S.status[p.id].print_stats)}})()")
            ok(info['l'] and info['mode'] == 'lan' and info['live'], "on Wi-Fi: direct link, live status (%s)" % info)
            # leave home: the printer's local address stops answering
            await pg.evaluate("(()=>{const p=printers[0];p._l=p.l;p.l='127.0.0.1:1';const c=conns['ws://'+p._l];if(c&&c.ws)c.ws.close()})()")
            await pg.wait_for_timeout(4000)
            await pg.evaluate("routeCheck()"); await pg.wait_for_timeout(5000)
            t0 = await pg.evaluate("(S.status[printers[0].id]||{})._t||0")
            r2 = await pg.evaluate("(()=>{const p=printers[0];return {mode:conn(p).mode,route:ROUTE[p.id],ready:conn(p).ready,online:S.online[p.id]}})()")
            ok(r2['mode'] == 'relay' and r2['ready'], "away from Wi-Fi: switched to the relay by itself (%s)" % r2)
            mr.gcode("M104 S199"); await pg.wait_for_timeout(3500)
            tgt = await pg.evaluate("(((S.status[printers[0].id]||{}).extruder)||{}).target")
            ok(tgt == 199, "live status keeps arriving through the relay (nozzle target %s)" % tgt)
            await pg.evaluate("window.__fr=0;window.__fe=[];const of=onFrame;onFrame=function(p,m){window.__fr++;if(m.err)window.__fe.push(m.err);return of.apply(this,arguments)};S.tab='live';go('printer',printers[0].id);camReset(printers[0],'retry')")
            trace = []
            for _ in range(9):
                await pg.wait_for_timeout(1000); trace.append(await pg.evaluate("[(S.cam[printers[0].id]||{}).mode, window.__fr, window.__fe.slice(-1)[0]||'']"))

            cam = await pg.evaluate("(()=>{const c=S.cam[printers[0].id]||{};return {mode:c.mode,got:c.got||0,info:c.info,last:c.lastFrame?Date.now()-c.lastFrame:null}})()")
            ok(cam['got'] > 3, "camera frames arrive through the relay (%s)" % cam)
            bin_frames = any(st.get("bin") for st in L.cams.values())
            ok(bin_frames, "frames sent as encrypted bytes (smaller)")
            # home again
            await pg.evaluate("(()=>{const p=printers[0];p.l=p._l})()"); await pg.evaluate("routeCheck()"); await pg.wait_for_timeout(3000); await pg.evaluate("routeCheck()"); await pg.wait_for_timeout(5000)
            r3 = await pg.evaluate("(()=>{const p=printers[0];return {mode:conn(p).mode,ready:conn(p).ready}})()")
            ok(r3['mode'] == 'lan' and r3['ready'], "back on Wi-Fi: direct link again (%s)" % r3)
            mr.gcode("M104 S201"); await pg.wait_for_timeout(3000)
            ok(await pg.evaluate("(((S.status[printers[0].id]||{}).extruder)||{}).target") == 201, "live status on the direct link again")
            # a healthy Wi-Fi link is kept even if one check fails (no flapping)
            await pg.evaluate("window._lp=lanProbe;lanProbe=async()=>false;0"); await pg.evaluate("routeCheck()"); await pg.wait_for_timeout(1500)
            ok(await pg.evaluate("conn(printers[0]).mode") == 'lan', "one failed check does not drop a working Wi-Fi link (no flap)")
            await pg.evaluate("lanProbe=window._lp;0")
            ok(not errs, "no page errors %s" % errs[:2])
            await b.close()
    finally:
        mock.terminate(); relay.terminate()
    print("route e2e: %d failed" % fails)
asyncio.run(main()); os._exit(1 if fails else 0)
