import sys
from collections import defaultdict
SKIP=("glib.py","GLib.py","Gio.py","launch.py","app.py","base.py","events.py","base_events.py","selector","uiperf.py","ui_diag_t3.py","_base.py","thread.py")
def main(path, depth=3, top=25):
    tot=0; agg=defaultdict(int)
    for line in open(path):
        st,_,n=line.rstrip().rpartition(" "); n=int(n); tot+=n
        fr=st.split(";")
        keep=[f.split(":")[0]+":"+f.split(":")[1] for f in fr if f.split(":")[0] not in SKIP]
        # drop the manager wrappers
        keep=[k for k in keep if not k.startswith("manager.py:_invoke") ]
        key=" > ".join(keep[:depth]) if keep else "NATIVE (main loop, no python frame)"
        agg[key]+=n
    print(path, round(tot*2/1000,2),"s busy")
    for k,v in sorted(agg.items(), key=lambda kv:-kv[1])[:top]:
        print("%6.2fs %5.1f%%  %s"%(v*2/1000,100*v/tot,k))
main(sys.argv[1], int(sys.argv[2]) if len(sys.argv)>2 else 3, int(sys.argv[3]) if len(sys.argv)>3 else 25)
