'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const s=require('../gui/static/recording-samples.js');
function frame(ms,{title=0,dy=0,light=0,blank=false,noise=0}={}){
  const pixels=new Uint8ClampedArray(s.width*s.height*4);
  for(let y=0,i=0;y<s.height;y++)for(let x=0;x<s.width;x++,i+=4){
    const text=(x>12&&x<165&&(y+dy)%12<3&&y>38);
    const tab=(y>=9&&y<19&&x>12+title&&x<=24+title);
    const base=!blank&&(text||tab)?36:218;
    const v=base+light+(noise?((x*13+y*37+ms)%5)-2:0);
    pixels[i]=pixels[i+1]=pixels[i+2]=v;pixels[i+3]=255;
  }
  return s.describe(pixels,ms);
}
const collect=frames=>{const h=new s.Holds();frames.forEach(f=>h.add(f));h.finish();return h;};
test('sampling stays inside chosen time limits and never rounds up to another page',()=>{
  assert.deepEqual(s.times(505,1255,5000),[630,880,1130]);
  assert.equal(s.times(0,120000,120000).length,480);
  for(const args of [[-1,5000,5000],[3,4,5],[1000,999,5000],[0,121000,121000],[0,5001,5000],[0,900,NaN]])
    assert.throws(()=>s.times(...args));
  assert.equal(s.clock(3723012),'01:02:03.012');
});
test('two pages with a small tab change, blanks and rapid scroll rejected',()=>{
  const seq=[{blank:true},{dy:2},{dy:5},{},{noise:1},{},{title:23},{title:23},{title:23},{blank:true}];
  const run=collect(seq.map((x,i)=>frame(i*250,x)));
  assert.deepEqual(run.pages.map(p=>p.sample.ms),[1000,1750]);
});
test('skip a one frame obstruction, keep a later visit to the same page',()=>{
  const seq=[{},{},{},{title:60},{},{},{}];
  assert.deepEqual(collect(seq.map((x,i)=>frame(250*i,x))).pages.map(p=>p.sample.ms),[250,1250]);
});
test('no false stable hold on slow drift, timestamp gap or unordered frames',()=>{
  assert.equal(collect([0,1,2,3,4,5].map(i=>frame(250*i,{light:3*i}))).pages.length,0);
  assert.equal(collect([frame(0),frame(250),frame(2000),frame(2250)]).pages.length,0);
  assert.throws(()=>collect([frame(100),frame(100)]));
  assert.throws(()=>s.describe([],100));
});
test('prefer sharp interior and cap candidates with explicit overflow',()=>{
  const seq=[0,1,2,3,4].map(i=>frame(i*250));
  seq[0].focus=seq[4].focus=1e7;seq[2].focus+=100;
  assert.equal(collect(seq).pages[0].sample.ms,500);
  const h=new s.Holds();
  for(let i=0;i<3*(s.maxItems+1);i++)h.add(frame(i*250,{title:Math.floor(i/3)%2*26}));
  h.finish();assert.equal(h.pages.length,s.maxItems);assert.equal(h.truncated,true);
});
test('split a tiny badge across tile boundaries but tolerate isolated compression errors',()=>{
  const set=(f,x,y,v)=>f.rgba.fill(v,4*(y*s.width+x),4*(y*s.width+x)+3);
  const seq=Array.from({length:8},(_,i)=>frame(i*250,{noise:1}));
  for(const [i,f]of seq.entries()){
    set(f,90+i*2,21,4);
    if(i>=4)for(let y=23;y<26;y++)for(let x=31;x<34;x++)set(f,x,y,24);
  }
  assert.equal(s.same(seq[1],seq[2]),true);
  assert.equal(s.same(seq[3],seq[4]),false);
  assert.equal(collect(seq).pages.length,2);
});
test('offer skipped nonblank intervals without treating them as approved pages',()=>{
  const seq=[{},{},{},{dy:3},{dy:6},{blank:true},{title:23},{title:23},{blank:true}];
  const h=collect(seq.map((x,i)=>frame(250*i,x)));
  assert.equal(h.pages.length,1);
  assert.deepEqual(s.gaps(h.skipped),[{from:750,to:1000},{from:1500,to:1750}]);
  assert.deepEqual(s.gaps(h.skipped.filter(ms=>ms<900)),[{from:750,to:750}]);
  assert.deepEqual(s.gaps(Array.from({length:10},(_,i)=>125+i*250)),
                   [{from:125,to:1875},{from:2125,to:2375}]);
});

function museum(ms,{tab='basic',title=0,move=0,shift=0,hover=false}={}){
  const rgba=new Uint8ClampedArray(s.width*s.height*4).fill(255);
  for(let y=0,i=0;y<s.height;y++)for(let x=0;x<s.width;x++,i+=4){
    const bright=y>=76&&y<81&&(tab==='basic'&&x>=12&&x<33||
      (tab==='edu'||tab==='locked'||hover)&&x>=57&&x<78||tab==='records'&&x>=34&&x<55);
    const text=y>=9&&y<14&&x>=12+title&&x<37+title&&x%2===0||
      (tab==='basic'||tab==='edu')&&y>=(tab==='edu'?91:96)&&y<=101&&(y+shift)%3===0&&x>=12&&x<85;
    const fish=x>50+move&&x<100+move&&y>22&&y<70;
    rgba.fill(text||fish?32:bright?245:165,i,i+3);
  }
  return s.describe(rgba,ms);
}
function scanMuseum(cases){
  const h=new s.Holds(true);
  cases.forEach((props,i)=>h.add(museum(i*250,{...props,move:i%3*7})));
  h.finish();return h;
}
test('museum opt-in distinguishes tabs while the subject moves, with a second tab lit',()=>{
  const holds=scanMuseum([{}, {hover:true}, {}, ...Array(3).fill({tab:'records',hover:true}),
    ...Array(3).fill({tab:'locked'}),...Array(3).fill({tab:'edu'}),...Array(3).fill({tab:'edu',title:6})]);
  assert.deepEqual(holds.pages.map(p=>[p.sample.page,p.sample.ms]),[['基础',250],['科普',2500],['科普',3250]]);
  assert.equal(s.same(museum(0),museum(250,{move:7})),false);
  assert.equal(s.museumPage(frame(0,{blank:true})), '');
});
test('museum mode splits scrolling text and never takes a two-sample stop',()=>{
  const seq=[0,0,0,1,2,0,0,1,1,1].map(shift=>({tab:'edu',shift}));
  assert.deepEqual(scanMuseum(seq).pages.map(p=>p.sample.ms),[250,2000]);
});
test('long museum scans keep half-open bounds, hold continuity, and a hard cap',()=>{
  assert.throws(()=>s.times(0,s.museumLimit+1,s.museumLimit+1,true));
  assert.equal(s.times(0,s.museumLimit,s.museumLimit,true).at(-1),s.museumLimit-125);
  assert.throws(()=>s.times(0,s.limit+1,s.museumLimit));
  const h=new s.Holds(true);
  for(const ms of [119625,119875,120125,120375])h.add(museum(ms));
  h.finish();
  assert.equal(h.pages.length,1);
  const full=scanMuseum(Array.from({length:3*(s.museumItems+1)},(_,i)=>({title:6*(Math.floor(i/3)%2)})));
  assert.equal(full.pages.length,s.museumItems);
  assert.ok(full.truncated);
});

test('brief education holds need a matching midpoint and both readable endpoints',async()=>{
  const pair=[{tab:'edu'},{tab:'edu'}];
  const h=scanMuseum([...pair,{}, {}, ...pair]);
  assert.deepEqual(h.brief,[[0,250,false,false],[500,750,false,true],[1000,1250,false,false]]);
  await h.checkBrief(async ms=>museum(ms,{tab:'edu',shift:ms===125?1:0}));
  assert.deepEqual(h.pages.map(p=>[p.sample.ms,p.brief]),[[1125,true]]);
  assert.deepEqual(h.skipped,[0,250,500,750]);
  const blocked=scanMuseum(pair);
  await blocked.checkBrief(async ms=>museum(ms,{tab:ms===250?'locked':'edu'}));
  assert.deepEqual(blocked.pages,[]);
  const cancelled=scanMuseum(pair);
  await assert.rejects(cancelled.checkBrief(async()=>{throw Error('cancelled');}),/cancelled/);
  assert.deepEqual(cancelled.pages,[]);
});

test('museum avoids notifications and their edges, or leaves the whole stop for manual review',()=>{
  function run(blocked){
    const h=new s.Holds(true);
    blocked.forEach((warn,i)=>{
      const f=museum(i*250);
      if(warn){
        for(let y=24;y<37;y++)for(let x=178;x<188;x++)f.rgba.fill(0,(y*s.width+x)*4,(y*s.width+x)*4+3);
        f.focus=1e8;
      }
      h.add(f);
    });
    h.finish();
    return h.pages[0];
  }
  assert.equal(run([true,false,false,false,false]).warning,true);
  const clean=run([false,true,true,false,false,false,false,false,false,true]);
  assert.equal(clean.sample.ms,1750);
  assert.equal(clean.warning,false);
  assert.equal(run([false,false,true,false,false]).warning,true);
  assert.equal(run([true,true,true]).warning,true);
});

async function collectRequests(sizes,grouped=true,requests=[]){
  for await(const batch of s.batches(sizes,grouped,async(size,index)=>({size,index}))){
    requests.push(batch);
  }
  return requests;
}

test('selected frames retain order and wait for each batch to be acknowledged',async()=>{
  const encoded=[];
  const iterator=s.batches(Array.from({length:33},(_,i)=>i),true,async i=>{
    encoded.push(i);
    return {size:1,i};
  });
  const first=await iterator.next();
  assert.equal(first.value.length,16);
  assert.deepEqual(first.value.map(x=>x.i),encoded);
  await iterator.return();
  assert.equal(encoded.length,16);
  const all=await collectRequests(Array(223).fill(1));
  assert.deepEqual(all.map(x=>x.length),[...Array(13).fill(16),15]);
  assert.deepEqual(all.flat().map(x=>x.index),Array.from({length:223},(_,i)=>i));
});

test('museum batches respect both limits and keep the first frame after a byte split',async()=>{
  const cap=96*1024*1024;
  const sizes=[cap-1,1,1,cap,3,cap-3,4];
  const groups=await collectRequests(sizes);
  assert.deepEqual(groups.map(g=>g.map(f=>f.size)),[[cap-1,1],[1],[cap],[3,cap-3],[4]]);
  assert.deepEqual(await collectRequests([]),[]);
  await assert.rejects(collectRequests([cap+1]),/单张/);
});

test('ordinary selection and failed frames never yield an unchecked partial group',async()=>{
  const requests=[];
  await assert.rejects(collectRequests([1,s.maxBytes],false,requests),/分批/);
  assert.deepEqual(requests,[]);
  assert.equal((await collectRequests(Array(48).fill(1),false)).length,1);
  const failed=s.batches(Array(20).fill(1),true,async(size,i)=>{
    if(i===18)throw Error('frame changed');
    return {size};
  });
  assert.equal((await failed.next()).value.length,16);
  await assert.rejects(failed.next(),/frame changed/);
  assert.equal((await failed.next()).done,true);
});

// Compare whole headings even when the player hovers a different tab.
function candidate(ms,props={},extra={}){
  const sample=museum(ms,props);
  sample.page=s.museumPage(sample);
  return {ms,sample,...extra};
}
test('group adjacent views only, preserve scrolls and do not bridge a return or a long pause',()=>{
  const entries=[candidate(0),candidate(1000,{tab:'edu',move:9}),candidate(2000,{tab:'edu',shift:2}),
    candidate(2700,{title:2}),candidate(3500),candidate(15501),candidate(16100,{tab:'locked'}),candidate(17400)];
  const groups=s.groupPages(entries);
  assert.deepEqual(groups.map(g=>g.items.length),[3,1,1,1,1,1]);
  assert.deepEqual(groups[0].missing,[]);
  assert.deepEqual(groups[1].missing,['科普']);
  assert.deepEqual(groups[4].missing,[]);
  assert.deepEqual(groups.flatMap(g=>g.items),entries);
  assert.deepEqual(s.groupPages([]),[]);
});
test('same illustration or name with a different number splits, skipped tabs cannot fill a gap',()=>{
  const a=candidate(10),b=candidate(1000),c=candidate(1200,{tab:'edu'},{warning:true});
  for(let x=38;x<46;x++)b.sample.rgba.fill(0,(5*s.width+x)*4,(5*s.width+x)*4+3);
  assert.equal(s.groupPages([a,b]).length,2);
  const g=s.groupPages([a,c])[0];
  assert.equal(g.warning,c);
  assert.deepEqual(g.missing,['科普']);
  a.excluded=true;
  assert.deepEqual(s.groupPages([a,c])[0].missing,['基础','科普']);
});
test('keep crisp text over a high global focus and offer a safe alternate within the same hold',()=>{
  const h=new s.Holds(true);
  for(let j=0;j<5;j++){
    const f=museum(j*250);
    if(j!==2){
      for(let i=0;i<f.rgba.length;i+=4)if(f.rgba[i]===32)f.rgba.fill(55,i,i+3);
      f.focus=1e8;
    }
    h.add(f);
  }
  h.finish();
  const [entry]=h.pages;
  assert.equal(entry.sample.ms,500);
  assert.ok(entry.improved);
  assert.equal(entry.alternative,250);
  assert.equal(scanMuseum([{}, {}, {}]).pages[0].alternative,undefined);
});

test('check brief holds transactionally so a paused verification never duplicates an earlier page',async()=>{
  const pair=[{tab:'edu'},{tab:'edu'}];
  const h=scanMuseum([...pair,{}, {}, ...pair]);
  await assert.rejects(h.checkBrief(async ms=>{
    if(ms>500)throw Error('interrupted');
    return museum(ms,{tab:'edu'});
  }),/interrupted/);
  assert.deepEqual(h.pages,[]);
  await h.checkBrief(async ms=>museum(ms,{tab:'edu'}));
  assert.deepEqual(h.pages.map(p=>p.sample.ms),[125,1125]);
});
test('progress is bounded and refuses unordered, invalid, obstructed or out of range choices',()=>{
  const digest='7'.repeat(64);
  const frame={ms:1000,from:750,to:1500,selected:true,manual:false,warning:false,brief:false,excluded:false,digest};
  const st={version:1,grouped:true,duration:3000,size:97,source:digest,start:250,end:2000,skipped:[260,510],frames:[frame]};
  const check=o=>s.validateState({...st,...o},3000,97);
  check({});
  check({frames:[{...frame,alternative:1250,swapped:false}]});
  for(const value of [null,false,5,{},[],{...st,size:98},{...st,source:'x'}])
    assert.throws(()=>s.validateState(value,3000,97));
  for(const o of [{end:3001},{skipped:[700,620]},{skipped:[0]},{duration:2010},{grouped:1},
                   {frames:Array(321).fill(frame)},{frames:[frame,frame]},{frames:[]}])
    assert.throws(()=>check(o));
  for(const o of [{warning:true},{excluded:true},{selected:'true'},{ms:2000},{digest:'x'},{ms:200},
                   {alternative:750,swapped:false},{alternative:1200,swapped:4},{swapped:true}])
    assert.throws(()=>check({frames:[{...frame,...o}]}));
});

test('a short basic page requires agreement of title, tab, body and midpoint, notifications stay blocked',async()=>{
  const brief=()=>scanMuseum([{},{}]);
  const ok=brief();
  await ok.checkBrief(async ms=>museum(ms,{move:ms%19}));
  assert.deepEqual(ok.pages.map(p=>[p.sample.page,p.sample.ms,p.warning]),[['基础',125,false]]);
  assert.deepEqual(ok.skipped,[]);
  for(const change of [{title:7},{tab:'edu'},{shift:2},{tab:'locked'}]){
    const h=brief();
    await h.checkBrief(async ms=>museum(ms,ms===125?change:{}));
    assert.deepEqual(h.pages,[]);assert.deepEqual(h.skipped,[0,250]);
  }
  const blocked=brief();
  await blocked.checkBrief(async ms=>{
    const x=museum(ms);
    if(ms===125)cover(x);
    return x;
  });
  assert.equal(blocked.pages[0].warning,true);
  const full=scanMuseum([...Array.from({length:132},(_,i)=>({title:Math.floor(i/2)%2*6})),{tab:'edu'},{tab:'edu'}]);
  assert.equal(full.brief.length,65);
  assert.equal(full.brief.at(-1)[3],false);
});

function cover(x){
  for(let y=24;y<37;y++)for(let i=178;i<188;i++)x.rgba.fill(0,(y*s.width+i)*4,(y*s.width+i)*4+3);
  return x;
}
const digest=async bytes=>require('node:crypto').createHash('sha256').update(bytes).digest('hex');
function snapshot(scan,end){
  return {version:2,duration:end,start:0,end,size:40,source:'1'.repeat(64),seal:'2'.repeat(64),
    frames:[],skipped:[],grouped:false,scan:JSON.parse(JSON.stringify(scan))};
}
test('reopen at every stop, including transitions, ongoing holds, cooldown and short-page checks',async()=>{
  const length=28,end=length*s.step;
  for(const grouped of [false,true]){
    const ticks=s.times(0,end,end,grouped);
    const read=ms=>{
      const i=Math.floor(ms/s.step);
      if(!grouped)return frame(ms,i===8?{blank:true}:{title:Math.floor(i/5)*5,noise:1});
      const tab=i<2||i>=12&&i<15?'edu':i===6?'records':'basic';
      const x=museum(ms,{move:i%4*6,title:i<12?0:i<17?7:13,tab});
      return i===3||i===15?cover(x):x;
    };
    const complete=async h=>{
      for(const ms of ticks)if(ms>h.last)h.add(read(ms));
      h.finish();
      await h.checkBrief(read);
      return JSON.parse(JSON.stringify(await s.checkpoint({groups:h,offset:length},digest)));
    };
    const baseline=await complete(new s.Holds(grouped));
    const h=new s.Holds(grouped);
    for(const [i,ms] of ticks.entries()){
      h.add(read(ms));
      const st=snapshot(await s.checkpoint({groups:h,offset:i+1},digest),end);
      s.validateState(st,end,40);
      assert.doesNotMatch(JSON.stringify(st),/rgba|blob:|data:image|thumbnail|科普|基础/);
      let reads=0;
      const obj=await s.reopen(st,m=>{reads++;return read(m)},digest);
      assert.equal(obj.offset,i+1);assert.equal(obj.total,length);
      assert.ok(reads<=h.pages.length+5);
      assert.deepEqual(await complete(obj.groups),baseline);
    }
    for(const ready of [false,true]){
      h.finish();
      if(ready)await h.checkBrief(read);
      const st=snapshot(await s.checkpoint({groups:h,offset:length},digest),end);
      const obj=await s.reopen(st,read,digest);
      assert.deepEqual(await complete(obj.groups),baseline);
    }
  }
});
test('reject corrupted or out of range scan progress before decoding or queueing',async()=>{
  const h=new s.Holds(true);
  for(let i=0;i<9;i++)h.add(museum(125+250*i,{title:i<5?0:6}));
  const st=snapshot(await s.checkpoint({groups:h,offset:9},digest),3000);
  for(const edit of [x=>x.offset=0,x=>x.offset=20,x=>x.skipped=[125],x=>x.pages[0].to=3125,
    x=>x.pages[0].ms++,x=>x.pages[0].hash='bad',x=>x.active.refs.pop(),x=>x.active.best=0,
    x=>x.blockedUntil=0,x=>x.truncated='false',x=>x.brief=[[125,375,false,false]]]){
    const trial=JSON.parse(JSON.stringify(st));edit(trial.scan);
    assert.throws(()=>s.validateState(trial,3000,40));
    let reads=0;
    await assert.rejects(s.reopen(trial,()=>{reads++},digest));
    assert.equal(reads,0);
  }
  assert.throws(()=>s.validateState({...st,version:1},3000,40));
  await assert.rejects(s.reopen(st,m=>museum(m,{move:4}),digest),/画面已变化/);
  const before=JSON.stringify(st);
  await assert.rejects(s.reopen(st,m=>{if(m>=1375)throw Error('cancel');return museum(m)},digest),/cancel/);
  assert.equal(JSON.stringify(st),before);
});
test('long stationary page needs only retained points after reopening',async()=>{
  const h=new s.Holds(true);
  for(let i=0;i<120;i++)h.add(museum(125+i*250));
  const st=snapshot(await s.checkpoint({groups:h,offset:120},digest),31000);
  let reads=0;
  const job=await s.reopen(st,m=>{reads++;return museum(m)},digest);
  assert.ok(reads<=5);assert.equal(job.groups.active.count,120);
  assert.equal(job.groups.last,29875);
  job.groups.add(museum(30125));job.groups.finish();
  assert.equal(job.groups.pages.length,1);
});
