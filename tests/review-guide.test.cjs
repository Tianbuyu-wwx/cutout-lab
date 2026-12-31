'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const {reasons,plan}=require('../gui/static/review-guide.js');
const card=(props={})=>({status:'待校对',pages:['图'],flags:[],conflicts:[],risks:[],missing:[],...props});
test('multi-risk rows appear once in priority and retain each relevant route',()=>{
  const item=card({title_issue:'缺字',risks:['待精修','身份冲突'],pages:['主','副'],seams:['a'],flags:['科普末行漏读']});
  const other=card({status:'已确认'}),last=card();
  const data=plan([last,other,item]);
  assert.deepEqual(reasons(item),['names','identity','tail','article','photo']);
  assert.deepEqual(data.rows.priority,[item,last]);
  assert.equal(data.pages,4);
  assert.equal(data.confirmed,1);
  assert.equal(item.status,'待校对');
});
test('protected cards cannot leak into quick name or sample queues',()=>{
  const item=card({title_issue:'缺字',audit_selected:true});
  for(const prop of [{has_draft:true},{legacy:{}},{held:true},{binding:{}},{status:'需重核'}]){
    const lanes=reasons({...item,...prop});
    assert.ok(!lanes.includes('names')&&!lanes.includes('sample'));
  }
  assert.equal(plan([card({held:true})]).rows.priority.length,0);
  assert.deepEqual(reasons(card({legacy:{},status:'已确认'})),['legacy']);
});
test('a sample mark is separate from confirmation and does not mask new errors',()=>{
  const item=card({audit_selected:true});
  assert.deepEqual(reasons(item),['sample']);
  assert.deepEqual(reasons({...item,sampled:true}),['remaining']);
  assert.deepEqual(reasons({...item,sampled:true,conflicts:['名称']}),['identity']);
  assert.deepEqual(reasons({...item,error:'处理错误'}),['photo']);
  assert.deepEqual(reasons({...item,missing:['未见基础页']}),['missing']);
});
test('resume requires a currently applicable group and ignores invalid keys',()=>{
  const item=card({guide_group:'sample',audit_selected:true});
  assert.equal(plan([item]).resume,item);
  assert.equal(plan([{...item,sampled:true}]).resume,undefined);
  assert.equal(plan([card({guide_group:'constructor'})]).resume,undefined);
  assert.equal(plan([]).rows.priority.length,0);
});

test('source review includes assisted names once, without auto-confirming or changing quick names',()=>{
  const item=card({flags:['标题字形复读待确认','标题经过补字'],guide_group:'evidence'});
  const grid=card({flags:['格图名称待核']});
  const tpl=card({flags:['模板名称待核']});
  const view=plan([item,grid,tpl,{...tpl,status:'已确认'},{...grid,held:true},{...item,has_draft:true}]);
  assert.deepEqual(view.rows.evidence,[item,grid,tpl]);
  assert.equal(view.rows.names.length,0);
  assert.equal(view.resume,item);
  assert.equal(item.status,'待校对');
});
