"""Build a switchable native willow study beside the original polder layer."""

import os

from houdini_mcp.connection import ensure_connected

TRUNKS = """
vector sites[]=array({7,0,11},{7,0,17},{7,0,24},{7,0,-16},{7,0,-23},{-7,0,-13},{-12,0,-10},{-9,0,8},{-14,0,5},{-19,0,8},{-19,0,22},{-12,0,29});
foreach(int i; vector base; sites){
 float h=fit01(rand(i+31),1.8,3.15);
 vector lean=(rand(i+13.7)-0.5)*set(1,0,1);
 int line=addprim(0,"polyline");
 for(int k=0;k<9;k++){
  float t=k/8.; vector p=base+lean*t+set(.09*sin(t*5+i),t*h,.07*cos(t*7+i));
  int pt=addpoint(0,p);addvertex(0,line,pt);
  setpointattrib(0,"pscale",pt,(.21+.23*pow(1-t,6)+.16*pow(t,7))*(.85+.35*rand(i+3)));
  if(k==8)setpointgroup(0,"heads",pt,1);
 }
}
"""

SHOOTS = """
foreach(int head; expandpointgroup(0,"heads")){
 vector root=point(0,"P",head);
 for(int j=0;j<21;j++){
  float seed=head*37+j*7.9;
  float a=j*2.4+rand(seed);vector radial=set(sin(a),0,cos(a));
  float spread=fit01(rand(seed+1),.32,2.2);
  float height=fit01(rand(seed+2),3.4,5.3)-spread*.84;
  int line=addprim(0,"polyline");
  for(int k=0;k<=12;k++){
   float t=k/12.;vector p=root+radial*(.09+spread*pow(t,1.32))+set(.075*sin(t*7+a),height*t-.55*spread*pow(t,6),.08*cos(t*8+a));
   int pt=addpoint(0,p);addvertex(0,line,pt);setpointattrib(0,"pscale",pt,.075*pow(1-t,1.7)+.009);
   if(k<4)continue;
   vector dir=normalize(set(sin(a+k*2.4),.55+rand(seed+k),cos(a+k*2.4)));
   int twig=addprim(0,"polyline");int start=addpoint(0,p);addvertex(0,twig,start);setpointattrib(0,"pscale",start,.018);
   for(int l=1;l<=6;l++){
    float f=l/6.;vector q=p+dir*f*fit01(rand(k+seed),.45,1.15)-set(0,.44*f*f,0);
    int tip=addpoint(0,q);addvertex(0,twig,tip);setpointattrib(0,"pscale",tip,.016-.014*f);
    setpointgroup(0,"buds",tip,1);
   }
  }
 }
}
"""

LEAVES = """
foreach(int id; expandpointgroup(0,"buds")){
 vector p=point(0,"P",id);
 for(int k=0;k<6;k++){
  float a=k*2.4+id;vector dir=set(sin(a),-rand(id+k)*1.4,cos(a));
  vector side=set(cos(a),0,-sin(a))*.045;
  vector end=p+dir*fit01(rand(id*73+k),.14,.34);
  vector mid=lerp(p,end,.48)+set(0,.07,0);
  int pts[]=array(addpoint(0,p),addpoint(0,mid+side),addpoint(0,end),addpoint(0,mid-side));
  vector col=lerp(set(.075,.21,.035),set(.45,.62,.16),float(rand(k+id*11)));
  foreach(int pt;pts)setpointattrib(0,"Cd",pt,col);
  addprim(0,"poly",pts);addprim(0,"poly",reverse(pts));
 }
}
"""


def build():
    h = ensure_connected(os.environ["HOUDINI_HOST"], 18811)
    p = h.node("/obj/POLDER_LANDSCAPE")
    merge = p.node("LANDSCAPE")
    original = p.node("WILLOWS")
    if not original or not merge or len(merge.inputs()) < 5 or merge.inputs()[4] != original:
        raise ValueError("Unexpected willow wiring")
    if p.node("WILLOW_COMPARE") or p.node("POLLARDED_WILLOWS"):
        raise ValueError("An existing willow study was found")

    def wrangle(name, src, code):
        n = p.createNode("attribwrangle", name)
        if src:
            n.setInput(0, src)
        n.parm("class").set(0)
        n.parm("snippet").set(code)
        return n

    trunk = wrangle("Pollard_Sites", None, TRUNKS)
    shoots = wrangle("Grow_Shoots", trunk, SHOOTS)
    leaf = wrangle("Lanceolate_Leaves", shoots, LEAVES)
    foliage = p.createNode("blast", "Foliage_Only")
    foliage.setInput(0, leaf)
    foliage.parm("group").set("@intrinsic:closed=0")
    bark = p.createNode("polywire", "Tapered_Bark")
    bark.setInput(0, shoots)
    for key, v in {"radius": 1.0, "usescaleattrib": 1, "div": 6}.items():
        bark.parm(key).set(v)
    color = p.createNode("attribwrangle", "Bark_Tones")
    color.setInput(0, bark)
    color.parm("snippet").set("v@Cd=set(.14,.081,.043)*(.5+noise(@P*5));")
    trees = p.createNode("merge", "POLLARDED_WILLOWS")
    trees.setInput(0, color)
    trees.setInput(1, foliage)
    switch = p.createNode("switch", "WILLOW_COMPARE")
    switch.setInput(0, original)
    switch.setInput(1, trees)
    for n in (trunk, shoots, leaf, foliage, bark, trees):
        geo = n.geometry()
        print(n.name(), n.errors(), geo and geo.intrinsicValue("primitivecount"))
    if not trees.errors() and trees.geometry().intrinsicValue("primitivecount") > 50000:
        merge.setInput(4, switch)
        switch.parm("input").set(1)
    p.layoutChildren()


if __name__ == "__main__":
    build()
