#!/usr/bin/env python3
"""OpenSpool NFC tags for Fused OS.

Hardware: a PN532 module (about Rs 300) on USB-serial, the Pi UART, or USB (nfc_device in
guard.conf, e.g. tty:AMA0:pn532, tty:USB0:pn532 or usb). Tags: NTAG215 / NTAG216 stickers.

Tag format (OpenSpool, https://openspool.io): one NDEF MIME record "application/json":
  {"protocol":"openspool","version":"1.0","type":"PLA","color_hex":"FF5500",
   "brand":"Generic","min_temp":"200","max_temp":"220"}
Fused adds optional "spool_id" (Spoolman) and "weight". Bambu and Creality spool tags are
encrypted and proprietary, so they are not read.
"""
import json, logging, threading, time

log = logging.getLogger("fused-nfc")


def parse(records):
    for r in records:
        if getattr(r, "type", "") in ("application/json", "urn:nfc:mime:application/json"):
            try:
                d = json.loads(bytes(r.data).decode())
            except Exception:
                continue
            if d.get("protocol") == "openspool" or "color_hex" in d:
                return {"type": d.get("type", "?"), "color": "#" + d.get("color_hex", "888888").lstrip("#")[:6],
                        "brand": d.get("brand", ""), "min_temp": d.get("min_temp"), "max_temp": d.get("max_temp"),
                        "spool_id": d.get("spool_id"), "weight": d.get("weight")}
    return None


def build(spool):
    return json.dumps({"protocol": "openspool", "version": "1.0", "type": spool.get("type", "PLA"),
                       "color_hex": spool.get("color", "#888888").lstrip("#").upper(), "brand": spool.get("brand", "Generic"),
                       "min_temp": str(spool.get("min_temp", "")), "max_temp": str(spool.get("max_temp", "")),
                       **({"spool_id": spool["spool_id"]} if spool.get("spool_id") else {})}, separators=(",", ":"))


class Reader(threading.Thread):
    def __init__(self, device, on_tag):
        super().__init__(daemon=True, name="fused-nfc")
        import nfc  # noqa: F401  (nfcpy; pip install nfcpy)
        self.device, self.on_tag, self.pending = device, on_tag, None

    def write_next(self, spool):
        self.pending = (spool, time.time())

    def connected(self, tag):
        import ndef
        try:
            if self.pending and time.time() - self.pending[1] < 60:
                tag.ndef.records = [ndef.Record("application/json", "", build(self.pending[0]).encode())]
                log.info("tag written"); self.pending = None
            if tag.ndef:
                s = parse(tag.ndef.records)
                if s:
                    s["uid"] = tag.identifier.hex()
                    self.on_tag(s)
        except Exception as e:
            log.warning("tag: %s", e)
        return True                      # wait until the tag is removed

    def run(self):
        import nfc
        while True:
            try:
                with nfc.ContactlessFrontend(self.device) as clf:
                    log.info("NFC reader ready on %s", self.device)
                    while True:
                        clf.connect(rdwr={"on-connect": self.connected})
                        time.sleep(.5)
            except Exception as e:
                log.warning("NFC: %s", e); time.sleep(10)
