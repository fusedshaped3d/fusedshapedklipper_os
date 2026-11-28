import sys,time,tempfile,threading,logging;import os;sys.path.insert(0,os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),'guard'))
logging.basicConfig(level=logging.INFO,format='%(name)s %(levelname)s %(message)s')
from fused_guard import Moonraker
from fused_health import Health
from fused_watch import Watch
mr=Moonraker('http://127.0.0.1:7125')
h=Health({'snapshot_url':''},mr,tempfile.mkdtemp());h.start()
Watch({},mr,tempfile.mkdtemp(),h).start()
while True:time.sleep(5)
