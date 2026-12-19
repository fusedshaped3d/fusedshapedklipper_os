#!/usr/bin/env python3
"""Add a real photo of a printer to Fused OS (setup page, dashboard, Fused Touch, printer picker).

Removes the background (rembg), trims it, scales it to at most 640 px, saves dashboard/printers/<key>.webp and
registers it in dashboard/printers/index.json. Photos with a transparent background are used as they are.

  # one photo for a printer already in the list (ids: --list)
  python3 scripts/add_printer_photo.py photo.jpg --id voron_2_4 --source "Photo: me, own printer"

  # a printer that isn't listed yet
  python3 scripts/add_printer_photo.py k2.jpg --id creality_k2_plus --name "Creality K2 Plus" --maker Creality \
      --source "Creality press kit, used with permission"

  # a whole folder: files named after the printer id (voron_2_4.jpg, qidi_plus_4.png ...)
  python3 scripts/add_printer_photo.py --dir ~/printer-photos --source "Photos: PHEONIXLOGOS 3D"

  python3 scripts/add_printer_photo.py --list            # printer ids and which have a photo

Only add photos you are allowed to share (your own, or ones whose owner allows it): they are published with
Fused OS. --source is recorded in dashboard/printers/PHOTOS.md.
Needs: pip install pillow rembg onnxruntime  (rembg downloads its model from GitHub the first time).
"""
import argparse, datetime, io, json, os, re, sys

ROOT = os.environ.get("FUSED_PRINTERS_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "dashboard", "printers")
INDEX = os.path.join(ROOT, "index.json")
CREDITS = os.path.join(ROOT, "PHOTOS.md")
MAX = 640


def cut_out(path, keep_bg=False):
    from PIL import Image
    im = Image.open(path)
    im.load()
    has_alpha = im.mode in ("RGBA", "LA") and im.getextrema()[-1][0] < 250
    if not has_alpha and not keep_bg:
        try:
            from rembg import remove, new_session
        except ImportError:
            sys.exit("Background removal needs rembg: pip install rembg onnxruntime  (or give a transparent PNG)")
        buf = io.BytesIO()
        im.convert("RGB").save(buf, "PNG")
        # isnet-general-use: ~170 MB, good on product photos (the rembg default model is 1 GB)
        sess = new_session(os.environ.get("FUSED_REMBG_MODEL", "isnet-general-use"))
        im = Image.open(io.BytesIO(remove(buf.getvalue(), session=sess, post_process_mask=True)))
    im = im.convert("RGBA")
    a = im.getchannel("A").point(lambda v: 255 if v > 12 else 0)       # trim faint halo when finding the edges
    box = a.getbbox() or (0, 0) + im.size
    im = im.crop(box)
    pad = max(4, int(max(im.size) * 0.02))                                # small margin so shadows aren't cut
    out = Image.new("RGBA", (im.width + 2 * pad, im.height + 2 * pad), (0, 0, 0, 0))
    out.paste(im, (pad, pad))
    s = MAX / max(out.size)
    if s < 1:
        out = out.resize((max(1, round(out.width * s)), max(1, round(out.height * s))), Image.LANCZOS)
    return out


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def add(db, photo, pid, name=None, maker=None, source="", keep_bg=False):
    printers = {p["id"]: p for p in db["printers"]}
    p = printers.get(pid)
    if not p and not name:
        sys.exit("%s is not in the printer list: give --name and --maker to add it (see --list)" % pid)
    key = "photo-" + slug(pid)
    im = cut_out(photo, keep_bg)
    im.save(os.path.join(ROOT, key + ".webp"), "WEBP", quality=88, method=6)
    db["images"][key] = {"size": list(im.size), "mk": {}, "photo": True}   # old markers belong to the old picture
    if p:
        p["image"] = key + ".png"
        p.pop("v", None)                                                    # variants pointed at old pictures
        if name:
            p["name"] = name
    else:
        p = {"id": pid, "name": name, "manufacturer": maker or "Other", "image": key + ".png", "h": []}
        db["printers"].append(p)
    with open(CREDITS, "a") as f:
        f.write("| %s | %s | `%s.webp` | %s | %s |\n" % (p["name"], p.get("manufacturer", ""), key,
                                                       source.replace("|", "/") or "not given",
                                                       datetime.date.today().isoformat()))
    print("added %-28s %s.webp %dx%d" % (p["name"], key, im.width, im.height))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("photo", nargs="?")
    ap.add_argument("--id")
    ap.add_argument("--name")
    ap.add_argument("--maker")
    ap.add_argument("--dir", help="folder of photos named <printer id>.<jpg|png|webp>")
    ap.add_argument("--source", default="", help="where the photo comes from / who allows it")
    ap.add_argument("--keep-bg", action="store_true", help="don't remove the background")
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args()
    db = json.load(open(INDEX))
    if not os.path.exists(CREDITS):
        with open(CREDITS, "w") as f:
            f.write("# Printer photos\n\nPhotos added with `scripts/add_printer_photo.py`. Each was added by someone "
                    "who said they may share it; the source they gave is below. Printer names and brands belong to "
                    "their owners.\n\n| Printer | Maker | File | Source | Added |\n|---|---|---|---|---|\n")
    if a.list:
        for p in sorted(db["printers"], key=lambda p: (p.get("manufacturer", ""), p["name"])):
            img = (p.get("image") or "").replace(".png", "")
            print("%-34s %-16s %-28s %s" % (p["id"], p.get("manufacturer", ""), p["name"],
                                           "photo" if db["images"].get(img, {}).get("photo") else "render"))
        return
    if a.dir:
        n = 0
        for f in sorted(os.listdir(a.dir)):
            base, ext = os.path.splitext(f)
            if ext.lower() in (".jpg", ".jpeg", ".png", ".webp"):
                add(db, os.path.join(a.dir, f), base, source=a.source, keep_bg=a.keep_bg)
                n += 1
        if not n:
            sys.exit("no photos in " + a.dir)
    elif a.photo and a.id:
        add(db, a.photo, a.id, a.name, a.maker, a.source, a.keep_bg)
    else:
        ap.error("give a photo and --id, or --dir, or --list")
    json.dump(db, open(INDEX, "w"), separators=(",", ":"))


if __name__ == "__main__":
    main()
