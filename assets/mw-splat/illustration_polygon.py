# SPDX-License-Identifier: MPL-2.0
"""Fill measured convex pigment boundaries with charged native isosceles triangles."""
import math
import numpy as np
from illustration_detail import convex_hull,painted


def silhouette(mask,rect,dims,ink,limit=6):
    ys,xs=np.nonzero(mask)
    if len(xs)<5:return []
    left,top,_,_=rect
    # Pixel corners approximate the outer cell boundary and keep thin tips.
    pts=np.column_stack((xs+left,ys+top))
    boundary=convex_hull(np.vstack([pts,pts+[1,0],pts+[0,1],pts+[1,1]]))
    def area(a,b,c):
        u=b-a;v=c-a
        return abs(u[0]*v[1]-u[1]*v[0])
    while len(boundary)>limit:
        cost=[area(boundary[j-1],boundary[j],boundary[(j+1)%len(boundary)]) for j in range(len(boundary))]
        boundary=np.delete(boundary,int(np.argmin(cost)),axis=0)
    if len(boundary)<3:return []
    def native(tip,a,b):
        foot=(a+b)*.5;axis=tip-foot;length=np.linalg.norm(axis)
        if length<.11:return [],0.
        unit=axis/length;side=np.array([-unit[1],unit[0]])
        half=max(.20,abs((a-foot)@side));skew=abs((a-foot)@unit)
        row=painted("triangle",.5*(tip+foot),half+.20,length*.5+.12,
                    math.atan2(-unit[0],-unit[1]),dims,ink)
        return [row],skew
    def triangle(a,b,c,depth=0):
        options=[native(a,b,c),native(b,a,c),native(c,a,b)]
        rows,err=min(options,key=lambda it:it[1])
        if err<.78 or area(a,b,c)<3.2 or depth>=2:return rows,err
        # Splitting an acute triangle at its circumcentre gives three exact
        # isosceles triangles. Splitting the longest edge at its midpoint
        # handles right triangles and supplies a second option for obtuse ones.
        nearest=sorted(((np.linalg.norm(a-b),a,b,c),(np.linalg.norm(b-c),b,c,a),(np.linalg.norm(c-a),c,a,b)),key=lambda q:-q[0])[0]
        _,aa,bb,cc=nearest
        mid=.5*(aa+bb)
        results=[]
        for t0 in [[(cc,aa,mid),(cc,mid,bb)]]:
            sub=[triangle(*tri,depth+1) for tri in t0]
            results.append((sum([r[0] for r in sub],[]),max(r[1] for r in sub)))
        uv=np.vstack((b-a,c-a));det=np.linalg.det(uv)
        if abs(det)>1.e-7:
            ctr=a+np.linalg.solve(2*uv,np.sum(uv*uv,axis=1))
            bary=np.linalg.solve(uv.T,ctr-a)
            if min(*bary,1-bary.sum())>=-1.e-6:
                bits=[native(ctr,x,y)[0] for x,y in ((a,b),(b,c),(c,a)) if area(ctr,x,y)>.45]
                results.append((sum(bits,[]),.02))
        results.append((rows,err))
        return min(results,key=lambda item:len(item[0])+.76*item[1]**1.25)
    count=len(boundary);memo={}
    def partition(a,b):
        if b-a<2:return [],0.
        if (a,b) in memo:return memo[a,b]
        best=None
        for mid in range(a+1,b):
            block,skew=triangle(boundary[a],boundary[mid],boundary[b])
            lhs,lc=partition(a,mid);rhs,rc=partition(mid,b)
            combined=lhs+rhs+block;value=lc+rc+len(block)+.70*skew**1.22
            if best is None or value<best[1]:best=combined,value
        memo[a,b]=best
        return best
    return partition(0,count-1)[0]
