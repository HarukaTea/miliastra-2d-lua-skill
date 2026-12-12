// SPDX-License-Identifier: MPL-2.0
// Differentiate the visible composite of Miliastra's solid and nine-slice primitives.
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <vector>

namespace {
constexpr int parameter_count = 11;
using Ink = std::array<float,4>;
using Parameters = std::array<float,parameter_count>;
using Gradient = std::array<double,parameter_count>;
struct Layer {
    int kind, shared_ink;
    Parameters p, lower, upper;
    Gradient first{}, second{}, grad{};
};
struct Hit {
    int pixel;
    float mask, du, dv, u, v;
    Ink difference;
};
struct Bounds { int l,r,t,b; };
struct Angle { float c,s,hx,hy,fx,fy; };

template<typename T> bool read_value(std::istream& input,T& value) {
    return bool(input.read(reinterpret_cast<char*>(&value),sizeof(value)));
}
float clamp01(float x) { return std::clamp(x,0.f,1.f); }

struct Footprint { float mask,du,dv; };
Footprint footprint(int kind, const Angle& a, float u, float v, float aa) {
    const float x=std::abs(u), y=std::abs(v);
    if(kind==3){
        if(x>a.hx || y>a.hy)return {};
        const float rx=a.hx*a.fx, ry=a.hy*a.fy;
        const float ax=std::max(0.f,(x-a.hx+rx)/rx), ay=std::max(0.f,(y-a.hy+ry)/ry);
        const float tx=std::copysign(ax,u)-2.f/256, ty=std::copysign(ay,v)+2.f/256;
        const float r=std::sqrt(tx*tx+ty*ty);
        if(r>=1)return {};
        const float z=1-r, slope=-(.5f+3*z*(1-z))/std::max(r,.00001f);
        return {z*(.5f+z*(1.5f-z)), ax>0?slope*tx/rx:0.f, ay>0?slope*ty/ry:0.f};
    }
    float signed_distance,gu,gv;
    if(kind==0){
        const float dx=a.hx-x, dy=a.hy-y;
        signed_distance=std::min(dx,dy);
        gu=dx<dy?-std::copysign(1.f,u):0.f;
        gv=dx<dy?0.f:-std::copysign(1.f,v);
    }else if(kind==1){
        const float xx=u/a.hx, yy=v/a.hy, q=xx*xx+yy*yy;
        const float minr=std::min(a.hx,a.hy);
        if(q<1.f-aa*1.8f/minr)return {1,0,0};
        if(q>1.f+aa*2.5f/minr+aa*aa/(minr*minr))return {};
        gu=-xx/a.hx;gv=-yy/a.hy;
        const float length=std::max(.000001f,std::sqrt(gu*gu+gv*gv));
        signed_distance=.5f*(1-q)/length;gu/=length;gv/=length;
    }else{
        const float normal=std::sqrt(4/(a.hx*a.hx)+1/(a.hy*a.hy));
        const float side=(1-v/a.hy-2*x/a.hx)/normal, base=v+a.hy;
        signed_distance=std::min(side,base);
        gu=side<base?-std::copysign(2.f/(a.hx*normal),u):0.f;
        gv=side<base?-1.f/(a.hy*normal):1.f;
    }
    float k=.5f+signed_distance/aa;
    if(k<=0)return {};
    if(k>=1)return {1,0,0};
    return {k,gu/aa,gv/aa};
}

class Program {
public:
    int width,height,steps; float aa_start,aa_end,rate,edge_weight,clean_weight=0;
    Ink background; std::vector<Layer> layers;
    std::vector<Ink> target, pixels, image_gradient, error, underpaint;
    std::vector<float> importance, local_contrast;
    std::vector<std::vector<Hit>> tape;
    Gradient bg_first{},bg_second{};
    std::vector<Angle> angles;
    Program(std::istream& in){
        int32_t header[5];in.read(reinterpret_cast<char*>(header),sizeof(header));
        width=header[1];height=header[2];const int count=header[3];steps=header[4];
        if(!in||header[0]!=0x4e465431||width<1||height<1||width*int64_t(height)>2000000||count<1||count>2500||steps<1)
            throw std::runtime_error("invalid drawing dimensions or layer budget");
        read_value(in,aa_start);read_value(in,aa_end);read_value(in,rate);read_value(in,edge_weight);read_value(in,background);
        size_t size=static_cast<size_t>(width)*height;
        target.resize(size);importance.resize(size);pixels.resize(size);image_gradient.resize(size);error.resize(size);
        in.read(reinterpret_cast<char*>(target.data()),size*sizeof(Ink));
        in.read(reinterpret_cast<char*>(importance.data()),size*sizeof(float));
        layers.resize(count);tape.resize(count);angles.resize(count);
        for(auto& layer:layers){
            read_value(in,layer.kind);read_value(in,layer.shared_ink);read_value(in,layer.p);
            read_value(in,layer.lower);read_value(in,layer.upper);
            if(layer.kind<0||layer.kind>3||layer.shared_ink>=count)throw std::runtime_error("invalid native layer");
        }
        if(!in)throw std::runtime_error("truncated drawing data");
        while(in.peek()!=std::char_traits<char>::eof()){
            int32_t signature=0;read_value(in,signature);
            if(signature==0x434c454e){
                if(!read_value(in,clean_weight)||!std::isfinite(clean_weight)||clean_weight<0)
                    throw std::runtime_error("invalid surface weight");
                continue;
            }
            if(signature!=0x42415345)throw std::runtime_error("invalid underpaint frame");
            underpaint.resize(size);
            if(!in.read(reinterpret_cast<char*>(underpaint.data()),size*sizeof(Ink)))
                throw std::runtime_error("truncated underpaint frame");
        }
        if(clean_weight>0){
            local_contrast.resize(size);
            for(int y=0;y<height;y++)for(int x=0;x<width;x++){
                const int i=y*width+x;
                float contrast=0;
                for(int yy=std::max(0,y-1);yy<=std::min(height-1,y+1);yy++)
                    for(int xx=std::max(0,x-1);xx<=std::min(width-1,x+1);xx++)
                        for(int c=0;c<3;c++)
                            contrast=std::max(contrast,std::abs(target[i][c]-target[yy*width+xx][c]));
                local_contrast[i]=contrast;
            }
        }
    }

    void forward(float aa){
        if(underpaint.empty())std::fill(pixels.begin(),pixels.end(),background);
        else std::copy(underpaint.begin(),underpaint.end(),pixels.begin());
        for(size_t i=0;i<layers.size();i++){
            auto &samples=tape[i];samples.clear();
            const auto& layer=layers[i];const auto& p=layer.p;
            auto &a=angles[i];
            a={std::cos(p[4]),std::sin(p[4]),std::exp(p[2]),std::exp(p[3]),std::exp(p[5]),std::exp(p[6])};
            const float dx=std::abs(a.c)*a.hx+std::abs(a.s)*a.hy+aa,dy=std::abs(a.s)*a.hx+std::abs(a.c)*a.hy+aa;
            const Bounds box{std::max(0,int(std::floor(p[0]-dx))),std::min(width,int(std::ceil(p[0]+dx))),
                             std::max(0,int(std::floor(p[1]-dy))),std::min(height,int(std::ceil(p[1]+dy)))};
            for(int y=box.t;y<box.b;y++){
                const float yy=p[1]-y-.5f;
                for(int x=box.l;x<box.r;x++){
                    const float xx=x+.5f-p[0],u=a.c*xx+a.s*yy,v=-a.s*xx+a.c*yy;
                    auto k=footprint(layer.kind,a,u,v,aa);
                    if(k.mask<=0)continue;
                    int at=y*width+x;auto &pixel=pixels[at];
                    Ink diff{p[7]-pixel[0],p[8]-pixel[1],p[9]-pixel[2],1-pixel[3]};
                    for(int c=0;c<4;c++)pixel[c]+=p[10]*k.mask*diff[c];
                    samples.push_back({at,k.mask,k.du,k.dv,u,v,diff});
                }
            }
        }
    }

    double loss(){
        double total=0;
        for(size_t i=0;i<pixels.size();i++){
            Ink& e=error[i];Ink& g=image_gradient[i];float a=pixels[i][3]-target[i][3];e[3]=1.35f*a;
            for(int c=0;c<3;c++)e[c]=pixels[i][c]-target[i][c]-.5f*a;
            float w=importance[i];
            for(int c=0;c<4;c++){
                float v=e[c],s=std::sqrt(v*v+.055f*.055f);
                g[c]=w*(v/s+1.4f*v);total+=w*(s-.055f+.70f*v*v);
            }
        }
        if(edge_weight>0){
            for(int y=0;y<height;y++)for(int x=0;x<width;x++){
                int i=y*width+x;
                for(int axis=0;axis<2;axis++){
                    if((axis==0&&x==0)||(axis==1&&y==0))continue;
                    int j=i-(axis?width:1);float jump=0;
                    for(int c=0;c<4;c++)jump=std::max(jump,std::abs(target[i][c]-target[j][c]));
                    float w=edge_weight*std::min(importance[i],importance[j])*(.45f+std::min(1.f,5.f*jump));
                    for(int c=0;c<4;c++){
                        float v=error[i][c]-error[j][c],s=std::sqrt(v*v+.034f*.034f),g=w*v/s;
                        total+=w*(s-.034f);image_gradient[i][c]+=g;image_gradient[j][c]-=g;
                    }
                }
            }
        }
        if(clean_weight>0){
            // Evaluate short jumps and longer colour ramps independently. Samples next to
            // a true contour retain their contrast; quiet source areas penalise new seams.
            for(int step: {1,4,9})for(int axis=0;axis<2;axis++){
                for(int y=(axis?step:0);y<height;y++)for(int x=(axis?0:step);x<width;x++){
                    const int i=y*width+x, j=i-step*(axis?width:1);
                    float context=std::max(local_contrast[i],local_contrast[j]);
                    context=std::max(context,local_contrast[i-(step/2)*(axis?width:1)]);
                    const float wt=clean_weight*std::min(importance[i],importance[j])/
                                   ((1.f+step*.54f)*(1.f+context*context*830.f));
                    for(int c=0;c<3;c++){
                        const float desired=target[i][c]-target[j][c];
                        const float change=pixels[i][c]-pixels[j][c];
                        const float excess=std::abs(change)-std::abs(desired)-context*.67f-.008f;
                        if(excess<=0)continue;
                        total+=wt*excess*excess;
                        const float g=std::copysign(2.f*wt*excess,change);
                        image_gradient[i][c]+=g;image_gradient[j][c]-=g;
                    }
                }
            }
        }
        for(auto &g:image_gradient)g[3]=1.35f*g[3]-.5f*(g[0]+g[1]+g[2]);
        return total/(width*height);
    }

    void backward(){
        for(int i=int(layers.size())-1;i>=0;i--){
            auto& layer=layers[i];auto &g=layer.grad;g.fill(0);const auto& p=layer.p;auto a=angles[i];
            for(const auto& t:tape[i]){
                auto &ig=image_gradient[t.pixel];const auto& d=t.difference;
                float ink=ig[0]*d[0]+ig[1]*d[1]+ig[2]*d[2]+ig[3]*d[3];
                const float through=t.mask*p[10];
                if(t.du!=0||t.dv!=0){
                    float gu=ink*p[10]*t.du,gv=ink*p[10]*t.dv;
                    g[0]+=-a.c*gu+a.s*gv;g[1]+=a.s*gu+a.c*gv;
                    g[2]-=gu*t.u;g[3]-=gv*t.v;g[4]+=gu*t.v-gv*t.u;
                    if(layer.kind==3){g[5]+=gu*(std::copysign(a.hx,t.u)-t.u);g[6]+=gv*(std::copysign(a.hy,t.v)-t.v);}
                }
                for(int c=0;c<3;c++)g[7+c]+=through*ig[c];
                g[10]+=t.mask*ink;
                for(auto& v:ig)v*=1-through;
            }
        }
    }
    static double adam(double gradient,double& m,double& v,double bm,double bv){
        m=.88*m+.12*gradient;v=.98*v+.02*gradient*gradient;
        return (m/bm)/(std::sqrt(v/bv)+1.e-7);
    }
    void fit(){
        for(int t=1;t<=steps;t++){
            float progress=float(t-1)/std::max(1,steps-1);
            float aa=aa_end+(aa_start-aa_end)*std::max(0.f,1-progress*1.8f);
            forward(aa);double value=loss();backward();
            double bm=1-std::pow(.88,t),bv=1-std::pow(.98,t);
            float decay=rate*(.14f+.86f*std::pow(1-progress,1.08f));
            for(size_t i=0;i<layers.size();i++){
                int owner=layers[i].shared_ink;
                if(owner>=0&&owner!=int(i))
                    for(int j=7;j<11;j++)layers[owner].grad[j]+=layers[i].grad[j];
            }
            for(size_t i=0;i<layers.size();i++){
                auto& l=layers[i];const auto& a=angles[i];
                Parameters rates{.30f,.30f,std::min(.040f,.48f/std::max(2.f,a.hx)),
                    std::min(.040f,.48f/std::max(2.f,a.hy)),std::min(.045f,.56f/std::max(a.hx,a.hy)),
                    .074f,.074f,.011f,.011f,.011f,.016f};
                for(int j=0;j<parameter_count;j++){
                    if(l.lower[j]==l.upper[j]||(j>=7&&l.shared_ink>=0&&l.shared_ink!=int(i)))continue;
                    double g=adam(l.grad[j],l.first[j],l.second[j],bm,bv);
                    l.p[j]=std::clamp(float(l.p[j]-decay*rates[j]*g),l.lower[j],l.upper[j]);
                }
            }
            for(size_t i=0;i<layers.size();i++){int owner=layers[i].shared_ink;
                if(owner>=0&&owner!=int(i))for(int j=7;j<11;j++)layers[i].p[j]=layers[owner].p[j];}
            if(underpaint.empty()&&background[3]>.9999){
                for(int c=0;c<3;c++){double sum=0;for(const auto& g:image_gradient)sum+=g[c];
                    background[c]=clamp01(float(background[c]-.006*decay*adam(sum,bg_first[c],bg_second[c],bm,bv)));}
            }
            if(t==1||t==steps)std::cout<<t<<" "<<value<<"\n";
        }
    }
    void save(std::ostream& out){
        out.write(reinterpret_cast<const char*>(&background),sizeof(background));
        for(const auto& l:layers)out.write(reinterpret_cast<const char*>(&l.p),sizeof(l.p));
        if(!out)throw std::runtime_error("could not write optimised parameters");
    }
};
}
int main(int argc,char** argv){
    if(argc!=3)return 2;
    try {
        std::ifstream in(argv[1],std::ios::binary);Program p(in);p.fit();
        std::ofstream out(argv[2],std::ios::binary);p.save(out);
    }catch(const std::exception& e){std::cerr<<e.what()<<"\n";return 1;}
    return 0;
}

