const test=require('node:test');
const assert=require('node:assert/strict');
const {estimate,summary,duration}=require('../gui/static/workspace.js');

test('counts records only once even with multiple warnings',()=>{
  assert.deepEqual(summary([
    {status:'需重核',has_draft:true,error:'无图',held:true},
    {status:'待确认',conflicts:['名称']},{status:'已确认'}
  ]),{total:3,accepted:1,drafts:1,blocked:2,failures:1,stale:1});
  assert.equal(summary([]).total,0);
});

test('remaining time depends on throughput and only combines matching profiles',()=>{
  const settings={size:512,model:'single_u2',fast_ocr:true};
  const task={state:'active',total:20,progress:3,elapsed:7,settings};
  assert.deepEqual(estimate([task]),{remaining:40,all:40});
  const pending={state:'ready',count:10,settings};
  assert.deepEqual(estimate([task,pending,{...pending,state:'done'}]),{remaining:40,all:63});
  assert.deepEqual(estimate([task,{...pending,settings:{...settings,fast_ocr:false}}]),{remaining:40,all:null});
  assert.equal(estimate([{...task,elapsed:1}]),null);
  assert.equal(estimate([{...task,progress:0}]),null);
  assert.equal(estimate([{...task,progress:21}]),null);
  assert.equal(estimate([pending]),null);
});

test('times do not round to sixty seconds',()=>{
  assert.equal(duration(59.8),'1 分 0 秒');
  assert.equal(duration(125),'2 分 5 秒');
  assert.equal(duration(-9),'0 秒');
});
