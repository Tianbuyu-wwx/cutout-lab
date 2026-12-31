// Local page proposals, never object identities. Compare with both the last frame
// and the start of the hold so slow scrolling cannot accumulate unnoticed.
const RecordingSamples=(()=>{
  const width=192,height=108,step=250,limit=120000,maxItems=48,museumLimit=20*60000,museumItems=320;
  const pad=n=>String(n).padStart(2,'0');
  const clock=ms=>pad(Math.floor(ms/3600000))+':'+pad(Math.floor(ms/60000)%60)+':'+
    pad(Math.floor(ms/1000)%60)+'.'+String(Math.floor(ms)%1000).padStart(3,'0');
  function times(start,end,duration,museum=false){
    if(![start,end,duration].every(Number.isSafeInteger)||start<0||end>duration||end<=start)
      throw Error('请在录屏内选择有效的起止时间。');
    if(museum&&end-start>museumLimit)throw Error('图鉴连续分析最多 20 分钟，请缩小范围。');
    if(!museum&&end-start>limit)throw Error('每次最多分析 2 分钟，请缩小范围。');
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
  // Optional 16:9 museum layout. Detect text strokes below the tabs. A hovered
  // tab may also be bright, while the records and locked views lack this text.
  function museumPage(s){
    const a=s.rgba;
    function edges(x0,y0,x1,y1){
      let count=0;
      for(let y=y0;y<y1;y++)for(let x=x0;x<x1;x++){
        const i=(y*width+x)*4;
        if(Math.max(Math.abs(a[i+1]-a[i-3]),Math.abs(a[i+1]-a[i+1-width*4]))>18)count++;
      }
      return count;
    }
    function lit(x0){
      let count=0;
      for(let y=76;y<81;y++)for(let x=x0;x<x0+21;x++)
        if(a[(y*width+x)*4+1]>205)count++;
      return count>=50;
    }
    if(!s.usable||edges(12,9,51,14)<15||edges(12,95,47,102)<24)return '';
    const latin=edges(12,91,45,95);
    if(latin>=20&&lit(57))return '科普';
    if(latin<16&&lit(12))return '基础';
    return '';
  }
  // A side notification can coincide with a banner over the moving model.
  // Look for a block in the normally smooth gutter, clear of the close and
  // navigation buttons. Never try to read a notification or an account name.
  function obstructed(s){
    const a=s.rgba;
    let count=0;
    for(let x=177;x<188;x++){
      const top=(13*width+x)*4;
      for(let y=18;y<46;y++){
        const i=(y*width+x)*4;
        if(Math.max(Math.abs(a[i]-a[top]),Math.abs(a[i+1]-a[top+1]),
                    Math.abs(a[i+2]-a[top+2]))>52&&++count>34)return true;
      }
    }
    return false;
  }
  // Display-only groups. Anchor the entire run to its first title and number.
  // Tabs and scrolled text stay as distinct source pages, even within a group.
  function sameHeading(a,b){
    let changed=0;
    for(let y=3;y<22;y++)for(let x=12;x<62;x++){
      if(delta(a.rgba,b.rgba,(y*width+x)*4)>27&&++changed>5)return false;
    }
    return true;
  }
  function groupPages(items){
    const result=[];
    for(const item of items){
      const last=result.at(-1),page=item.sample.page;
      if(!page||!last?.first.page||item.ms-last.end>12000||
         !sameHeading(last.first,item.sample)||!sameHeading(last.last,item.sample)){
        result.push({first:item.sample,items:[],tabs:new Set()});
      }
      const group=result.at(-1);
      group.items.push(item);
      group.last=item.sample;group.end=item.ms;
      if(page&&!item.warning&&!item.excluded)group.tabs.add(page);
    }
    for(const group of result){
      group.warning=group.items.find(x=>x.warning);
      group.missing=group.first.page?['基础','科普'].filter(k=>!group.tabs.has(k)):[];
    }
    return result;
  }
  // Edges on the static text matter more than animation or the cursor.
  function textFocus(s){
    const pixels=s.rgba;
    let total=0;
    for(const [x0,y0,x1,y1] of [[12,3,62,22],[12,83,180,103]]){
      for(let y=y0;y<y1;y++)for(let x=x0;x<x1;x++){
        const i=(y*width+x)*4+1;
        const d=Math.max(Math.abs(pixels[i]-pixels[i-4]),Math.abs(pixels[i]-pixels[i-4*width]));
        if(d>16)total+=Math.min(d,120)**2;
      }
    }
    return total;
  }
  function samePage(a,b){
    if(!a.page||a.page!==b.page)return false;
    // Only ignore motion in the model and controls. Preserve title, size,
    // rare glyphs, table changes and scrolling text as page boundaries.
    if(!sameHeading(a,b))return false;
    let changed=0;
    for(let y=83;y<103;y++)for(let x=12;x<180;x++)
      if(delta(a.rgba,b.rgba,(y*width+x)*4)>27&&++changed>12)return false;
    return true;
  }
  class Holds{
    constructor(museum=false){
      this.museum=museum;this.cap=museum?museumItems:maxItems;
      this.compare=museum?samePage:same;
      this.pages=[];this.skipped=[];this.brief=[];this.blockedUntil=-1;this.active=null;this.last=-1;this.truncated=false;}
    add(s){
      if(!Number.isSafeInteger(s.ms)||s.ms<0||s.ms<=this.last)
        throw Error('无法确认画面时间顺序，请手动选帧。');
      const gap=s.ms-this.last;
      this.last=s.ms;
      if(this.museum){
        s.page=museumPage(s);
        // A centred banner can animate out later than the side panel.
        if(obstructed(s))this.blockedUntil=s.ms+750;
        s.obstructed=s.ms<=this.blockedUntil;
      }
      const usable=this.museum?!!s.page:s.usable;
      let a=this.active;
      if(a&&(!usable||gap>step*1.5||!this.compare(a.first,s)||!this.compare(a.last,s))){
        this.finish();a=null;
      }
      if(!usable)return;
      if(!a){this.active={first:s,last:s,count:1,best:null};return;}
      // Ignore the endpoints adjoining transitions. Prefer sharp interior samples.
      if(a.count>=2){
        // A banner can linger a frame after a notification disappears.
        const risk=this.museum?(a.last.obstructed?2:a.previousBlocked||s.obstructed?1:0):0;
        if(this.museum&&!risk){
          const candidate={sample:a.last,score:textFocus(a.last)};
          // Keep two clean interior candidates. No full-resolution video buffers.
          if(!a.sharp||candidate.score>a.sharp.score){a.second=a.sharp;a.sharp=candidate;}
          else if(!a.second||candidate.score>a.second.score)a.second=candidate;
        }
        if(!a.best||risk<a.risk||(risk===a.risk&&a.last.focus>a.best.focus)){
          a.best=a.last;a.risk=risk;
        }
      }
      a.previousBlocked=a.last.obstructed;
      a.count++;a.last=s;
    }
    async checkBrief(read){
      const accepted=new Set(),proposals=[];
      // Existing education stops retain priority if the list is almost full.
      const priority=[...this.brief].sort((a,b)=>Number(a[3])-Number(b[3]));
      for(const [from,to,recent,basic] of priority){
        if(this.pages.length+proposals.length>=this.cap){this.truncated=true;break;}
        const sample=await read(Math.floor((from+to)/2));
        sample.page=museumPage(sample);
        if(sample.page!==(basic?'基础':'科普'))continue;
        const left=await read(from),right=await read(to);
        left.page=museumPage(left);right.page=museumPage(right);
        if(!samePage(left,right)||!samePage(left,sample)||!samePage(right,sample))continue;
        const warning=recent||[left,sample,right].some(obstructed);
        proposals.push({sample,from,to,brief:true,warning});
        accepted.add(from);accepted.add(to);
      }
      this.pages.push(...proposals);
      this.brief=[];
      this.skipped=this.skipped.filter(ms=>!accepted.has(ms));
      this.pages.sort((a,b)=>a.sample.ms-b.sample.ms);
    }
    finish(){
      const a=this.active;
      this.active=null;
      if(!a)return;
      if(!a.best||a.last.ms-a.first.ms<step*2){
        // Only keep timestamps. A skipped run may contain rapid flips as well as scrolling.
        // A short stop after scrolling can contain the only readable last line.
        // Remember times only. Never nominate a page based on two frames alone.
        if(this.museum&&a.count===2){
          const basic=a.first.page==='基础';
          // Reserve the original education budget even in a fast run of basic tabs.
          if(this.brief.filter(pair=>pair[3]===basic).length<64)
            this.brief.push([a.first.ms,a.last.ms,a.first.obstructed||a.last.obstructed,basic]);
        }
        this.skipped.push(a.first.ms);
        if(a.count>1)this.skipped.push(a.last.ms);
        return;
      }
      if(this.pages.length>=this.cap){this.truncated=true;return;}
      const sample=a.sharp&&a.sharp.score>1.12*textFocus(a.best)?a.sharp.sample:a.best;
      const other=sample===a.sharp?.sample?a.second:a.sharp;
      this.pages.push({sample,from:a.first.ms,to:a.last.ms,warning:a.risk>0,
        alternative:other?.sample.ms,improved:sample!==a.best});
    }
  }
  // A pause records no video pixels. Only the retained samples need decoding
  // again (at most one per finished hold and five for the current hold).
  async function checkpoint(job,digest){
    const h=job.groups;
    const pages=[];
    for(const p of h.pages){
      pages.push({from:p.from,to:p.to,ms:p.sample.ms,warning:p.warning,alternative:p.alternative,
        brief:!!p.brief,improved:!!p.improved,hash:await digest(p.sample.rgba)});
    }
    let active=null;
    const a=h.active;
    if(a){
      const points=[...new Set([a.first,a.last,a.best,a.sharp?.sample,a.second?.sample].filter(Boolean))];
      const refs=[];
      for(const x of points.sort((x,y)=>x.ms-y.ms))
        refs.push({ms:x.ms,obstructed:!!x.obstructed,hash:await digest(x.rgba)});
      active={refs,best:a.best?.ms,sharp:a.sharp?.sample.ms,second:a.second?.sample.ms,
        risk:a.risk,previousBlocked:!!a.previousBlocked};
    }
    return {museum:h.museum,offset:job.offset,truncated:h.truncated,blockedUntil:h.blockedUntil,
      skipped:[...h.skipped],brief:h.brief.map(b=>[...b]),pages,active};
  }
  function checkScan(state){
    const need=ok=>{if(!ok)throw Error('暂停位置无效，请核对选区和进度文件。');};
    const s=state.scan;
    const bool=x=>typeof x==='boolean';
    const hash=x=>typeof x==='string'&&/^[a-f0-9]{64}$/.test(x);
    need(s&&bool(s.museum)&&bool(s.truncated)&&hash(state.seal));
    const ticks=times(state.start,state.end,state.duration,s.museum);
    need(Number.isInteger(s.offset)&&s.offset>=1&&s.offset<=ticks.length);
    const last=ticks[s.offset-1],first=ticks[0];
    const tick=n=>Number.isInteger(n)&&n>=first&&n<=last&&(n-first)%step===0;
    need(s.blockedUntil===-1||(s.museum&&tick(s.blockedUntil-750)));
    const cap=s.museum?museumItems:maxItems;
    need(Array.isArray(s.pages)&&s.pages.length<=cap&&Array.isArray(s.skipped)&&s.skipped.length<=s.offset);
    let end=-1;
    const used=new Set();
    for(const p of s.pages){
      need(p&&tick(p.from)&&tick(p.to)&&end<p.from&&p.from<p.ms&&p.ms<p.to&&hash(p.hash)&&
        bool(p.warning)&&bool(p.brief)&&bool(p.improved));
      if(p.brief)need(s.museum&&p.to-p.from===step&&p.ms===p.from+step/2&&p.alternative===undefined);
      else need(tick(p.ms));
      if(p.alternative!==undefined)need(s.museum&&!p.warning&&tick(p.alternative)&&
        p.alternative>p.from&&p.alternative<p.to&&p.alternative!==p.ms);
      for(let ms=p.from;ms<=p.to;ms+=step)used.add(ms);
      end=p.to;
    }
    let prev=-1;
    for(const ms of s.skipped){
      need(tick(ms)&&ms>prev&&!used.has(ms));
      prev=ms;
    }
    need(Array.isArray(s.brief)&&s.brief.length<=(s.museum?128:0));
    const skipped=new Set(s.skipped);
    let edge=-1;
    for(const pair of s.brief){
      need(Array.isArray(pair)&&pair.length===4&&pair[0]>edge&&pair[1]===pair[0]+step&&
        skipped.has(pair[0])&&skipped.has(pair[1])&&bool(pair[2])&&bool(pair[3]));
      edge=pair[1];
    }
    const a=s.active;
    if(a!==null){
      need(a&&Array.isArray(a.refs)&&a.refs.length>=1&&a.refs.length<=5&&bool(a.previousBlocked));
      const refs=new Set();
      let pos=Math.max(prev,end);
      for(const r of a.refs){
        need(r&&tick(r.ms)&&r.ms>pos&&hash(r.hash)&&bool(r.obstructed));
        pos=r.ms;refs.add(pos);
      }
      need(pos===last);
      const start=a.refs[0].ms;
      const interior=ms=>refs.has(ms)&&ms>start&&ms<last;
      if(last-start>=2*step)need(interior(a.best)&&[0,1,2].includes(a.risk));
      else need(a.best===undefined&&a.risk===undefined);
      if(a.sharp!==undefined)need(s.museum&&interior(a.sharp)&&a.risk===0);
      if(a.second!==undefined)need(a.sharp!==undefined&&interior(a.second)&&a.sharp!==a.second);
    }
    return ticks;
  }
  async function reopen(state,read,digest,verify){
    const ticks=checkScan(state),s=state.scan;
    const h=new Holds(s.museum);
    h.truncated=s.truncated;h.blockedUntil=s.blockedUntil;h.last=ticks[s.offset-1];
    h.skipped=s.skipped.slice();h.brief=s.brief.map(pair=>pair.slice());
    async function sample(ref){
      const x=await read(ref.ms);
      if(x.ms!==ref.ms||await digest(x.rgba)!==ref.hash)
        throw Error(clock(ref.ms)+' 暂停画面已变化，未恢复。');
      if(h.museum){
        x.page=museumPage(x);
        x.obstructed=!!ref.obstructed||obstructed(x);
      }
      if(h.museum?!x.page:!x.usable)throw Error('无法核实暂停时的画面，未恢复。');
      return x;
    }
    const verified=new Map();
    for(const p of s.pages){
      const x=await sample(p);
      const entry={sample:x,from:p.from,to:p.to,warning:p.warning||!!x.obstructed,
        alternative:p.alternative,brief:p.brief,improved:p.improved};
      h.pages.push(entry);
      if(verify)verified.set(x.ms,await verify(entry));
    }
    const a=s.active;
    if(a){
      const refs=new Map();
      for(const r of a.refs)refs.set(r.ms,await sample(r));
      const first=refs.get(a.refs[0].ms),last=refs.get(h.last);
      const ranked=ms=>ms===undefined?undefined:{sample:refs.get(ms),score:textFocus(refs.get(ms))};
      h.active={first,last,count:(h.last-first.ms)/step+1,best:refs.get(a.best)||null,risk:a.risk,
        sharp:ranked(a.sharp),second:ranked(a.second),previousBlocked:a.previousBlocked};
    }
    return {groups:h,offset:s.offset,total:ticks.length,verified};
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
  function validateState(data,duration,size){
    const invalid=()=>{throw Error('选帧进度无效或录屏不匹配，未恢复。');};
    const bool=x=>typeof x==='boolean';
    const digest=x=>typeof x==='string'&&/^[a-f0-9]{64}$/.test(x);
    if(!data||![1,2].includes(data.version)||data.duration!==duration||data.size!==size||!bool(data.grouped)||
       !digest(data.source)||!Number.isSafeInteger(data.start)||!Number.isSafeInteger(data.end)||
       data.start<0||data.start>=data.end||data.end>duration||!Array.isArray(data.frames)||
       (!data.frames.length&&data.version===1)||data.frames.length>museumItems||
       !Array.isArray(data.skipped)||data.skipped.length>museumLimit/step)invalid();
    if(data.version===2)checkScan(data);
    else if(data.scan!==undefined||data.seal!==undefined)invalid();
    const inside=ms=>Number.isSafeInteger(ms)&&data.start<=ms&&ms<data.end;
    let last=-1;
    for(const ms of data.skipped){
      if(!inside(ms)||ms<=last)invalid();
      last=ms;
    }
    last=-1;
    for(const x of data.frames){
      if(!x||!inside(x.ms)||x.ms<=last||!digest(x.digest)||
         !Number.isSafeInteger(x.from)||!Number.isSafeInteger(x.to)||
         x.from<0||x.from>x.ms||x.to<x.ms||x.to>=duration||
         ![x.manual,x.warning,x.selected,x.excluded,x.brief].every(bool)||
         x.selected&&(x.excluded||x.warning))invalid();
      if(x.alternative!==undefined){
        if(!inside(x.alternative)||!bool(x.swapped)||!data.grouped||x.warning||x.manual||
           x.alternative<=x.from||x.alternative>=x.to||x.ms===x.alternative)invalid();
      }else if(x.swapped!==undefined)invalid();
      last=x.ms;
    }
  }
  const groupSize=16,maxBytes=96*1024*1024;
  // Caller confirms each write before requesting more frames. Ordinary mode
  // still validates the whole selection before yielding its single request.
  async function* batches(picks,grouped,encode){
    let files=[],size=0;
    for(const [index,item] of picks.entries()){
      const file=await encode(item,index);
      if(file.size>maxBytes)throw Error('单张 PNG 超过 96 MiB，请减小录屏分辨率。');
      if(size+file.size>maxBytes){
        if(!grouped)throw Error('所选帧合计超过 96 MiB，请减少勾选数量，分批导入。');
        yield files;
        files=[];size=0;
      }
      files.push(file);size+=file.size;
      if(grouped&&files.length===groupSize){
        yield files;
        files=[];size=0;
      }
    }
    if(files.length)yield files;
  }
  return {width,height,step,limit,maxItems,museumLimit,museumItems,museumPage,samePage,sameHeading,groupPages,textFocus,obstructed,clock,times,describe,same,gaps,Holds,
    groupSize,maxBytes,batches,validateState,checkpoint,reopen};
})();
if(typeof module!=='undefined')module.exports=RecordingSamples;
