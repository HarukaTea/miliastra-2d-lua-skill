// SPDX-License-Identifier: MPL-2.0
// Choose a native layer against the visible residual, charging for spurious boundaries.
#include <algorithm>
#include <array>
#include <cmath>
#include <fstream>
#include <iostream>
#include <random>
#include <string>
#include <vector>

namespace {
struct Field {
    float under[3], delta[3], through, weight, under_alpha, alpha_error;
};
struct Shape {
    int kind;
    double x, y, hx, hy, angle, soft;
    double gain = -1.e30;
    std::array<double,4> color{};
};
struct Normal {
    double mass=0, spread=0, dot=0, opacity_dot=0, opacity_spread=0;
    double color_sum[3]{}, projection[3]{};
    void add(double coefficient, const double under[3], const double delta[3],
             double opening, double alpha_error, double weight) {
        mass += weight * coefficient * coefficient;
        opacity_dot += 2.2*weight*alpha_error*opening;
        opacity_spread += 2.2*weight*opening*opening;
        for(int c=0;c<3;c++){
            projection[c] += weight*coefficient*delta[c];
            color_sum[c] += weight*coefficient*under[c];
            spread += weight*under[c]*under[c];
            dot += weight*under[c]*delta[c];
        }
    }
    void solve(Shape& shape) const {
        shape.gain=-1.e25;
        if(mass<.035)return;
        double variance=spread+opacity_spread, target_alpha=opacity_dot-dot;
        for(int c=0;c<3;c++){
            variance-=color_sum[c]*color_sum[c]/mass;
            target_alpha+=projection[c]*color_sum[c]/mass;
        }
        double free=std::clamp(target_alpha/std::max(variance,1.e-8),0.,1.);
        for(double alpha: {free,.50,.80,1.}){
            double gain=2*alpha*(opacity_dot-dot)-alpha*alpha*(spread+opacity_spread);
            std::array<double,4> paint{0.,0.,0.,alpha};
            for(int c=0;c<3;c++){
                double rhs=projection[c]+alpha*color_sum[c];
                paint[c]=std::clamp(rhs/mass,0.,alpha);
                gain+=2*paint[c]*rhs-mass*paint[c]*paint[c];
            }
            if(gain>shape.gain){shape.gain=gain;shape.color=paint;}
        }
    }
};

struct Kernel {
    int kind;
    double hx,hy,ix,iy,soft,normal;
    explicit Kernel(const Shape& s):kind(s.kind),hx(s.hx),hy(s.hy),ix(1/hx),iy(1/hy),
                                    soft(s.soft),normal(std::hypot(2*ix,iy)){}
    double at(double u,double v) const {
        double x=std::abs(u), y=std::abs(v);
        if(kind==0)return std::clamp(.5+std::min(hx-x,hy-y),0.,1.);
        if(kind==1){
            double a=u*ix,b=v*iy,q=a*a+b*b;
            if(q>1+2.5*std::max(ix,iy))return 0.;
            return std::clamp(.5+(1-q)/std::max(1.e-8,2*std::sqrt(a*a*ix*ix+b*b*iy*iy)),0.,1.);
        }
        if(kind==2)return std::clamp(.5+std::min(v+hy,(1-v*iy-2*x*ix)/normal),0.,1.);
        if(x>hx||y>hy)return 0.;
        double a=std::copysign(std::max(0.,x*ix-1+soft)/soft,u)-2./256;
        double b=std::copysign(std::max(0.,y*iy-1+soft)/soft,v)+2./256;
        double z=std::max(0.,1-std::sqrt(a*a+b*b));
        return z*(.5+z*(1.5-z));
    }
};
void boundary(Normal& system,const Field& p,const Field& q,double k,double other,double strength){
    double offset[3], residual[3];
    for(int c=0;c<3;c++){
        offset[c]=k*p.under[c]-other*q.under[c];
        residual[c]=p.delta[c]-q.delta[c];
    }
    system.add(k-other,offset,residual,k*(1-p.under_alpha)-other*(1-q.under_alpha),
               p.alpha_error-q.alpha_error,strength*std::min(p.weight,q.weight));
}
class Search {
    const std::vector<Field>& field;
    int w,h;
    double boundary_weight;
    int contained;
    double width_limit;
    std::vector<double> previous;
public:
    Search(const std::vector<Field>& image,int width,int height,double edge,int local,double limit)
        :field(image),w(width),h(height),boundary_weight(edge),contained(local),width_limit(limit),previous(width){}
    void evaluate(Shape& shape){
        double c=std::cos(shape.angle),s=std::sin(shape.angle);
        double ex=std::abs(c)*shape.hx+std::abs(s)*shape.hy+1.7;
        double ey=std::abs(s)*shape.hx+std::abs(c)*shape.hy+1.7;
        if(width_limit>0&&2*ex>w*width_limit){
            shape.gain=-1.e25;
            return;
        }
        if(((contained&1)&&shape.x-ex<-.15)||((contained&2)&&shape.y-ey<-.15)||
           ((contained&4)&&shape.x+ex>w+.15)||((contained&8)&&shape.y+ey>h+.15)){
            shape.gain=-1.e25;
            return;
        }
        int left=std::max(0,int(std::floor(shape.x-ex))),right=std::min(w,int(std::ceil(shape.x+ex)));
        int top=std::max(0,int(std::floor(shape.y-ey))),bottom=std::min(h,int(std::ceil(shape.y+ey)));
        shape.gain=-1.e25;
        if(left>=right||top>=bottom)return;
        Normal system;
        Kernel kernel(shape);
        std::fill(previous.begin()+left,previous.begin()+right,0.);
        for(int y=top;y<bottom;y++){
            double yy=shape.y-y-.5, prior=0.;
            for(int x=left;x<right;x++){
                int i=y*w+x;
                const Field& p=field[i];
                double xx=x+.5-shape.x;
                double k=p.through<.0001?0.:p.through*kernel.at(c*xx+s*yy,-s*xx+c*yy);
                if(k>.00001){
                    double under[3],residual[3];
                    for(int j=0;j<3;j++){under[j]=k*p.under[j];residual[j]=p.delta[j];}
                    system.add(k,under,residual,k*(1-p.under_alpha),p.alpha_error,p.weight);
                }
                if(boundary_weight>0){
                    if(x>0&&(k>.0001||prior>.0001))boundary(system,p,field[i-1],k,prior,boundary_weight);
                    if(y>0&&(k>.0001||previous[x]>.0001))boundary(system,p,field[i-w],k,previous[x],boundary_weight);
                }
                prior=k;previous[x]=k;
            }
        }
        system.solve(shape);
    }
};
}
int main(int argc,char** argv){
    if(argc<4)return 2;
    int w=0,h=0;
    std::ifstream in(argv[1],std::ios::binary);
    in.read(reinterpret_cast<char*>(&w),4);in.read(reinterpret_cast<char*>(&h),4);
    if(w<1||h<1||static_cast<long long>(w)*h>1024*1024)return 3;
    std::vector<Field> field(w*h);
    in.read(reinterpret_cast<char*>(field.data()),field.size()*sizeof(Field));
    if(!in)return 4;
    std::mt19937 rng(static_cast<unsigned>(std::stoul(argv[2])));
    std::uniform_real_distribution<double> uniform(0,1);
    std::normal_distribution<double> normal(0,1);
    double edge=argc>=6?std::stod(argv[5]):.95;
    Search search(field,w,h,edge,argc>=7?std::stoi(argv[6]):0,argc>=9?std::stod(argv[8]):0.);
    const int allowed=argc>=8?std::stoi(argv[7]):15;
    std::vector<double> density;
    for(const auto& p:field){
        double e=.000018+2.2*p.alpha_error*p.alpha_error;
        for(double d:p.delta)e+=d*d;
        density.push_back(p.weight*std::pow(p.through,1.1)*std::pow(e,.82));
    }
    std::discrete_distribution<int> pick(density.begin(),density.end());
    std::vector<Shape> pool;
    constexpr size_t elite=18;
    auto remember=[&](Shape q){
        if(!(allowed&(1<<q.kind)))return;
        search.evaluate(q);
        if(q.gain>.00001&&(pool.size()<elite||q.gain>pool.back().gain)){
            pool.push_back(q);
            std::sort(pool.begin(),pool.end(),[](auto& a,auto& b){return a.gain>b.gain;});
            if(pool.size()>elite)pool.pop_back();
        }
    };
    if(argc>=5){
        std::ifstream file(argv[4]);Shape q;std::vector<Shape> bank;
        while(file>>q.kind>>q.x>>q.y>>q.hx>>q.hy>>q.angle>>q.soft)
            if(q.hx>.15&&q.hy>.15&&q.kind>=0&&q.kind<=3)bank.push_back(q);
        std::shuffle(bank.begin(),bank.end(),rng);
        for(size_t i=0;i<std::min<size_t>(1150,bank.size());i++)remember(bank[i]);
    }
    int trials=std::stoi(argv[3]);
    for(int i=0;i<trials;i++){
        int pos=pick(rng);
        double a=std::exp(std::log(.85)+uniform(rng)*std::log(std::max(2.,std::max(w,h)*.84)));
        double b=std::max(.54,a*std::exp(uniform(rng)<.5?-.3-3.8*uniform(rng):-2.1*uniform(rng)));
        remember({int(rng()%4),pos%w+uniform(rng),pos/w+uniform(rng),a,b,
                  uniform(rng)*6.283185,.19+.81*uniform(rng)});
    }
    if(pool.empty())return 5;
    Shape best=pool.front();
    for(Shape z:pool){
        for(int j=0;j<86;j++){
            Shape q=z;double amp=j<38?.40:(j<65?.18:.065);int choice=rng()%8;
            if(choice<=1||choice==7){
                q.x+=normal(rng)*std::max(1.,amp*std::max(q.hx*.6,q.hy));
                q.y+=normal(rng)*std::max(1.,amp*std::max(q.hy*.65,q.hx*.40));
            }
            if(choice==2||choice==7)q.hx=std::clamp(q.hx*std::exp(amp*normal(rng)),.34,3.*w);
            if(choice==3||choice==7)q.hy=std::clamp(q.hy*std::exp(amp*normal(rng)),.34,3.*h);
            if(choice==4||choice==7)q.angle+=amp*normal(rng)*(.15+.95*std::min(q.hx,q.hy)/std::max(q.hx,q.hy));
            if(choice==5){if(uniform(rng)<.7)q.kind=rng()%4;else q.angle+=3.14159265;}
            if(choice==6)q.soft=std::clamp(q.soft+amp*normal(rng),.045,1.);
            if(allowed&(1<<q.kind)) {
                search.evaluate(q);
                if(q.gain>z.gain)z=q;
            }
        }
        if(z.gain>best.gain)best=z;
    }
    std::cout.precision(12);
    std::cout<<best.kind<<" "<<best.x<<" "<<best.y<<" "<<best.hx<<" "<<best.hy<<" "<<best.angle<<" "<<best.soft;
    for(double x:best.color)std::cout<<" "<<x;
    std::cout<<" "<<best.gain<<"\n";
}
