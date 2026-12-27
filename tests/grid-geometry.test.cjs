'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const g=require('../gui/static/grid-geometry.js');
const fixture={width:600,height:370,first:[13,21,77,85],last:[401,261,465,325],rows:4,cols:6};

test('two complete corners reproduce row-major crops across scales and offsets',()=>{
  for(const scale of [.75,1,1.25,1.5,2]){
    const plan={rows:4,cols:6,width:960*scale,height:540*scale,
      first:[120,84,192,156].map(n=>n*scale),last:[520,324,592,396].map(n=>n*scale)};
    const boxes=g.boxes(plan);
    assert.equal(boxes.length,24);
    boxes.forEach((b,i)=>assert.deepEqual(b,[120+i%6*80,84+Math.floor(i/6)*80,72,72].map(n=>n*scale)));
  }
});
test('half-pixel rounding and fractional step agree with the import service',()=>{
  assert.deepEqual(g.boxes(fixture)[7],[91,101,64,64]);
  const diff=g.boxes({...fixture,first:[13,21,76,84]});
  assert.deepEqual(diff[0],[13,21,64,64]);
  assert.deepEqual(diff[7],[90,101,64,64]);
  assert.deepEqual(diff[23],[401,261,64,64]);
});
test('reject reversed corners, overlap, excessive gaps, outside edges, fractional counts and huge grids',()=>{
  for(const data of [{first:null},{rows:1},{rows:2},{rows:NaN},{cols:6.2},{cols:8},{height:320},
        {width:8193},{first:[401,261,465,325],last:[13,21,77,85]},
        {last:[390,251,415,310]},{first:[-8,2,56,66]},{first:[0,0,50,30],last:[350,121,400,151]},
        {first:[0,0,50,50],last:[550,550,600,600],cols:12,rows:12,height:600}]){
    assert.throws(()=>g.boxes({...fixture,...data}));
  }
});
test('large and small displays map pointer coordinates to native pixels',()=>{
  const area={left:20.25,top:51,width:500,height:300};
  const a=g.point(270.25,201,area,2000,1200),b=g.point(-10,900,area,2000,1200);
  assert.deepEqual(g.rect(a,b),[0,600,1000,1200]);
  assert.deepEqual(g.rect(b,a),[0,600,1000,1200]);
});
