"""First-time setup, hardware step: guesses, the editor (tabs, role picker, rename, save), Start gating,
the Z motor / leveling summary, and no text overflowing or overlapping at phone, printer-screen and desktop sizes.
Runs on the demo dashboard (file://). Needs playwright + Chromium."""
import asyncio, os, sys
from playwright.async_api import async_playwright

URL = "file://" + os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "dashboard", "index.html") + "?test"
fails = 0


def check(name, cond, info=""):
    global fails
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "  -> %s" % (info,)))
    fails += 0 if cond else 1


# text that leaves its box, or two pieces of text on top of each other (ignores what is scrolled out of view)
AUDIT = r"""(sel)=>{const R=document.querySelector(sel);if(!R)return ['missing '+sel];const out=[];
const BD=R.querySelector('.stw-body,.hw-body'),BB=BD&&BD.getBoundingClientRect(),F=R.querySelector('.su-foot,.stw-foot,.hw-ft'),FB=F&&F.getBoundingClientRect();
const seen=e=>{const r=e.getBoundingClientRect();if(!r.width||!r.height)return false;if(BD&&BD.contains(e)&&!(F&&F.contains(e))&&(r.top<BB.top-1||r.bottom>BB.bottom+1||(FB&&r.bottom>FB.top+1)))return false;return true};
const T=[...R.querySelectorAll('*')].filter(e=>[...e.childNodes].some(n=>n.nodeType===3&&n.textContent.trim())&&seen(e));
for(const e of T){if(e.scrollWidth>e.clientWidth+2&&getComputedStyle(e).overflowX==='visible'&&e.clientWidth)out.push('overflow "'+e.textContent.trim().slice(0,30)+'"')}
for(let i=0;i<T.length;i++)for(let j=i+1;j<T.length;j++){const a=T[i],b=T[j];if(a.contains(b)||b.contains(a))continue;const A=a.getBoundingClientRect(),B=b.getBoundingClientRect();
 if(Math.min(A.right,B.right)-Math.max(A.left,B.left)>3&&Math.min(A.bottom,B.bottom)-Math.max(A.top,B.top)>3&&!a.closest('.stw-ring'))out.push('overlap "'+a.textContent.trim().slice(0,20)+'" / "'+b.textContent.trim().slice(0,20)+'"')}
return [...new Set(out)].slice(0,6)}"""


async def open_setup(b, w, h):
    pg = await b.new_page(viewport={"width": w, "height": h})
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    await pg.add_init_script("for(const [k,v] of [['hSeen','1e12'],['popDue','false'],['mtNotice','false']])localStorage.setItem('fused.'+k,v)")
    await pg.goto(URL)
    await pg.wait_for_timeout(3500)
    await pg.evaluate("__fused.G('CANCEL_PRINT\\nSDCARD_RESET_FILE')")
    await pg.wait_for_timeout(1200)
    await pg.evaluate("__fused.G('FUSED_FACTORY_RESET CONFIRM=1')")
    await pg.wait_for_timeout(3500)
    return pg, errs


async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(args=["--no-sandbox"])
        pg, errs = await open_setup(b, 390, 844)
        g = await pg.evaluate("Object.fromEntries(__fused.hwList().map(o=>[o,__fused.hwEntry(o).role]))")
        for o, r in {"fan": "part", "heater_fan hotend_fan": "hotend", "controller_fan electronics": "electronics",
                     "fan_generic exhaust": "exhaust", "fan_generic carbon_filter": "chamber", "led case_light": "light",
                     "neopixel status_bar": "status", "heater_bed": "bed", "temperature_sensor chamber": "chamber"}.items():
            check("guess %s = %s" % (o, r), g.get(o) == r, g.get(o))
        check("setup opens on its own", await pg.locator("#stw .su").count() == 1)
        check("Z motors shown with the leveling it gets", "Quad gantry level" in await pg.locator("#stw .su-zl").inner_text())
        check("Start waits for the hardware", await pg.evaluate("document.querySelector('[data-act=sugo]').disabled"))
        await pg.click("[data-act=hwsetup]")
        await pg.wait_for_timeout(500)
        check("editor opens with tabs", await pg.locator(".hw-tab").count() == 4)
        check("only the Fans tab is shown", await pg.locator(".hw-pane.on").count() == 1 and
              await pg.locator(".hw-pane.on").get_attribute("data-pane") == "fan")
        check("editor fits a phone", await pg.evaluate(AUDIT, "#modal") == [], await pg.evaluate(AUDIT, "#modal"))
        await pg.select_option('select[data-o="fan_generic aux_cooling"]', "extra")
        await pg.click('[data-act=hwren][data-o="fan_generic aux_cooling"]')
        await pg.fill('input.hw-name[data-o="fan_generic aux_cooling"]', "Side blower")
        await pg.dispatch_event('input.hw-name[data-o="fan_generic aux_cooling"]', "change")
        check("rename shows at once", await pg.locator('[data-hwnm="fan_generic aux_cooling"]').inner_text() == "Side blower")
        await pg.click('.hw-tab[data-k=light]')
        check("tabs switch", await pg.locator(".hw-pane.on").get_attribute("data-pane") == "light")
        await pg.click("[data-act=hwok]")
        await pg.wait_for_timeout(800)
        e = await pg.evaluate("__fused.hwEntry('fan_generic aux_cooling')")
        check("saved role and name", e.get("role") == "extra" and e.get("name") == "Side blower", e)
        check("hardware step done", await pg.locator("#stw .su-sec.done").count() >= 1)
        check("Start still waits for the three checks", await pg.evaluate("document.querySelector('[data-act=sugo]').disabled"))
        for k in ("clear", "nozzle", "path"):
            await pg.click("#stw label:has(input[data-k=%s])" % k)
            await pg.wait_for_timeout(200)
        check("Start ready", not await pg.evaluate("document.querySelector('[data-act=sugo]').disabled"))
        check("no page errors", not errs, errs[:2])
        await pg.close()
        for w, h in ((320, 568), (800, 480), (1280, 860)):
            pg, errs = await open_setup(b, w, h)
            bad = []
            for frac in (0, .5, 1):
                await pg.evaluate("f=>{const b=document.querySelector('#stw .stw-body');b.scrollTop=(b.scrollHeight-b.clientHeight)*f}", frac)
                await pg.wait_for_timeout(300)
                bad += await pg.evaluate(AUDIT, "#stw")
            check("setup page clean at %dx%d" % (w, h), not bad, bad[:4])
            await pg.click("[data-act=hwsetup]")
            await pg.wait_for_timeout(400)
            check("hardware editor clean at %dx%d" % (w, h), await pg.evaluate(AUDIT, "#modal") == [], await pg.evaluate(AUDIT, "#modal"))
            await pg.close()
        await b.close()
    print("hw setup: %d failed" % fails)
    sys.exit(1 if fails else 0)

asyncio.run(main())
