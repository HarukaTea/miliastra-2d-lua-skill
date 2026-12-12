# SPDX-License-Identifier: MPL-2.0
"""Follow narrow source-colour ridges across neighbouring paint regions."""
import math
import numpy as np
from illustration_detail import thin_ridges


def skeleton(mask):
    mask=mask.copy()
    for _ in range(18):
        changed=False
        for second in (False,True):
            pad=np.pad(mask,1)
            p=[pad[:-2,1:-1],pad[:-2,2:],pad[1:-1,2:],pad[2:,2:],
               pad[2:,1:-1],pad[2:,:-2],pad[1:-1,:-2],pad[:-2,:-2]]
            count=sum(a.astype(np.uint8) for a in p)
            crossings=sum((~p[j]&p[(j+1)%8]).astype(np.uint8) for j in range(8))
            if second:
                open_side=~(p[0]&p[2]&p[6])&~(p[0]&p[4]&p[6])
            else:
                open_side=~(p[0]&p[2]&p[4])&~(p[2]&p[4]&p[6])
            erase=mask&(count>=2)&(count<=6)&(crossings==1)&open_side
            if erase.any():
                mask[erase]=False
                changed=True
        if not changed:break
    return mask


def chains(mask):
    h,w=mask.shape
    # Padding keeps all eight neighbour offsets on their own scan lines.
    w+=2
    nodes=set(np.flatnonzero(np.pad(mask,1)).tolist())
    offsets=(-w,-w+1,1,w+1,w,w-1,-1,-w-1)
    def neighbours(i):
        return [i+d for d in offsets if i+d in nodes]
    endpoints=[p for p in sorted(nodes) if len(neighbours(p))==1]
    for start in [*endpoints,*sorted(nodes)]:
        if start not in nodes:continue
        trail=[start];nodes.remove(start)
        while True:
            nxt=neighbours(trail[-1])
            if not nxt:break
            if len(nxt)>1 and len(trail)>1:
                old=trail[max(0,len(trail)-4)]
                vx,vy=trail[-1]%w-old%w,trail[-1]//w-old//w
                def straight(i):
                    a,b=i%w-trail[-1]%w,i//w-trail[-1]//w
                    return (vx*a+vy*b)/math.hypot(a,b)
                point=max(nxt,key=straight)
            else:point=nxt[0]
            nodes.remove(point);trail.append(point)
        if len(trail)>=8:
            yield np.array([(q%w-.5,q//w-.5) for q in trail])


def segments(points,tolerance):
    spans=[(0,len(points)-1)];result=[]
    while spans:
        a,b=spans.pop()
        axis=points[b]-points[a]
        length=np.linalg.norm(axis)
        if b-a<=3 or length<1:
            result.append((a,b));continue
        delta=points[a:b+1]-points[a]
        error=abs(delta[:,0]*axis[1]-delta[:,1]*axis[0])/length
        split=int(np.argmax(error))
        if error[split]>tolerance and 1<split<b-a-1:
            spans.extend([(a,a+split),(a+split,b)])
        else:result.append((a,b))
    return sorted(result)


def capsule(a,b,radius,ink,dims):
    w,h=dims;axis=b-a
    length=float(np.linalg.norm(axis))
    if length<.66:return None
    pos=.5*(a+b)
    fx=min(.65,max(.055,3.4*radius/max(1.,length)));fy=.32
    raw=np.array([64*h/900/fx,64*h/900/fy])
    extent=np.array([(.50*length+.46*radius)/(1-.48*fx),radius/(1-.48*fy)])
    return {"pos":[pos[0]/w,1-pos[1]/h],"rot":-math.atan2(axis[1],axis[0]),
            "size":(2*raw/[w,h]).tolist(),"scale":(extent/raw).tolist(),"color":[*ink,1.]}


def stroke_options(target):
    h,w=target.shape[:2]
    if min(h,w)<8:return
    rgb=target[...,:3]+.5*(1-target[...,3:])
    lum=rgb@np.array([.27,.54,.19],np.float32)
    dark,light=thin_ridges(target)
    # Wider pigment bands also form connected contours on illustration-sized inputs.
    border=np.pad(lum,6,mode="edge")
    for dy,dx in ((0,6),(6,0),(4,4),(4,-4)):
        a=border[6+dy:6+dy+h,6+dx:6+dx+w]-lum
        b=border[6-dy:6-dy+h,6-dx:6-dx+w]-lum
        dark=np.maximum(dark,.72*np.minimum(a,b));light=np.maximum(light,.72*np.minimum(-a,-b))
    for response,sign in ((dark,1),(light,-1)):
        mask=(response>.034)&(target[...,3]>.99)
        for chain in chains(skeleton(mask)):
            if len(chain)<max(8,min(w,h)*.028):continue
            # Suppress single-pixel zigzags before approximating the centreline.
            padded=np.pad(chain,((2,2),(0,0)),mode="edge")
            curve=sum(v*padded[i:i+len(chain)] for i,v in enumerate((1,2,3,2,1)))/9
            nodes=segments(curve,max(.64,min(w,h)*.0021))
            rows=[]
            for a,b in nodes:
                direction=curve[b]-curve[a];length=np.linalg.norm(direction)
                if length<2.:continue
                normal=np.array([-direction[1],direction[0]])/length
                line=curve[a:b+1]
                def pixels(offset):
                    p=line+offset*normal
                    return np.clip(p[:,1].astype(int),0,h-1),np.clip(p[:,0].astype(int),0,w-1)
                y,x=pixels(0);tone=lum[y,x]
                outside=min(max(2.6,min(w,h)*.012),5.5)
                ref1=lum[pixels(outside)];ref2=lum[pixels(-outside)]
                contrast=sign*np.minimum(sign*(ref1-tone),sign*(ref2-tone))
                strength=np.maximum(.018,abs(contrast))
                if np.median(response[y,x])<.033:continue
                radius=np.full(len(line),.5)
                displacement=np.zeros(len(line))
                for sign2 in (-1,1):
                    alive=np.ones(len(line),bool)
                    for ix in range(1,6):
                        alive&=sign*(lum[pixels(sign2*ix*.7)]-tone)<strength*.52
                        radius+=alive*.35
                        displacement+=alive*.35*sign2
                offset=np.median(displacement)*normal
                row=capsule(curve[a]+offset,curve[b]+offset,max(.38,np.median(radius)),np.median(rgb[y,x],axis=0),(w,h))
                if row:rows.append(row)
            # Atomic short arcs can be traded independently under a small budget.
            for i in range(0,len(rows),4):
                part=rows[i:i+4]
                if part:yield part,2.3


def arc_options(target):
    """Try a nested pair of native ellipses for a curved outline on uniform paint."""
    from illustration_contours import fitted_ellipse
    from illustration_detail import painted
    h,w=target.shape[:2];dims=(w,h)
    rgb=target[...,:3]
    dark,light=thin_ridges(target)
    def sample(points):
        return rgb[np.clip(points[:,1].astype(int),0,h-1),np.clip(points[:,0].astype(int),0,w-1)]
    seen=set()
    for response in (dark,light):
        for line in chains(skeleton((response>.041)&(target[...,3]>.99))):
            if len(line)<max(14,min(w,h)*.057):continue
            n=len(line)
            for a,b in [(0,n),(0,round(n*.70)),(round(n*.3),n)]:
                pts=line[a:b]
                if len(pts)<12:continue
                q=fitted_ellipse(pts,max(w,h))
                if q is None:continue
                _,cx,cy,hx,hy,angle,_=q
                if min(hx,hy)<2. or max(hx,hy)>.66*max(w,h):continue
                co,si=math.cos(angle),math.sin(angle)
                axes=np.array([[co,-si],[-si,-co]])
                off=(pts-[cx,cy])@axes
                normal=(off/[hx*hx,hy*hy])@axes.T
                normal/=np.maximum(1.e-6,np.linalg.norm(normal,axis=1,keepdims=True))
                common=normal.mean(0);stability=np.linalg.norm(common)
                if stability>.955 or stability<.16:continue
                common/=stability
                width=max(.8,min(hx,hy)*.068)
                inward=sample(pts-(width+2.3)*normal)
                ink=np.median(sample(pts),axis=0);paper=np.median(inward,axis=0)
                if np.mean(abs(inward-paper))>.112 or np.mean(abs(paper-ink))<.052:continue
                key=(round(cx/3),round(cy/3),round(hx/2),round(hy/2))
                if key in seen:continue
                seen.add(key)
                for thickness in (width,1.75*width):
                    outer=painted("ellipse",(cx,cy),hx+.50*thickness,hy+.50*thickness,angle,dims,ink)
                    shifted=np.array([cx,cy])-common*(.59*thickness)
                    inner=painted("ellipse",shifted,max(.5,hx-.35*thickness),
                                  max(.5,hy-.35*thickness),angle,dims,paper)
                    yield [outer,inner],2.4
