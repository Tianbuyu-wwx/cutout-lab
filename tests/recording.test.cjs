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
