// Local page proposals, never object identities. Compare with both the last frame
// and the start of the hold so slow scrolling cannot accumulate unnoticed.
const RecordingSamples=(()=>{
  const width=192,height=108,step=250,limit=120000,maxItems=48;
  const pad=n=>String(n).padStart(2,'0');
  const clock=ms=>pad(Math.floor(ms/3600000))+':'+pad(Math.floor(ms/60000)%60)+':'+
    pad(Math.floor(ms/1000)%60)+'.'+String(Math.floor(ms)%1000).padStart(3,'0');
  function times(start,end,duration){
    if(![start,end,duration].every(Number.isSafeInteger)||start<0||end>duration||end<=start)
      throw Error('请在录屏内选择有效的起止时间。');
    if(end-start>limit)throw Error('每次最多分析 2 分钟，请缩小范围。');
    if(end-start<step*3)throw Error('这段时间较短，请直接保留当前帧。');
    // Half-open interval. Avoid seeking into the next page at the end.
    const points=[];
    for(let ms=start;ms+step<=end;ms+=step)points.push(ms+Math.floor(step/2));
    return points;
  }
  function describe(rgba,ms){
    if(rgba.length!==4*width*height)throw Error('画面尺寸异常，请手动选帧。');
    const grey=new Uint8Array(width*height);
    let edges=0,focus=0;
    for(let i=0,k=0;i<grey.length;i++,k+=4){
      const value=grey[i]=(rgba[k]*77+rgba[k+1]*150+rgba[k+2]*29)>>8;
      if(i<width||i%width===0)continue;
      const delta=Math.max(Math.abs(value-grey[i-1]),Math.abs(value-grey[i-width]));
      if(delta>16){edges++;focus+=Math.min(120,delta);}
    }
    return {rgba,ms,focus,usable:edges>75};
  }
  function delta(a,b,i){
    return Math.max(Math.abs(a[i]-b[i]),Math.abs(a[i+1]-b[i+1]),Math.abs(a[i+2]-b[i+2]));
  }
  function same(a,b){
    const cells=new Uint16Array(12*9);
    let total=0,changed=0;
    // A small change in a title or tab matters even on an otherwise identical page.
    for(let y=0,i=0;y<height;y++)for(let x=0;x<width;x++,i+=4){
      const d=delta(a.rgba,b.rgba,i);
      total+=d;
      // A small solid mark can change a level or a count even across tile boundaries.
      // Require spatial support to ignore isolated compression speckles.
      if(d>64&&x&&y&&delta(a.rgba,b.rgba,i-4)>64&&delta(a.rgba,b.rgba,i-4*width)>64&&
         delta(a.rgba,b.rgba,i-4*width-4)>64)return false;
      if(d>23){
        changed++;
        if(++cells[Math.floor(y/12)*12+(x>>4)]>22||changed>180)return false;
      }
    }
    return total<width*height*4;
  }
  class Holds{
    constructor(){this.pages=[];this.skipped=[];this.active=null;this.last=-1;this.truncated=false;}
    add(s){
      if(!Number.isSafeInteger(s.ms)||s.ms<0||s.ms<=this.last)
        throw Error('无法确认画面时间顺序，请手动选帧。');
      const gap=s.ms-this.last;
      this.last=s.ms;
      let a=this.active;
      if(a&&(!s.usable||gap>step*1.5||!same(a.first,s)||!same(a.last,s))){
        this.finish();a=null;
      }
      if(!s.usable)return;
      if(!a){this.active={first:s,last:s,count:1,best:null};return;}
      // Ignore the endpoints adjoining transitions. Prefer sharp interior samples.
      if(a.count>=2&&(!a.best||a.last.focus>a.best.focus))a.best=a.last;
      a.count++;a.last=s;
    }
    finish(){
      const a=this.active;
      this.active=null;
      if(!a)return;
      if(!a.best||a.last.ms-a.first.ms<step*2){
        // Only keep timestamps. A skipped run may contain rapid flips as well as scrolling.
        this.skipped.push(a.first.ms);
        if(a.count>1)this.skipped.push(a.last.ms);
        return;
      }
      if(this.pages.length>=maxItems){this.truncated=true;return;}
      this.pages.push({sample:a.best,from:a.first.ms,to:a.last.ms});
    }
  }
  function gaps(stamps){
    const blocks=[];
    for(const ms of stamps){
      const tail=blocks.at(-1);
      if(tail&&ms===tail.to+step&&ms-tail.from<2000)tail.to=ms;
      else blocks.push({from:ms,to:ms});
    }
    return blocks;
  }
  return {width,height,step,limit,maxItems,clock,times,describe,same,gaps,Holds};
})();
if(typeof module!=='undefined')module.exports=RecordingSamples;
