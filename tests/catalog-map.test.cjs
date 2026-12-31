'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const {project}=require('../gui/static/catalog-map.js');
const record=(code,entity,updates={})=>({order:1,fields:{'编号':code,'名称':'同名','地区':'北'},variant:'',
  category:'鱼',entity,version:'1',verified:true,progress:{missing:[],unknown:false,complete:true},conflicts:[],...updates});
const fixture=()=>({snapshots:{ref:{categories:['鱼'],complete:false,items:{b:record('001','old')}}},
  records:{a:record('001','one'),b:record('001','two'),c:record('003','old'),
    d:record('','pending',{verified:false}),e:record('005','two',{version:'2',variant:'闪光'})}});
test('exact numbers are a view only, never collapse two identities',()=>{
  const data=fixture(),before=JSON.stringify(data);
  const table=project(data,{from:1,to:4,version:'1',category:'鱼',region:'北'});
  assert.deepEqual(table.items.map(r=>r.id),['a','b','c']);
  assert.deepEqual(table.missing,[2,4]);
  assert.deepEqual(project(data,{from:1,to:3,term:'003',kind:'缺文字'}).missing,[2]);
  assert.equal(JSON.stringify(data),before);
  assert.deepEqual(project(data).missing,[]);
  assert.throws(()=>project(data,{from:1,to:1001}));
  assert.throws(()=>project(data,{from:2,to:1}));
});
test('incomplete baselines do not imply new identities or removals',()=>{
  const data=fixture(),result=project(data,{base:'ref'});
  assert.equal(result.items.filter(r=>r.labels.includes('此前未覆盖')).length,3);
  assert.equal(result.items.filter(r=>r.labels.includes('新增')).length,0);
  const delta=project(data,{base:'ref',kind:'文字有变化'});
  assert.deepEqual(delta.items.map(r=>r.changed),[['编号']]);
  data.snapshots.ref.complete=true;
  assert.deepEqual(project(data,{base:'ref',kind:'新增'}).items.map(r=>r.id),['a','b','e']);
});
test('keep unavailable, unknown and supplemental records separate',()=>{
  const data=fixture();
  data.records.a.progress={missing:['图片','科普'],unknown:true,complete:false};
  data.records.b.supplements=[{other:'c'}];
  const result=project(data);
  assert.deepEqual(result.items[0].labels,['缺正式图','缺文字','入口待核']);
  assert.equal(project(data,{kind:'可补充'}).items[0].id,'b');
  assert.equal(project(data,{kind:'待核身份'}).items[0].id,'d');
});

test('a complete unrelated category never implies new items and hints are read only',()=>{
  const data=fixture();
  data.snapshots.ref.complete=true;
  data.snapshots.ref.categories=['昆虫'];
  data.records.a.fills=[{other:'b',fields:['出没地']}];
  data.records.a.disputed=['地区'];
  assert.equal(project(data,{base:'ref',kind:'新增'}).items.length,0);
  assert.deepEqual(project(data,{kind:'可补齐'}).items.map(r=>r.id),['a']);
  assert.equal(project(data,{kind:'来源分歧'}).items[0].r.fields['地区'],'北');
});
