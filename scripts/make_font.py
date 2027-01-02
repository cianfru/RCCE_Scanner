"""Schibsted Grotesk with its aligned digits as the default ones, and its tabular feature removed (it also widens dots and colons)."""
import sys
from fontTools.ttLib import TTFont
f=TTFont(sys.argv[1]); g=f["GSUB"].table; m={}
for fr in g.FeatureList.FeatureRecord:
    if fr.FeatureTag=="tnum":
        for i in fr.Feature.LookupListIndex:
            for st in g.LookupList.Lookup[i].SubTable:
                st=getattr(st,"ExtSubTable",st); m.update(st.mapping)
        fr.Feature.LookupListIndex=[]; fr.Feature.LookupCount=0
for t in f["cmap"].tables:
    for c in range(0x30,0x3a):
        if c in t.cmap: t.cmap[c]=m.get(t.cmap[c],t.cmap[c])
for n in f["name"].names:
    if n.nameID in (1,3,4,6,16): n.string=str(n).replace("Schibsted Grotesk","Reflex Grotesk").replace("SchibstedGrotesk","ReflexGrotesk")
f.flavor="woff2"; f.save(sys.argv[2])
print({k:v for k,v in m.items()}, "fvar",[(a.axisTag,a.minValue,a.maxValue) for a in f["fvar"].axes])
