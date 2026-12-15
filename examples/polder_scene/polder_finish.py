"""Add a second landscape treatment, preserving original switch inputs."""

import os

from houdini_mcp.connection import ensure_connected

MEADOW = """
// Riparian margin, in irregular stands with a clear landing at the bridge.
for(int i=0;i<24500;i++){
 float seed=i*1.031;
 float z=rand(seed)*55-25;
 float x=rand(seed+43)*24-3;
 if(abs(z+7)<1.05 || (x<1.4 && abs(z)<8) || (x<7 && z< -11))continue;
 float dist=min(abs(x-9),abs(x-17));
 int reed=dist<.52;
 if(!reed && x>9 && x<17)continue;
 vector pos=set(x,.035,z);
 float patch=noise(pos*.65);
 if(!reed && patch<.38)continue;
 for(int j=0;j<(reed?10:4);j++){
  float a=seed+j*2.4;
  vector base=pos+set(sin(a),0,cos(a))*.074;
  float height=(reed?.91:.32)*fit01(rand(a+81),.36,1.18)*patch*1.65;
  vector side=set(cos(a),0,-sin(a))*(reed?.024:.016);
  vector tip=base+set(.18+.22*sin(a),1,.19*cos(a))*height;
  int pts[]=array(addpoint(0,base-side),addpoint(0,base+side),addpoint(0,tip));
  vector color=lerp(set(.11,.23,.045),set(.6,.65,.18),float(rand(a+25)));
  foreach(int pt;pts)setpointattrib(0,"Cd",pt,color);
  addprim(0,"poly",pts);addprim(0,"poly",reverse(pts));
 }
}
"""

DISTANCE = """
// Distant copses, with irregular gaps and layers of atmospheric colour.
for(int i=0;i<185;i++){
 float x=rand(i+345)*108-76;float z=rand(i+21)*25+50;
 if(i%2){x=-38-32*rand(i+123);z=rand(i+42)*107-47;}
 if(noise(set(x,0,z)*.061)<.49)continue;
 float h=fit01(rand(i+83),2.1,6.6);
 float width=fit01(rand(i+66),.6,2.2);
 for(int j=0;j<140;j++){
  float t=rand(i*177+j);float a=j*2.4;float d=width*sqrt(t*(1-t))*1.85;
  vector center=set(x+d*sin(a),.4+h*t,z+d*cos(a));
  vector col=lerp(set(.42,.83,.58),set(1.45,1.88,1.03),float(t*rand(j+i)));
  int shape=addprim(0,"poly");
  for(int k=0;k<7;k++){
   float theta=k*6.283/7;
   int pt=addpoint(0,center+set(.51*cos(theta),.81*sin(theta),.75*cos(theta))*fit01(rand(j+k),.6,1.4));
   setpointattrib(0,"Cd",pt,col);addvertex(0,shape,pt);
  }
 }
}
"""

FLOWERS = """
vector colors[]=array({1,.045,.024},{1,.46,.028},{.93,.085,.25},{1,.78,.24});
for(int row=0;row<32;row++){
 for(int i=0;i<78;i++){
  float seed=row*84+i;
  vector pos=set(-6.4+row*.414+rand(seed)*.08,.04,-27.5+.19*i+rand(seed+3)*.08);
  vector tip=pos+set(.095*rand(seed),.48+rand(seed+31)*.26,.065*rand(seed));
  for(int k=0;k<4;k++){
   float a=seed+k*1.57;
   vector side=set(cos(a),0,sin(a));vector right=set(-sin(a),0,cos(a));
   vector mid=lerp(pos,tip,.48)+side*.105;
   int leaf[]=array(addpoint(0,pos),addpoint(0,mid+right*.064),addpoint(0,tip+side*.24-set(0,.14,0)),addpoint(0,mid-right*.064));
   foreach(int pt;leaf)setpointattrib(0,"Cd",pt,set(.09,.34,.085));
   addprim(0,"poly",leaf);addprim(0,"poly",reverse(leaf));
   int petal[]=array(addpoint(0,tip),addpoint(0,tip+side*.093+right*.079+set(0,.085,0)),addpoint(0,tip+side*.065+right*.052+set(0,.19,0)),addpoint(0,tip+side*.065-right*.052+set(0,.19,0)),addpoint(0,tip+side*.093-right*.079+set(0,.085,0)));
   foreach(int pt;petal)setpointattrib(0,"Cd",pt,colors[row/8]*fit01(rand(seed+14),.72,1.25));
   addprim(0,"poly",petal);addprim(0,"poly",reverse(petal));
  }
 }
}
"""


WATER = """
// Broken highlights and bank shading on a shallow wind-driven surface.
int nx=78; int nz=560;
for(int j=0;j<=nz;j++){
 for(int i=0;i<=nx;i++){
  float x=9.23+7.54*i/nx; float z=-38.+76.*j/nz;
  float ripple=noise(set(x*1.8,z*6.,.42));
  float bank=smooth(0.,.95,min(x-9.23,16.77-x));
  float shade=1.-.57*(1.-smooth(.85,1.45,abs(z+7.)));
  vector color=lerp(set(.072,.17,.13),set(.18,.48,.61),bank)*(.7+.45*ripple)*shade;
  color+=smooth(.69,.82,ripple)*set(.46,.58,.61);
  int pt=addpoint(0,set(x,.118+.04*(ripple-.5),z));setpointattrib(0,"Cd",pt,color);
  if(i && j)addprim(0,"poly",pt,pt-1,pt-nx-2,pt-nx-1);
 }
}
"""


def finish():
    h = ensure_connected(os.environ["HOUDINI_HOST"], 18811)
    p = h.node("/obj/POLDER_LANDSCAPE")
    main = p.node("LANDSCAPE")
    willow = p.node("WILLOW_COMPARE")
    if not main or not willow or not p.node("POLLARDED_WILLOWS"):
        raise ValueError("Run the pollard study on a matching landscape first")
    expected = {0: "POLDER", 4: "WILLOW_COMPARE", 5: "BULB_FIELDS", 6: "HORIZON"}
    inputs = main.inputs()
    if any(
        i >= len(inputs) or not inputs[i] or inputs[i].name() != name
        for i, name in expected.items()
    ):
        raise ValueError("Unexpected landscape wiring")
    if len(willow.inputs()) < 2 or willow.inputs()[1] != p.node("POLLARDED_WILLOWS"):
        raise ValueError("Unexpected willow variant")
    names = [
        "Remove_Branch_Scale",
        "Canal_Margins",
        "Wind_Ripples",
        "Canal_Surface",
        "WATER_COMPARE",
    ]
    for layer in ("SKYLINE", "FLOWERS"):
        names.extend([f"Keep_{layer}_Base", f"Grow_{layer}", f"{layer}_COMPARE"])
    if any(p.node(name) for name in names):
        raise ValueError("Refusing to overwrite an existing treatment")

    def create(kind, name, source=None):
        n = p.createNode(kind, name)
        if source:
            n.setInput(0, source)
        return n

    def detail(name, code, source=None):
        n = create("attribwrangle", name, source)
        n.parm("class").set(0)
        n.parm("snippet").set(code)
        g = n.geometry()
        print(name, n.errors(), n.warnings(), g and g.intrinsicValue("primitivecount"))
        if not g or n.errors():
            raise ValueError(name)
        return n

    clean = create("attribdelete", "Remove_Branch_Scale", p.node("POLLARDED_WILLOWS"))
    clean.parm("ptdel").set("pscale")
    meadow = detail("Canal_Margins", MEADOW, clean)
    p.node("WILLOW_COMPARE").setInput(1, meadow)
    water = detail("Wind_Ripples", WATER)
    canal = create("merge", "Canal_Surface", p.node("POLDER"))
    canal.setInput(1, water)
    water_switch = create("switch", "WATER_COMPARE", p.node("POLDER"))
    water_switch.setInput(1, canal)
    water_switch.parm("input").set(1)
    main.setInput(0, water_switch)
    for slot, name, old, code, selection in [
        (6, "SKYLINE", "HORIZON", DISTANCE, "6-99999"),
        (5, "FLOWERS", "BULB_FIELDS", FLOWERS, "0-4895"),
    ]:
        base = create("blast", "Keep_" + name + "_Base", p.node(old))
        base.parm("group").set(selection)
        base.parm("grouptype").set(4)
        new = detail("Grow_" + name, code, base)
        switch = create("switch", name + "_COMPARE", p.node(old))
        switch.setInput(1, new)
        switch.parm("input").set(1)
        main.setInput(slot, switch)
    p.layoutChildren()


if __name__ == "__main__":
    finish()
