# SPDX-License-Identifier: MPL-2.0
"""Locate a matched pair of chromatic focal features in an illustration."""
import math
import numpy as np
from PIL import Image,ImageFilter
from flat_seed import components


def focal_pair(source,side=200):
    k=min(1.,side/max(source.size))
    dims=tuple(max(1,round(i*k)) for i in source.size)
    sample=source.resize(dims,Image.Resampling.LANCZOS)
    if sample.getchannel("A").getextrema()[0]<245:
        return []
    im=sample.convert("RGB");pix=np.asarray(im,np.float32)/255
    h,s,v=(np.asarray(im.convert("HSV"),np.float32)/255).transpose(2,0,1)
    lum=pix@np.array([.27,.54,.19],np.float32)
    rows,cols=h.shape
    best_score=0.;best=[]
    for axis in np.arange(0,1,1/16):
        dh=np.abs((h-axis+.5)%1-.5)
        mask=(dh<.070)&(s>.225)&(v>.285)
        blurred=np.asarray(Image.fromarray(np.uint8(mask)*255).filter(ImageFilter.GaussianBlur(max(.72,side*.0085))))
        islands=[]
        for yy,xx in components(blurred>79,max(10,round(rows*cols*.00078))):
            x0,x1=xx.min(),xx.max()+1;y0,y1=yy.min(),yy.max()+1
            w=x1-x0;height=y1-y0
            if min(w,height)<4 or w>cols*.30 or height>rows*.29 or not .42<w/height<2.55:
                continue
            if min(x0,y0)<1 or x1>=cols-1 or y1>=rows-1:
                continue
            cx,cy=(x0+x1)/2,(y0+y1)/2
            rr=np.s_[max(0,int(y0-height*.36)):min(rows,int(y1+height*.44)),max(0,int(x0-w*.50)):min(cols,int(x1+w*.50))]
            around=np.mean((lum[rr]>.69)&(s[rr]<.32))
            if around<.15:
                continue
            vivid=float(np.mean(s[yy,xx]));contrast=float(np.std(lum[rr]))
            islands.append((cx,cy,w,height,len(xx),vivid,around,contrast))
        for i,a in enumerate(islands):
            for b in islands[i+1:]:
                dx=abs(a[0]-b[0]);dy=abs(a[1]-b[1]);width=(a[2]+b[2])*.5
                if not max(1.65*width,cols*.12)<dx<min(cols*.82,width*6.8) or dy>.30*dx:
                    continue
                size_ratio=min(a[4],b[4])/max(a[4],b[4])
                if size_ratio<.42:
                    continue
                # Eyelike focal islands have bright surround, an ink rim, and a broad tonal range.
                score=(min(a[4],b[4])**.43 * (a[5]+b[5])**1.4 * (a[6]+b[6])**.8 *
                       (a[7]+b[7])**1.6 * size_ratio**.85 * (1-dy/dx))
                if score>best_score:
                    best_score=score
                    best=[(float(q[0]/cols),float(q[1]/rows),float(q[2]/cols),float(q[3]/rows),float(axis)) for q in sorted((a,b))]
    return best if best_score>.70 else []


def focal_weight(target, pair):
    h,w=target.shape[:2]
    y,x=np.mgrid[:h,:w]+.5
    field=np.ones((h,w),np.float32)
    for cx,cy,dx,dy,_ in pair:
        r=((x/w-cx)/(dx*.73))**2+((y/h-cy)/(dy*.81))**2
        field+=3.4*np.exp(-.82*r)
    return field


def eye_layers(target, eye):
    from illustration_detail import component_rows,painted
    from low_count import shape_row
    h,w=target.shape[:2];dims=(w,h)
    x,y,dx,dy,hue=eye
    cx,cy,bw,bh=x*w,y*h,dx*w,dy*h
    ly, lx = max(0,int(cy-bh)), max(0,int(cx-bw*.69))
    by,rx = min(h,math.ceil(cy+bh*.70)), min(w,math.ceil(cx+bw*.70))
    rgb=target[ly:by,lx:rx,:3]
    hue_map,sat,value=(np.asarray(Image.fromarray((rgb*255+.5).astype(np.uint8)).convert("HSV"),np.float32)/255).transpose(2,0,1)
    yy,xx=np.mgrid[ly:by,lx:rx]+.5
    distance=abs((hue_map-hue+.5)%1-.5)
    colored=(distance<.090)&(sat>.155)&(value>.26)&(abs(xx-cx)<bw*.62)&(abs(yy-cy)<bh*.67)
    if colored.sum()<9:
        return []
    xlo,xhi=np.quantile(xx[colored],[.011,.989])
    ylo,yhi=np.quantile(yy[colored],[.009,.991])
    cx=.5*(xlo+xhi)
    hx=(xhi-xlo)*.53
    above=(abs(xx-cx)<hx*.66)&(yy<ylo+bh*.05)&(yy>ylo-bh*.54)
    navy=above&(distance>.11)&(sat>.20)&(value<.63)&(rgb[...,2]>=rgb[...,0]*.83)
    if navy.sum()>bw*bh*.065:
        ylo=min(ylo,float(np.quantile(yy[navy],.045)))
    hy=(yhi-ylo)*.535
    cy=(yhi+ylo)*.5
    u,v=(xx-cx)/max(1,hx),(yy-cy)/max(1,hy)
    inside=u*u+v*v<1
    actual=inside&((colored|navy)|((sat>.16)&(value<.60)&(v<-.20)))
    def paint(mask,fallback):
        if mask.sum()<3:
            return np.asarray(fallback)
        return np.median(rgb[mask],axis=0)
    upper=paint(actual&(v<-.26),paint(colored,rgb.mean(axis=(0,1))))
    middle=paint(colored&(v>-.18)&(v<.46),upper)
    lower=paint(colored&(v>.38),middle)
    rows=[painted("ellipse",(cx,cy),hx,hy,0,dims,upper)]
    def wash(mx,my,a,b,color,soft=.76):
        row=shape_row((mx,my,a,b,0,soft),dims)
        return {**row,"color":[*color,1.]}
    if navy.sum()>bw*bh*.065:
        yl=float(np.quantile(yy[colored],.05))
        rows.append(painted("ellipse",(cx,(yl+yhi)*.5),hx*.955,(yhi-yl)*.54,0,dims,middle))
        rows.append(wash(cx,cy+hy*.48,hx*.91,hy*.59,lower))
    else:
        rows.append(wash(cx,cy+hy*.17,hx*.99,hy*.93,middle,.54))
        rows.append(wash(cx,cy+hy*.57,hx*.97,hy*.62,lower))
    # Dark pupil embedded in lighter pigment, when an actual bounded island is present.
    luminosity=rgb @ np.array([.27,.54,.19],np.float32)
    if np.linalg.norm(lower-upper)>.21 and navy.sum()<=bw*bh*.065:
        area=inside&(abs(u)<.50)&(v>-.60)&(v<.52)
        pupil=area&(luminosity<np.clip(np.median(luminosity[colored])*.67,.14,.48))
        for ys,xs in components(pupil,4):
            mx,my=xx[ys,xs].mean(),yy[ys,xs].mean()
            ex=(xs.max()-xs.min()+1)*.50;ey=(ys.max()-ys.min()+1)*.50
            if ex>.49*hx or ey<ex*.72 or ey>hy*.64 or abs(my-cy)>.47*hy:
                continue
            tone=np.quantile(rgb[ys,xs],.35,axis=0)
            rows.append(painted("ellipse",(mx,my),ex,ey,0,dims,tone))
    # Trace enclosed bright components. A pale star and each tear catchlight
    # are evaluated from their own masks and retain their source colour.
    if navy.sum()>bw*bh*.065:
        stretch=max(1,round(hx*.31))
        padded=np.pad(luminosity,((0,0),(stretch,stretch)),mode="edge")
        sides=np.minimum(padded[:,:luminosity.shape[1]],padded[:,2*stretch:])
        ridge=(sides-luminosity>.075)&(abs(u)<.44)&(v>-.64)&(v<.58)
        parts=[(ys,xs) for ys,xs in components(ridge,4) if np.ptp(ys)>=np.ptp(xs)*.84]
        if parts:
            ys,xs=max(parts,key=lambda q:len(q[0]))
            px=xx[ys,xs];py=yy[ys,xs]
            top,bottom=np.quantile(py,[.01,.99]);mx=np.median(px)
            my=(top+bottom)/2;ey=max(1,(bottom-top)*.56)
            ex=min(hx*.33,max(hx*.13,(np.quantile(px,.97)-np.quantile(px,.03))*.65))
            tone=np.quantile(rgb[ys,xs],.22,axis=0)
            rows.append(painted("ellipse",(mx,my),ex,ey,0,dims,tone))
            rows.append(wash(mx,my+.18*ey,ex*.85,ey*.77,paint((abs(xx-mx)<ex*.63)&(abs(yy-my-ey*.18)<ey*.44),tone)))
    window=(u*u+(v*.91)**2<1.19)&(abs(u)<1.04)
    corners=(abs(u)>.85)&(v<-.70)
    bright=(value>.88)&(np.min(rgb,axis=2)>.77)&(sat<.25)
    for ys,xs in sorted(components(bright,max(3,round(hx*hy*.008))),key=lambda pair:-len(pair[0])):
        if xs.min()==0 or ys.min()==0 or xs.max()+1==rgb.shape[1] or ys.max()+1==rgb.shape[0]:
            continue
        gx,gy=xs+lx,ys+ly
        if len(gx)>hx*hy*.94 or np.mean(window[ys,xs]&~corners[ys,xs])<.75:
            continue
        px,py=(gx.mean()+.5-cx)/hx,(gy.mean()+.5-cy)/hy
        if (abs(px)>.80 and py<.65) or (py<-.77 and abs(px)>.55):
            continue
        candidates=component_rows(gy,gx,target)
        if not candidates:
            continue
        # Choose the compound shape only when its measured outline is point-like.
        group=next((q for q,bonus in candidates if bonus>2. and abs(px)<.38 and abs(py)<.42),candidates[0][0])
        if len(group)>2:
            for row in group:row["ink_group"]=f"radial-{round(cx)}-{round(cy)}"
        rows.extend(group)
    return rows


def mouth_layers(target,pair):
    from illustration_detail import painted
    from low_count import shape_row
    if not pair:
        return [],None
    h,w=target.shape[:2];dims=(w,h)
    a,b=[np.array([q[0]*w,q[1]*h]) for q in pair]
    vector=b-a;span=np.linalg.norm(vector)
    if span<18:
        return [],None
    eye_mid=(a+b)/2;u=vector/span;v=np.array([-u[1],u[0]])
    # Work in coordinates aligned to the detected pair.
    dx=np.arange(-math.ceil(span*.43),math.ceil(span*.43)+1)
    dy=np.arange(max(2,round(span*.16)),max(4,round(span*.98)))
    if len(dy)<6:return [],None
    grid=eye_mid+dx[None,:,None]*u+dy[:,None,None]*v
    def sample(shift):
        pos=grid+shift*v
        return target[np.clip(np.floor(pos[...,1]).astype(int),0,h-1),
                      np.clip(np.floor(pos[...,0]).astype(int),0,w-1),:3]
    rgb=sample(0);luma=np.array([.27,.54,.19],np.float32)
    center=rgb@luma
    if np.median(center)<.58:
        return [],None
    near=max(2,span*.042);high=sample(-near);low=sample(near)
    dark=np.maximum(0,np.minimum(high@luma-center,low@luma-center))
    red=np.maximum(0,(rgb[...,0]-rgb[...,1])-.5*((high[...,0]-high[...,1])+(low[...,0]-low[...,1])))
    # Reject transitions into hair or clothing on just one side of a boundary.
    level=np.minimum(high@luma,low@luma)
    strength=np.minimum(.29,dark+.32*red)*np.clip((level-.53)/.27,0,1)
    strength-=.013*np.minimum(1,np.abs(high-low).max(axis=2)*4)
    best=None
    for radius in (.155,.19,.23):
        for offset in (-.07,0,.07):
            columns=np.flatnonzero(abs(dx/span-offset)<=radius)
            if len(columns)<5:continue
            previous=strength[:,columns[0]].copy()
            paths=[]
            for col in columns[1:]:
                choices=np.stack((np.r_[-1.e3,previous[:-1]]-.010,previous,np.r_[previous[1:],-1.e3]-.010))
                index=choices.argmax(axis=0)
                previous=strength[:,col]+np.max(choices,axis=0)
                paths.append(index-1)
            end=int(previous.argmax())
            path=[end]
            for step in reversed(paths):path.append(path[-1]+int(step[path[-1]]))
            sel=np.array(path[::-1]);response=strength[sel,columns]
            support=np.mean(response>.018)
            score=np.mean(response)*np.sqrt(len(columns))*(.35+.65*support)
            if best is None or score>best[0]:best=score,sel,columns
    if best is None:return [],None
    _,sel,columns=best
    response=strength[sel,columns]
    if (response>.018).mean()<.44 or np.quantile(response,.75)<.032:
        return [],None
    points=grid[sel,columns].copy()
    grey=(rgb[sel,columns]@luma)
    # Measure the full width of the visible ink normal to the traced stroke.
    dif=np.maximum(.014, .5*((high[sel,columns]+low[sel,columns])@luma)-grey)
    thick=np.ones(len(points))
    lower_side=np.zeros(len(points))
    for sign in (-1,1):
        alive=np.ones(len(points),bool)
        for dist in range(1,max(2,round(near))):
            val=sample(dist*sign)[sel,columns]@luma
            alive&=(val-grey<dif*.56)
            thick+=alive
            lower_side+=sign*alive
    points+=.5*lower_side[:,None]*v
    yfilter=np.pad(points,((2,2),(0,0)),mode="edge")
    points=sum(weight*yfilter[j:j+len(points)] for j,weight in enumerate((1,2,3,2,1)))/9
    length=len(points);n=int(np.clip(round(length/max(4.,np.median(thick)*2.1)),3,7))
    rows=[]
    # Restore only locally uniform underpaint obscured by an earlier angular approximation.
    under=np.median(np.vstack([high[sel,columns],low[sel,columns]]),axis=0)
    variation=np.median(abs(np.vstack([high[sel,columns],low[sel,columns]])-under))
    if variation<.043:
        x0,y0=points.min(axis=0);x1,y1=points.max(axis=0)
        base=shape_row(((x0+x1)/2,(y0+y1)/2,(x1-x0)*.63+2,(y1-y0)*.80+near*.9,0,.58),dims)
        rows.append({**base,"color":[*under,1.]})
    for ids in np.array_split(np.arange(length),n):
        if len(ids)<2:continue
        p,q=points[ids[0]],points[ids[-1]]
        delta=q-p;middle=points[ids].mean(0)
        ink=np.median(rgb[sel[ids],columns[ids]],axis=0)
        rows.append(painted("ellipse",middle,np.linalg.norm(delta)*.74+.65,
                            max(.32,np.median(thick[ids])*.58),-math.atan2(delta[1],delta[0]),dims,ink))
    from illustration_union import fitted_union
    margin=max(4.,1.7*near)
    xy0=np.maximum(0,np.floor(points.min(0)-margin).astype(int))
    xy1=np.minimum(dims,np.ceil(points.max(0)+margin).astype(int))
    gy,gx=np.mgrid[xy0[1]:xy1[1],xy0[0]:xy1[0]]+.5
    delta=(gx[...,None]-points[:,0])**2+(gy[...,None]-points[:,1])**2
    closest=np.argmin(delta,axis=2)
    local=target[xy0[1]:xy1[1],xy0[0]:xy1[0],:3]
    back=.5*(low[sel,columns]+high[sel,columns])[closest]
    pigment=rgb[sel,columns][closest]
    direction=back-pigment
    alpha=np.clip(np.sum((back-local)*direction,axis=2)/(np.sum(direction*direction,axis=2)+.00004),0,1)
    alpha[np.min(delta,axis=2)>(near*.84+2)**2]=0
    early=1 if rows and rows[0].get("kind","splat")=="splat" else 0
    rows[early:]=fitted_union(rows[early:],alpha,int(xy0[0]),int(xy0[1]),dims,steps=38)
    return rows,(points.min(0),points.max(0))
